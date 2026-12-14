# Generic Agent Loop (Thought -> Code -> Observation)
import inspect
import math
import time
from abc import ABC
from datetime import datetime
from typing import Any, Dict, List, Optional, Type

from agent_smith.orchestrator.models import SolutionOutput, StepMetrics
from agent_smith.sandbox.result import ExecutionResult
from agent_smith.sandbox.runner import SandboxRunner
from agent_smith.orchestrator.extraction import extract_code, has_code_block
from agent_smith.orchestrator.llm_manager import LLMProviderManager


class BaseOrchestrator(ABC):

    MAX_TOKENS_PER_CALL = 2048

    DEADLINE_MARGIN_SECONDS = 10.0

    CHARS_PER_TOKEN = 3.5

    TOKENS_PER_MESSAGE = 4

    # Extra calls, within the same step, when the provider returns an
    # empty reply (e.g. a filtered Gemini completion).
    EMPTY_REPLY_RETRIES = 2

    EMPTY_OUTPUT_NOTE = (
        "[Note] Your code ran but printed nothing. Use print() to see "
        "results, or call final_answer(...) when you are done."
    )

    TRUNCATED_REPLY_NOTE = (
        "[Note] Your reply was cut off at the token limit. Reply with the "
        "code block only: no comments and no reasoning."
    )

    INTERPRETED_FORMAT_NOTE = (
        "[Note] No ```python``` block was found. Your answer was "
        "interpreted as a tool call and run as the code shown below. "
        "Prefer a ```python ... ``` block."
    )

    def __init__(
        self,
        model_name: str,
        system_prompt: str,
        benchmark: str,
        max_iterations: int = 10,
        providers_config: Optional[List[Dict[str, Any]]] = None,
        default_provider_url: Optional[str] = None,
        api_keys: Optional[List[str]] = None,
        max_input_tokens: int = 100000,
        max_output_tokens: int = 10000,
        max_time_seconds: float = 300.0,
        max_tokens_per_call: Optional[int] = None,
    ):
        self.model_name = model_name
        self.system_prompt = system_prompt
        self.benchmark = benchmark
        self.max_iterations = max_iterations
        self.max_input_tokens = max_input_tokens
        self.max_output_tokens = max_output_tokens
        self.max_time_seconds = max_time_seconds
        # A lower cap keeps one runaway reply from using the whole budget.
        self.max_tokens_per_call = (
            max_tokens_per_call or self.MAX_TOKENS_PER_CALL
        )

        self.llm_manager = LLMProviderManager(
            model_name=model_name,
            default_provider_url=default_provider_url,
            providers_config=providers_config,
            api_keys=api_keys,
        )
        self.sandbox_runner = SandboxRunner()

    @classmethod
    def _estimate_prompt_tokens(cls, messages: List[Dict[str, str]]) -> int:
        chars = sum(len(m.get("content", "")) for m in messages)
        return (
            math.ceil(chars / cls.CHARS_PER_TOKEN)
            + cls.TOKENS_PER_MESSAGE * len(messages)
        )

    def _llm_call_kwargs(
        self, max_tokens: int, deadline: float, skip_providers: int = 0
    ) -> Dict[str, Any]:
        try:
            params = inspect.signature(self.llm_manager.call_llm).parameters
        except (TypeError, ValueError):
            return {}
        accepts_kwargs = any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
        kwargs: Dict[str, Any] = {}
        if accepts_kwargs or "max_tokens" in params:
            kwargs["max_tokens"] = max_tokens
        if accepts_kwargs or "deadline" in params:
            kwargs["deadline"] = deadline
        if skip_providers and (accepts_kwargs or "skip_providers" in params):
            kwargs["skip_providers"] = skip_providers
        return kwargs

    def run(
        self,
        task_id: str,
        initial_task_prompt: str,
        step_metrics_class: Type[StepMetrics],
        solution_output_class: Type[SolutionOutput],
    ) -> SolutionOutput:

        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": initial_task_prompt},
        ]

        steps = []
        total_input_tokens = 0
        total_output_tokens = 0
        total_requests = 0
        start_time = time.time()

        deadline = (
            start_time + self.max_time_seconds - self.DEADLINE_MARGIN_SECONDS
        )

        success = False
        final_solution = ""
        error_message = None

        for iteration in range(1, self.max_iterations + 1):
            try:

                if time.time() >= deadline:
                    error_message = (
                        "TimeLimitExceeded: "
                        f"{self.max_time_seconds}s exceeded."
                    )
                    break

                estimated_input = self._estimate_prompt_tokens(messages)
                if (
                    total_input_tokens + estimated_input
                    > self.max_input_tokens
                ):
                    error_message = (
                        "TokenBudgetExceeded: Input tokens limit exceeded "
                        f"(next prompt ~{estimated_input} tokens, "
                        f"{total_input_tokens} already used of "
                        f"{self.max_input_tokens})."
                    )
                    break

                remaining_output = self.max_output_tokens - total_output_tokens
                if remaining_output <= 0:
                    error_message = (
                        "TokenBudgetExceeded: Output tokens limit exceeded."
                    )
                    break
                max_tokens = min(remaining_output, self.max_tokens_per_call)

                llm_response = self.llm_manager.call_llm(
                    messages, **self._llm_call_kwargs(max_tokens, deadline)
                )
                retries_count = llm_response.get("retries", 0)
                total_requests += 1 + retries_count

                in_tokens = llm_response.get("input_tokens", 0)
                out_tokens = llm_response.get("output_tokens", 0)
                total_input_tokens += in_tokens
                total_output_tokens += out_tokens

                if total_output_tokens >= self.max_output_tokens:
                    error_message = (
                        "TokenBudgetExceeded: Output tokens limit exceeded."
                    )
                    break

                # An empty reply is retried in the same step instead of
                # costing an iteration, with the next provider in the
                # fallback order (the same model tends to stay empty).
                # Its tokens still count, and every retry checks the time
                # and token budgets first.
                empty_retries = 0
                while (
                    not llm_response.get("text", "").strip()
                    and empty_retries < self.EMPTY_REPLY_RETRIES
                    and time.time() < deadline
                    and total_input_tokens + estimated_input
                    <= self.max_input_tokens
                    and total_output_tokens < self.max_output_tokens
                ):
                    empty_retries += 1
                    max_tokens = min(
                        self.max_output_tokens - total_output_tokens,
                        self.max_tokens_per_call,
                    )
                    llm_response = self.llm_manager.call_llm(
                        messages,
                        **self._llm_call_kwargs(
                            max_tokens, deadline, empty_retries
                        ),
                    )
                    extra_retries = llm_response.get("retries", 0)
                    retries_count += 1 + extra_retries
                    total_requests += 1 + extra_retries
                    extra_in = llm_response.get("input_tokens", 0)
                    extra_out = llm_response.get("output_tokens", 0)
                    in_tokens += extra_in
                    out_tokens += extra_out
                    total_input_tokens += extra_in
                    total_output_tokens += extra_out

                if total_output_tokens >= self.max_output_tokens:
                    error_message = (
                        "TokenBudgetExceeded: Output tokens limit exceeded."
                    )
                    break

                raw_output = llm_response.get("text", "")
                code_to_run = extract_code(raw_output)

                formatting_warning = None
                if not has_code_block(raw_output):
                    formatting_warning = (
                        f"{self.INTERPRETED_FORMAT_NOTE}\n{code_to_run}"
                    )
                if code_to_run == raw_output.strip():

                    formatting_warning = (
                        "[Warning] No executable code block or tool call "
                        "format was detected in your response. Please ensure "
                        "you write your Python code inside a ```python ... ```"
                        "block, or use a valid tool call / ReAct format."
                    )

                execution_result: ExecutionResult = (
                    self.sandbox_runner.run(code_to_run)
                )

                sandbox_output_combined = (
                    f"Stdout:\n{execution_result.stdout}\n"
                    f"Stderr:\n{execution_result.stderr}"
                )
                if execution_result.error:
                    sandbox_output_combined += (
                        f"\nError:\n{execution_result.error}"
                    )

                if (
                    not execution_result.is_finished
                    and not (execution_result.stdout or "").strip()
                    and not (execution_result.stderr or "").strip()
                    and not execution_result.error
                ):
                    sandbox_output_combined += f"\n{self.EMPTY_OUTPUT_NOTE}"
                if (
                    llm_response.get("truncated")
                    or llm_response.get("output_tokens", 0) >= max_tokens
                ):
                    sandbox_output_combined += (
                        f"\n{self.TRUNCATED_REPLY_NOTE}"
                    )
                if formatting_warning:
                    sandbox_output_combined = (
                        f"{formatting_warning}\n\n{sandbox_output_combined}"
                    )

                active_api_url = (
                    llm_response.get("active_url")
                    or self.llm_manager.default_provider_url
                    or "https://api.openai.com/v1"
                )

                active_model_name = (
                    llm_response.get("model_name")
                    or self.model_name
                )

                step_metric = step_metrics_class(
                    step=iteration,
                    input_tokens=in_tokens,
                    output_tokens=out_tokens,
                    request_time_ms=llm_response.get("latency_ms", 0.0),
                    api_url=active_api_url,
                    model_name=active_model_name,
                    llm_output=raw_output,
                    sandbox_input=code_to_run,
                    sandbox_output=sandbox_output_combined,
                    retries=retries_count,
                )
                steps.append(step_metric)

                if execution_result.is_finished:
                    success = True
                    final_solution = execution_result.final_answer_value or ""
                    break

                messages.append({"role": "assistant", "content": raw_output})
                messages.append({
                    "role": "user",
                    "content": (
                        f"Observation from sandbox:\n{sandbox_output_combined}"
                    ),
                })
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception as e:
                error_message = str(e)
                break

        total_time = time.time() - start_time

        return solution_output_class(
            task_id=task_id,
            benchmark=self.benchmark,
            success=success,
            solution=final_solution,
            iterations=len(steps),
            total_requests=total_requests,
            total_input_tokens=total_input_tokens,
            total_output_tokens=total_output_tokens,
            total_time_seconds=total_time,
            steps=steps,
            system_prompt=self.system_prompt,
            error=error_message,
            timestamp=datetime.now().isoformat(),
        )
