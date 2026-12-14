"""Tests for the run budgets (fix S1) and the deadline-aware LLM manager
"""

import time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

import agent_smith.orchestrator.llm_manager as llm_manager_module
from agent_smith.orchestrator.base_orchestrator import BaseOrchestrator
from agent_smith.orchestrator.llm_manager import (
    LLMProviderManager,
    TimeLimitExceeded,
)
from agent_smith.orchestrator.models import SolutionOutput, StepMetrics
from agent_smith.sandbox.result import ExecutionResult

PRINT_STEP = "```python\nprint('x')\n```"
FINAL_STEP = "```python\nfinal_answer('done')\n```"


class _Orchestrator(BaseOrchestrator):
    pass


class FakeSandbox:
    """Returns the queued stdout values; finishes on final_answer()."""

    def __init__(self, outputs: Optional[List[str]] = None) -> None:
        self.outputs = list(outputs or [])

    def run(self, code: str) -> ExecutionResult:
        stdout = self.outputs.pop(0) if self.outputs else "ok"
        finished = "final_answer" in code
        return ExecutionResult(
            success=True,
            stdout=stdout,
            stderr="",
            result_env={},
            is_finished=finished,
            final_answer_value="done" if finished else None,
        )


class FakeLLM:
    """Records every call; replies come from a list (last one repeats)."""

    default_provider_url = "http://fake"

    def __init__(
        self,
        texts: List[str],
        input_tokens: int = 10,
        output_tokens: int = 10,
    ) -> None:
        self.texts = texts
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.calls: List[Dict[str, Any]] = []

    def call_llm(
        self,
        messages: List[Dict[str, str]],
        max_tokens: Optional[int] = None,
        deadline: Optional[float] = None,
        skip_providers: int = 0,
    ) -> Dict[str, Any]:
        self.calls.append({"max_tokens": max_tokens, "deadline": deadline,
                           "skip_providers": skip_providers})
        text = self.texts[min(len(self.calls), len(self.texts)) - 1]
        return {
            "text": text,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
        }


def _make_orchestrator(
    llm: Any, sandbox: FakeSandbox, **limits: Any
) -> _Orchestrator:
    orchestrator = _Orchestrator(
        model_name="fake-model",
        system_prompt="system",
        benchmark="test",
        providers_config=[{"url": "http://fake", "keys": ["k"]}],
        **limits,
    )
    orchestrator.llm_manager = llm
    orchestrator.sandbox_runner = sandbox  # type: ignore[assignment]
    return orchestrator


def _run(orchestrator: _Orchestrator) -> SolutionOutput:
    return orchestrator.run(
        task_id="t",
        initial_task_prompt="task",
        step_metrics_class=StepMetrics,
        solution_output_class=SolutionOutput,
    )


def test_input_budget_stops_before_the_call_that_would_exceed_it() -> None:

    llm = FakeLLM([PRINT_STEP], input_tokens=900)
    sandbox = FakeSandbox(["y" * 3000] * 10)
    orchestrator = _make_orchestrator(llm, sandbox, max_input_tokens=2000)

    result = _run(orchestrator)

    assert result.error is not None
    assert result.error.startswith("TokenBudgetExceeded: Input")
    assert result.total_input_tokens <= 2000
    assert len(llm.calls) == 2


def test_max_tokens_is_capped_by_the_remaining_output_budget() -> None:

    llm = FakeLLM([PRINT_STEP, PRINT_STEP, FINAL_STEP], output_tokens=900)
    orchestrator = _make_orchestrator(
        llm, FakeSandbox(), max_output_tokens=2500
    )

    _run(orchestrator)

    assert [c["max_tokens"] for c in llm.calls] == [2048, 1600, 700]


def test_deadline_is_passed_and_no_call_starts_after_it() -> None:

    llm = FakeLLM([FINAL_STEP])
    orchestrator = _make_orchestrator(llm, FakeSandbox(), max_time_seconds=5)

    result = _run(orchestrator)

    assert llm.calls == []
    assert result.error is not None
    assert result.error.startswith("TimeLimitExceeded")
    assert result.iterations == 0


def test_deadline_given_to_the_llm_keeps_the_safety_margin() -> None:

    llm = FakeLLM([FINAL_STEP])
    orchestrator = _make_orchestrator(
        llm, FakeSandbox(), max_time_seconds=100
    )
    before = time.time()

    _run(orchestrator)
    after = time.time()

    deadline = llm.calls[0]["deadline"]
    assert deadline is not None
    assert before + 90 <= deadline <= after + 90


def test_step_without_output_gets_a_print_hint() -> None:

    llm = FakeLLM(["```python\nx = 1\n```", FINAL_STEP])
    orchestrator = _make_orchestrator(llm, FakeSandbox(["", ""]))

    result = _run(orchestrator)

    assert BaseOrchestrator.EMPTY_OUTPUT_NOTE in result.steps[0].sandbox_output
    assert result.success


def test_managers_without_the_new_parameters_still_work() -> None:

    class OldStyleLLM:
        default_provider_url = "http://fake"

        def call_llm(self, messages: List[Dict[str, str]]) -> Dict[str, Any]:
            return {"text": FINAL_STEP, "input_tokens": 1, "output_tokens": 1}

    orchestrator = _make_orchestrator(OldStyleLLM(), FakeSandbox())

    result = _run(orchestrator)

    assert result.success


class FakeAPIError(Exception):
    """Mimics openai.APIStatusError: message + status_code."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"Error code: {status} - {message}")
        self.status_code = status


DAILY_CAP = FakeAPIError(429, "Rate limit exceeded: free-models-per-day.")
TOO_LARGE = FakeAPIError(
    413, "Request too large: Limit 7000, Requested 7024, please reduce "
    "your message size and try again."
)
RATE_LIMIT = FakeAPIError(429, "Rate limit reached. Please try again in 2s")
OK_RESPONSE = SimpleNamespace(
    choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
    usage=SimpleNamespace(prompt_tokens=10, completion_tokens=2),
)


class FakeClock:
    """Replaces the `time` module inside llm_manager: sleeps advance it."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: List[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _make_manager(
    monkeypatch: pytest.MonkeyPatch,
    failures: Dict[str, Exception],
) -> "tuple[LLMProviderManager, List[Dict[str, Any]], FakeClock]":
    """Manager over 3 providers x 2 keys; calls to the URLs in `failures`
    raise that error, the others succeed."""
    manager = LLMProviderManager(
        model_name="primary",
        providers_config=[
            {"url": "http://a", "keys": ["a1", "a2"], "default_model": "ma"},
            {"url": "http://b", "keys": ["b1", "b2"], "default_model": "mb"},
            {"url": "http://c", "keys": ["c1", "c2"], "default_model": "mc"},
        ],
    )
    calls: List[Dict[str, Any]] = []

    def fake_client(timeout: Optional[float] = None) -> Any:
        provider = manager.providers[manager._current_provider_index]
        key = provider["keys"][manager._current_key_index]

        def create(**kwargs: Any) -> Any:
            calls.append({"url": provider["url"], "key": key,
                          "timeout": timeout, **kwargs})
            if provider["url"] in failures:
                raise failures[provider["url"]]
            return OK_RESPONSE

        return SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )

    clock = FakeClock()
    monkeypatch.setattr(manager, "_get_active_client", fake_client)
    monkeypatch.setattr(llm_manager_module, "time", clock)
    return manager, calls, clock


MESSAGES = [{"role": "user", "content": "hi"}]


def test_no_request_starts_with_less_than_3_seconds_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, calls, clock = _make_manager(monkeypatch, {})

    with pytest.raises(TimeLimitExceeded, match="^TimeLimitExceeded"):
        manager.call_llm(MESSAGES, deadline=clock.now + 2.0)
    assert calls == []


def test_timeout_and_max_tokens_follow_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    manager, calls, clock = _make_manager(monkeypatch, {})

    manager.call_llm(MESSAGES, max_tokens=700, deadline=clock.now + 20.0)
    manager.call_llm(MESSAGES, max_tokens=700, deadline=clock.now + 500.0)

    assert [c["timeout"] for c in calls] == [20.0, 90.0]
    assert all(c["max_tokens"] == 700 for c in calls)


def test_backoff_never_sleeps_past_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failures: Dict[str, Exception] = {
        u: RATE_LIMIT for u in ("http://a", "http://b", "http://c")
    }
    manager, calls, clock = _make_manager(monkeypatch, failures)
    deadline = clock.now + 4.5

    with pytest.raises(TimeLimitExceeded):
        manager.call_llm(MESSAGES, deadline=deadline)
    assert clock.sleeps == [2.0]
    assert clock.now <= deadline


def test_backoff_sequence_is_2_4_8_16(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    manager, calls, clock = _make_manager(monkeypatch, {})
    attempts = {"n": 0}
    original = manager._get_active_client

    def flaky_client(timeout: Optional[float] = None) -> Any:
        attempts["n"] += 1
        if attempts["n"] <= 5:
            raise RATE_LIMIT
        return original(timeout)

    monkeypatch.setattr(manager, "_get_active_client", flaky_client)

    response = manager.call_llm(MESSAGES)

    assert clock.sleeps == [2.0, 4.0, 8.0, 16.0, 16.0]
    assert response["retries"] == 5


def test_daily_quota_kills_keys_and_later_steps_skip_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    manager, calls, clock = _make_manager(
        monkeypatch, {"http://a": DAILY_CAP}
    )

    first = manager.call_llm(MESSAGES)
    calls_in_first_step = len(calls)
    second = manager.call_llm(MESSAGES)

    assert [c["key"] for c in calls[:calls_in_first_step]] == [
        "a1", "a2", "b1",
    ]
    assert [c["key"] for c in calls[calls_in_first_step:]] == ["b1"]
    assert first["model_name"] == second["model_name"] == "mb"
    assert clock.sleeps == []


def test_request_too_large_kills_the_whole_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    manager, calls, clock = _make_manager(
        monkeypatch, {"http://a": TOO_LARGE}
    )

    response = manager.call_llm(MESSAGES)

    assert [c["key"] for c in calls] == ["a1", "b1"]
    assert response["model_name"] == "mb"
    assert clock.sleeps == []


def test_everything_dead_ends_with_a_clear_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    failures: Dict[str, Exception] = {
        u: DAILY_CAP for u in ("http://a", "http://b", "http://c")
    }
    manager, calls, clock = _make_manager(monkeypatch, failures)

    with pytest.raises(RuntimeError, match="All providers exhausted"):
        manager.call_llm(MESSAGES)
    assert len(calls) == 6


TOOL_CALL_STEP = (
    '<tool_call>{"name": "run_tests", "arguments": {"code": "x"}}'
    "</tool_call>"
)


def test_interpreted_tool_call_format_is_reported_to_the_llm() -> None:
    llm = FakeLLM([TOOL_CALL_STEP, FINAL_STEP])
    orchestrator = _make_orchestrator(llm, FakeSandbox())

    result = _run(orchestrator)

    first = result.steps[0]
    assert first.sandbox_input.startswith("result = run_tests(")
    assert first.sandbox_output.startswith(
        BaseOrchestrator.INTERPRETED_FORMAT_NOTE
    )
    assert result.success


def test_python_block_gets_no_format_note() -> None:
    llm = FakeLLM([PRINT_STEP, FINAL_STEP])
    orchestrator = _make_orchestrator(llm, FakeSandbox())

    result = _run(orchestrator)

    assert result.steps[0].sandbox_output.startswith("Stdout:")


def test_answer_without_code_keeps_only_the_missing_code_warning() -> None:
    llm = FakeLLM(["I think the answer is 42.", FINAL_STEP])
    orchestrator = _make_orchestrator(llm, FakeSandbox())

    result = _run(orchestrator)

    output = result.steps[0].sandbox_output
    assert output.startswith("[Warning] No executable code block")
    assert BaseOrchestrator.INTERPRETED_FORMAT_NOTE not in output


def test_empty_reply_is_retried_within_the_same_step() -> None:
    llm = FakeLLM(["", FINAL_STEP])
    orchestrator = _make_orchestrator(llm, FakeSandbox())

    result = _run(orchestrator)

    assert result.success
    assert result.iterations == 1
    assert len(llm.calls) == 2
    assert result.steps[0].input_tokens == 20
    assert result.steps[0].output_tokens == 20
    assert result.steps[0].retries == 1
    assert result.total_input_tokens == 20
    assert result.total_requests == 2


def test_empty_reply_retries_are_capped() -> None:
    llm = FakeLLM(["", "", "", FINAL_STEP])
    orchestrator = _make_orchestrator(llm, FakeSandbox())

    result = _run(orchestrator)

    assert len(llm.calls) == 4
    assert result.iterations == 2
    assert result.steps[0].sandbox_output.startswith(
        "[Warning] No executable code block"
    )
    assert result.success


def test_empty_reply_retry_respects_the_input_budget() -> None:
    llm = FakeLLM([""], input_tokens=10)
    orchestrator = _make_orchestrator(
        llm, FakeSandbox(), max_input_tokens=25
    )

    result = _run(orchestrator)

    assert result.total_input_tokens <= 25
    assert not result.success


def test_empty_reply_retries_move_to_the_next_providers() -> None:
    llm = FakeLLM(["", "", FINAL_STEP])
    orchestrator = _make_orchestrator(llm, FakeSandbox())

    result = _run(orchestrator)

    assert [c["skip_providers"] for c in llm.calls] == [0, 1, 2]
    assert result.iterations == 1
    assert result.success


def test_skip_providers_uses_a_fallback_for_one_call_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, calls, clock = _make_manager(monkeypatch, {})

    reply = manager.call_llm(MESSAGES, skip_providers=1)
    manager.call_llm(MESSAGES)

    assert [c["url"] for c in calls] == ["http://b", "http://a"]
    assert [c["model"] for c in calls] == ["mb", "primary"]
    assert reply["model_name"] == "mb"


def test_skip_providers_never_goes_past_the_last_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, calls, clock = _make_manager(monkeypatch, {})

    manager.call_llm(MESSAGES, skip_providers=5)

    assert calls[0]["url"] == "http://c"


class RunawayLLM(FakeLLM):
    """First reply uses every token it is allowed (a runaway reply that
    gets cut off); later replies use 10 tokens."""

    def call_llm(
        self,
        messages: List[Dict[str, str]],
        max_tokens: Optional[int] = None,
        deadline: Optional[float] = None,
        skip_providers: int = 0,
    ) -> Dict[str, Any]:
        reply = super().call_llm(messages, max_tokens, deadline,
                                 skip_providers)
        if len(self.calls) == 1:
            # Providers stop a little under the cap (Gemini: 596 of 600).
            reply["output_tokens"] = (max_tokens or 0) - 4
            reply["truncated"] = True
        return reply


def test_mbpp_recovers_from_a_runaway_reply() -> None:
    from agent_smith.orchestrator.mbpp import MBPPOrchestrator

    llm = RunawayLLM(["```python\n# thinking...", FINAL_STEP])
    orchestrator = MBPPOrchestrator(
        model_name="fake-model",
        providers_config=[{"url": "http://fake", "keys": ["k"]}],
    )
    orchestrator.llm_manager = llm  # type: ignore[assignment]
    orchestrator.sandbox_runner = FakeSandbox()  # type: ignore[assignment]

    result = _run(orchestrator)  # type: ignore[arg-type]

    assert [c["max_tokens"] for c in llm.calls] == [600, 600]
    assert result.success
    assert result.total_output_tokens == 606
    assert BaseOrchestrator.TRUNCATED_REPLY_NOTE in (
        result.steps[0].sandbox_output
    )


def test_replies_within_the_cap_get_no_truncation_note() -> None:
    llm = FakeLLM([PRINT_STEP, FINAL_STEP])
    orchestrator = _make_orchestrator(llm, FakeSandbox())

    result = _run(orchestrator)

    assert [c["max_tokens"] for c in llm.calls] == [2048, 2048]
    assert "cut off" not in result.steps[0].sandbox_output


def test_call_llm_reports_a_reply_cut_off_by_max_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, calls, clock = _make_manager(monkeypatch, {})
    cut = SimpleNamespace(
        choices=[SimpleNamespace(
            message=SimpleNamespace(content="# long"),
            finish_reason="length",
        )],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=596),
    )
    replies = iter([cut, OK_RESPONSE])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kwargs: next(replies)
    )))
    monkeypatch.setattr(
        manager, "_get_active_client", lambda timeout=None: client
    )

    assert manager.call_llm(MESSAGES, max_tokens=600)["truncated"] is True
    assert manager.call_llm(MESSAGES, max_tokens=600)["truncated"] is False
