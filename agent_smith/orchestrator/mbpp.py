# Specific Logic and Prompts for MBPP (Mostly Basic Python Problems)

from datetime import datetime
from typing import Any, Dict, List, Optional

from agent_smith.orchestrator.base_orchestrator import BaseOrchestrator
from agent_smith.orchestrator.models import (
    MBPPTaskInput,
    SolutionOutput,
    StepMetrics,
)

from agent_smith.sandbox.runner import SandboxRunner


class MBPPOrchestrator(BaseOrchestrator):
    """
    A specialized orchestrator for handling MBPP tasks.
    """

    def __init__(
        self,
        model_name: str,
        providers_config: Optional[List[Dict[str, Any]]] = None,
        default_provider_url: Optional[str] = None,
        api_keys: Optional[List[str]] = None,
        max_iterations: int = 10,
    ):

        system_prompt = (
            "You are an expert Python developer. Solve the problem in ONE "
            "code block that writes the solution, tests it and submits it.\n"
            "Rules:\n"
            "1. Put the complete solution (imports included) in a string "
            "named `code`.\n"
            "2. Test it with run_tests(code, tests, test_imports), using the "
            "exact tests and test imports given in the task.\n"
            "3. In the same block, call final_answer(code) if the tests "
            "pass; otherwise print the result, then fix the code in the "
            "next block.\n"
            "4. Reply with the code block only: no explanations and no "
            "comments. Work out the algorithm silently.\n"
            "5. Hidden tests are also run: follow the problem statement and "
            "handle edge cases (empty inputs, single elements, negatives).\n"
            "### Example:\n"
            "```python\n"
            "import json\n"
            "code = \'\'\'def add(a, b):\n    return a + b\'\'\'\n"
            "tests = ['assert add(2, 3) == 5']\n"
            "result = run_tests(code, tests, [])\n"
            "if json.loads(result)['success']:\n"
            "    final_answer(code)\n"
            "else:\n"
            "    print(result)\n"
            "```"
        )

        super().__init__(
            model_name=model_name,
            system_prompt=system_prompt,
            benchmark="mbpp",
            max_iterations=max_iterations,
            providers_config=providers_config,
            default_provider_url=default_provider_url,
            api_keys=api_keys,
            max_input_tokens=6000,
            max_output_tokens=1500,
            max_time_seconds=120.0,
            # Replies that pass use at most ~400 tokens; 600 leaves room
            # to retry after a runaway reply.
            max_tokens_per_call=600,
        )

    def solve_task(self, task_input: MBPPTaskInput) -> SolutionOutput:
        """
        Prepare the initial prompt based on the input from the MBPP task
        and execute the base orchestrator loop.
        """
        initial_prompt = (
            f"Problem Definition:\n{task_input.task_definition}\n\n"
            f"Function Signature / "
            f"Template:\n{task_input.function_definition}\n\n"
            f"Test imports: {task_input.test_imports}\n"
            f"Tests to pass:\n" + "\n".join(task_input.test_list)
        )
        mcp_stdio_cmd = "python mcp_tools_mbpp.py"
        base_system_prompt = self.system_prompt
        effective_system_prompt = base_system_prompt

        try:
            with SandboxRunner(mcp_stdio=mcp_stdio_cmd) as runner:
                self.sandbox_runner = runner
                effective_system_prompt = (
                    f"{base_system_prompt}\n\n"
                    f"### Available functions:\n{runner.manual}"
                )
                self.system_prompt = effective_system_prompt
                return self.run(
                    task_id=str(task_input.task_id),
                    initial_task_prompt=initial_prompt,
                    step_metrics_class=StepMetrics,
                    solution_output_class=SolutionOutput,
                )
        except Exception as e:
            return SolutionOutput(
                task_id=str(task_input.task_id),
                benchmark=self.benchmark,
                success=False,
                solution="",
                iterations=0,
                total_requests=0,
                total_input_tokens=0,
                total_output_tokens=0,
                total_time_seconds=0.0,
                steps=[],
                system_prompt=effective_system_prompt,
                error=f"MCPConnectionOrSandboxError: {str(e)}",
                timestamp=(
                    datetime.now().isoformat()
                    if "datetime" in globals()
                    else ""
                ),
            )
        finally:
            self.system_prompt = base_system_prompt
