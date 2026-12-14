"""The MBPP system prompt teaches a one-step solve: test and submit in the
same code block, and submit only when the tests pass."""

import json
import re
from typing import Any, List

from agent_smith.orchestrator.mbpp import MBPPOrchestrator


def _example_blocks() -> List[str]:
    orchestrator = MBPPOrchestrator(
        model_name="fake-model",
        providers_config=[{"url": "http://fake", "keys": ["k"]}],
    )
    return re.findall(
        r"```python\n(.*?)```", orchestrator.system_prompt, re.DOTALL
    )


def _run_first_block(tests_pass: bool) -> List[Any]:
    submitted: List[Any] = []

    def run_tests(code: str, test_list: Any, test_imports: Any = None) -> str:
        return json.dumps({"success": tests_pass, "output": "..."})

    namespace = {
        "run_tests": run_tests,
        "final_answer": submitted.append,
    }
    exec(_example_blocks()[0], namespace)
    return submitted


def test_first_example_submits_in_one_step_when_tests_pass() -> None:
    submitted = _run_first_block(tests_pass=True)

    assert len(submitted) == 1
    assert "def " in submitted[0]


def test_first_example_does_not_submit_when_tests_fail() -> None:
    assert _run_first_block(tests_pass=False) == []
