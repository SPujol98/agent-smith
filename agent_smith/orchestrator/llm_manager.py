import os
import time
from typing import Any, Dict, List, Optional, cast
from openai import OpenAI
from openai.types.chat import ChatCompletionMessageParam


class LLMProviderManager:
    def __init__(
        self,
        model_name: str,
        default_provider_url: Optional[str] = None,
        providers_config: Optional[List[Dict[str, Any]]] = None,
        api_keys: Optional[List[str]] = None,
    ) -> None:
        self._explicit_model = model_name
        self.model_name = model_name
        self.default_provider_url = default_provider_url

        if providers_config:

            ordered = list(providers_config)
            if default_provider_url:
                target = default_provider_url.rstrip("/")
                matching = [
                    p
                    for p in ordered
                    if str(p.get("url", "")).rstrip("/") == target
                ]
                others = [
                    p
                    for p in ordered
                    if str(p.get("url", "")).rstrip("/") != target
                ]
                if matching:
                    ordered = matching + others
                else:
                    ordered = [
                        {
                            "url": default_provider_url,
                            "keys": api_keys if api_keys else ["dummy-key"],
                            "default_model": model_name,
                        }
                    ] + ordered
            self.providers = ordered
        else:
            self.providers = [
                {
                    "url": default_provider_url,
                    "keys": (
                        api_keys
                        if api_keys
                        else [os.getenv("OPENROUTER_API_KEYS", "dummy-key")]
                    ),
                }
            ]
        self._current_provider_index = 0
        self._current_key_index = 0
        first_default = self.providers[0].get("default_model")
        if not self.model_name and first_default:
            self.model_name = str(first_default)
        self._primary_model = self.model_name

    def _model_for_provider(self, provider_index: int) -> str:

        if provider_index == 0:
            return self._primary_model
        default_model = self.providers[provider_index].get("default_model")
        return str(default_model) if default_model else self._primary_model

    def _get_active_client(self) -> OpenAI:
        prov = self.providers[self._current_provider_index]
        current_url = prov.get("url")
        keys = prov.get("keys", ["dummy"])
        current_key = keys[self._current_key_index % len(keys)]
        return OpenAI(
            base_url=current_url if current_url else None, api_key=current_key
        )

    def rotate_key_or_provider(self) -> None:
        prov = self.providers[self._current_provider_index]
        keys = prov.get("keys", [])
        self._current_key_index += 1

        if self._current_key_index >= len(keys):
            self._current_key_index = 0
            old_prov_idx = self._current_provider_index
            self._current_provider_index = (
                self._current_provider_index + 1
            ) % len(self.providers)
            self.model_name = self._model_for_provider(
                self._current_provider_index
            )
            print(
                "[Provider Fallback] Switching index providers "
                f"{old_prov_idx} to {self._current_provider_index}"
                f"(model -> {self.model_name})"
            )
        else:
            print("[Token Rotation] Rotating to the next API key.")

    def call_llm(self, messages: List[Dict[str, str]]) -> Dict[str, Any]:
        max_attempts = sum(len(p.get("keys", [])) for p in self.providers) * 2
        if max_attempts == 0:
            raise RuntimeError("No API keys configured across any provider.")
        if self._current_provider_index != 0:
            print(
                "[Provider Restore] Returning to primary provider 0 "
                f"(model -> {self._primary_model})"
            )
            self._current_provider_index = 0
            self._current_key_index = 0
        self.model_name = self._primary_model
        attempts = 0
        backoff_factor = 2
        start_time = time.time()
        errors_history: List[str] = []
        typed_messages = cast(List[ChatCompletionMessageParam], messages)
        while attempts < max_attempts:
            try:
                client = self._get_active_client()
                response = client.chat.completions.create(
                    model=self.model_name,
                    messages=typed_messages,
                    temperature=0.2,
                    stop=["</end_code>", "<end_code>", "</tool_call>"],
                )

                latency_ms = (time.time() - start_time) * 1000
                text_output = response.choices[0].message.content or ""
                usage = response.usage
                input_tokens = usage.prompt_tokens if usage else 0
                output_tokens = usage.completion_tokens if usage else 0
                active_prov = self.providers[self._current_provider_index]

                return {
                    "text": text_output,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "latency_ms": latency_ms,
                    "retries": attempts,
                    "active_url": active_prov.get("url"),
                    "model_name": self.model_name,
                }
            except Exception as e:
                attempts += 1
                active_prov = self.providers[self._current_provider_index]
                prov_url = active_prov.get("url") or "default_provider"
                error_summary = (
                    f"[attempt {attempts}/{max_attempts} | "
                    f"prov={self._current_provider_index} ({prov_url}) | "
                    f"model={self.model_name}] {e}"
                )
                errors_history.append(error_summary)
                print(
                    "[Warning] LLM error "
                    f"(Attempt {attempts}/{max_attempts}): {e}"
                )
                self.rotate_key_or_provider()
                if attempts >= max_attempts:
                    first_err = errors_history[0]
                    last_err = errors_history[-1]
                    raise RuntimeError(
                        "Total failure: All providers exhausted. "
                        f"First error: {first_err} || Last error: {last_err}"
                    )
                time.sleep(backoff_factor ** (attempts % 3))

        raise RuntimeError("Total failure: All providers exhausted.")
