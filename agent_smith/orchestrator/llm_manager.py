import os
import time
from typing import Any, Dict, List, Optional, Set, Tuple, cast
from openai import OpenAI
from openai.types.chat import ChatCompletionMessageParam


class TimeLimitExceeded(RuntimeError):
    pass


_TRANSIENT = "transient"
_DEAD_KEY = "dead_key"
_DEAD_PROVIDER = "dead_provider"
_DAILY_QUOTA_MARKERS = ("per-day", "per day", "perday")
_CONTEXT_MARKERS = (
    "context_length_exceeded",
    "context length",
    "maximum context",
    "reduce your message size",
    "prompt is too long",
)


class LLMProviderManager:

    MIN_SECONDS_FOR_CALL = 3.0
    REQUEST_TIMEOUT_SECONDS = 90.0
    BACKOFF_SECONDS = (2.0, 4.0, 8.0, 16.0)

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
        self._dead_keys: Set[Tuple[int, int]] = set()
        self._dead_providers: Set[int] = set()

    def _model_for_provider(self, provider_index: int) -> str:

        if provider_index == 0:
            return self._primary_model
        default_model = self.providers[provider_index].get("default_model")
        return str(default_model) if default_model else self._primary_model

    def _get_active_client(self, timeout: Optional[float] = None) -> OpenAI:
        prov = self.providers[self._current_provider_index]
        current_url = prov.get("url")
        keys = prov.get("keys", ["dummy"])
        current_key = keys[self._current_key_index % len(keys)]
        return OpenAI(
            base_url=current_url if current_url else None,
            api_key=current_key,
            timeout=(
                timeout if timeout is not None
                else self.REQUEST_TIMEOUT_SECONDS
            ),
            max_retries=0,
        )

    def _first_alive_key(self, provider_index: int) -> Optional[int]:
        if provider_index in self._dead_providers:
            return None
        keys = self.providers[provider_index].get("keys", [])
        for key_index in range(len(keys)):
            if (provider_index, key_index) not in self._dead_keys:
                return key_index
        return None

    def _any_alive(self) -> bool:
        return any(
            self._first_alive_key(p) is not None
            for p in range(len(self.providers))
        )

    @staticmethod
    def _classify_error(error: Exception) -> str:
        status = getattr(error, "status_code", None)
        text = str(error).lower()
        if status == 413 and "output tokens" not in text:
            return _DEAD_PROVIDER
        if any(marker in text for marker in _CONTEXT_MARKERS):
            return _DEAD_PROVIDER
        if any(marker in text for marker in _DAILY_QUOTA_MARKERS):
            return _DEAD_KEY
        # Invalid or revoked key: it will not start working mid-run.
        if status in (401, 403):
            return _DEAD_KEY
        return _TRANSIENT

    def rotate_key_or_provider(self) -> None:

        p = self._current_provider_index
        if p not in self._dead_providers:
            keys = self.providers[p].get("keys", [])
            for k in range(self._current_key_index + 1, len(keys)):
                if (p, k) not in self._dead_keys:
                    self._current_key_index = k
                    print("[Token Rotation] Rotating to the next API key.")
                    return

        n = len(self.providers)
        for step in range(1, n + 1):
            q = (p + step) % n
            first_key = self._first_alive_key(q)
            if first_key is None:
                continue
            self._current_provider_index = q
            self._current_key_index = first_key
            self.model_name = self._model_for_provider(q)
            if q == p:
                print("[Token Rotation] Rotating to the next API key.")
            else:
                print(
                    "[Provider Fallback] Switching index providers "
                    f"{p} to {q} (model -> {self.model_name})"
                )
            return

        raise RuntimeError(
            "Total failure: All providers exhausted "
            "(every key/provider failed fatally)."
        )

    def _skip_to_fallback(self, count: int) -> None:
        """Move `count` alive providers down the fallback order, never
        past the last one. Used to retry an empty reply with another
        model; the next call restores the preferred provider."""
        for _ in range(count):
            nxt = next(
                (
                    q for q in range(
                        self._current_provider_index + 1, len(self.providers)
                    )
                    if self._first_alive_key(q) is not None
                ),
                None,
            )
            if nxt is None:
                return
            self._current_provider_index = nxt
            self._current_key_index = cast(int, self._first_alive_key(nxt))
            self.model_name = self._model_for_provider(nxt)
            print(
                "[Provider Fallback] Empty reply: retrying with provider "
                f"{nxt} (model -> {self.model_name})"
            )

    def _restore_preferred_provider(self) -> None:
        for p in range(len(self.providers)):
            k = self._first_alive_key(p)
            if k is None:
                continue
            if p != self._current_provider_index:
                print(
                    f"[Provider Restore] Returning to provider {p} "
                    f"(model -> {self._model_for_provider(p)})"
                )
                self._current_provider_index = p
                self._current_key_index = k
            elif (p, self._current_key_index) in self._dead_keys:
                self._current_key_index = k
            self.model_name = self._model_for_provider(p)
            return
        raise RuntimeError(
            "Total failure: All providers exhausted "
            "(every key/provider failed fatally)."
        )

    def call_llm(
        self,
        messages: List[Dict[str, str]],
        max_tokens: Optional[int] = None,
        deadline: Optional[float] = None,
        skip_providers: int = 0,
    ) -> Dict[str, Any]:
        max_attempts = sum(len(p.get("keys", [])) for p in self.providers) * 2
        if max_attempts == 0:
            raise RuntimeError("No API keys configured across any provider.")
        self._restore_preferred_provider()
        self._skip_to_fallback(skip_providers)
        attempts = 0
        start_time = time.time()
        errors_history: List[str] = []
        typed_messages = cast(List[ChatCompletionMessageParam], messages)
        extra_args: Dict[str, Any] = {}
        if max_tokens is not None:
            extra_args["max_tokens"] = max_tokens
        while attempts < max_attempts:
            request_timeout = self.REQUEST_TIMEOUT_SECONDS
            if deadline is not None:
                time_left = deadline - time.time()
                if time_left < self.MIN_SECONDS_FOR_CALL:
                    raise TimeLimitExceeded(
                        "TimeLimitExceeded: only "
                        f"{max(time_left, 0.0):.1f}s left before the "
                        "deadline, no new LLM request started."
                    )
                request_timeout = min(request_timeout, time_left)
            try:
                client = self._get_active_client(timeout=request_timeout)
                response = client.chat.completions.create(
                    model=self.model_name,
                    messages=typed_messages,
                    temperature=0.2,
                    stop=["</end_code>", "<end_code>", "</tool_call>"],
                    **extra_args,
                )

                latency_ms = (time.time() - start_time) * 1000
                text_output = response.choices[0].message.content or ""
                usage = response.usage
                input_tokens = usage.prompt_tokens if usage else 0
                output_tokens = usage.completion_tokens if usage else 0
                active_prov = self.providers[self._current_provider_index]

                return {
                    "text": text_output,
                    # Stopped by max_tokens: the reply was cut off.
                    "truncated": (
                        getattr(response.choices[0], "finish_reason", None)
                        == "length"
                    ),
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

                kind = self._classify_error(e)
                if kind == _DEAD_PROVIDER:
                    self._dead_providers.add(self._current_provider_index)
                    print(
                        "[Provider Dead] Provider "
                        f"{self._current_provider_index} ({prov_url}) "
                        "skipped for the rest of the run."
                    )
                elif kind == _DEAD_KEY:
                    self._dead_keys.add(
                        (self._current_provider_index,
                         self._current_key_index)
                    )
                    print(
                        "[Key Dead] Key "
                        f"{self._current_key_index} of provider "
                        f"{self._current_provider_index} skipped for the "
                        "rest of the run."
                    )

                if attempts >= max_attempts or not self._any_alive():
                    first_err = errors_history[0]
                    last_err = errors_history[-1]
                    raise RuntimeError(
                        "Total failure: All providers exhausted. "
                        f"First error: {first_err} || Last error: {last_err}"
                    )
                self.rotate_key_or_provider()

                if kind == _TRANSIENT:
                    delay = self.BACKOFF_SECONDS[
                        min(attempts - 1, len(self.BACKOFF_SECONDS) - 1)
                    ]
                    if deadline is not None:
                        delay = min(delay, max(deadline - time.time(), 0.0))
                    time.sleep(delay)

        raise RuntimeError("Total failure: All providers exhausted.")
