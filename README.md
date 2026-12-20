*This project has been created as part of the 42 curriculum by spujol-s, vvan-ach and sasanche.*

# Agent Smith

![Language](https://img.shields.io/badge/Language-Python%203.10-blue)
![Tools](https://img.shields.io/badge/Tools-MCP-black)
![SWE-bench](https://img.shields.io/badge/SWE--bench-3%2F3-brightgreen)
![MBPP](https://img.shields.io/badge/MBPP-5%2F5-brightgreen)
![Sandbox](https://img.shields.io/badge/Sandbox%20exam-14%2F14-brightgreen)
![Tests](https://img.shields.io/badge/pytest-227%20tests-informational)

An autonomous agent that reasons, writes Python code, executes it inside a secure sandbox and iterates on the results to solve programming tasks (MBPP) and real-world software engineering issues (SWE-bench).

**Highlights**

- Passes all three official exam scripts with the default configuration: MBPP 5/5, SWE-bench 3/3 (two `sympy` issues and one `django` issue) and sandbox 14/14, with no container left behind.
- Code-first agent loop built from scratch, without any agent orchestration library.
- LLM-generated code runs in a sandbox with AST validation, allowlisted builtins, guarded imports and file access, no network, and a child process with memory and time limits.
- Tools are served over MCP, so the same agent can use any MCP server; SWE-bench tools run inside the task's Docker container.
- [`BENCHMARK_REPORT.md`](BENCHMARK_REPORT.md) compares 8 models from 3 providers on the same tasks, with 4 ablations.

---

## Description

**Agent Smith** is a code-based agentic framework written in Python 3.10, built without any agent orchestration library. Instead of JSON tool calling, the LLM answers with Python code blocks that follow a **Thought → Code → Observation** loop: it reasons about the task, writes code that calls tools as regular Python functions, reads the execution output and refines its solution until it calls `final_answer(...)`.

The project has three main parts:

- **Sandbox:** a configurable execution boundary that restricts what LLM-generated code can do (imports, filesystem, network, time and memory).
- **MCP tool servers:** `mcp_tools_mbpp.py` and `mcp_tools_swebench.py`, exposing the tools the agent needs through the Model Context Protocol.
- **Agents:** `agent_mbpp.py` and `agent_swebench.py`, which drive the loop for each benchmark.

---

## System Architecture

```
+--------------------------------------------------------------+
|                      Agent orchestrator                      |
|        LLM client · system prompt · code extraction          |
+------------------------------+-------------------------------+
                               | code to execute
                               v
+--------------------------------------------------------------+
|                SandboxRunner (parent process)                |
|   AST validation · timeout supervision · tool-call relay     |
|                              |                               |
|               pipe (stdout, stderr, tool calls, result)      |
|                              v                               |
|   +------------------------------------------------------+   |
|   |               Child process (per run)                |   |
|   |  memory limit · allowlisted builtins · guarded open  |   |
|   |  guarded __import__ · network blocked · exec(code)   |   |
|   +------------------------------------------------------+   |
+------------------------------+-------------------------------+
                               | MCP tool calls (stdio / HTTP)
                               v
+--------------------------------------------------------------+
|                         MCP server(s)                        |
|      MBPP: run_tests · SWE-bench: files, search, git, tests  |
+--------------------------------------------------------------+
```

The sandbox and the MCP tools are independent security domains: the sandbox restricts what the generated Python code can do, while MCP tool actions run outside it.

---

## Agent Loop Explanation

- **Thought:** the LLM analyzes the task, previous outputs and errors.
- **Code:** the LLM writes a Python code block (or an equivalent tool-call format that is converted to Python).
- **Observation:** the sandbox executes the code and returns `stdout`, `stderr` and any error (including timeouts and security violations) to the LLM.
- **Termination:** the loop ends when the code calls `final_answer(...)` or when the iteration, token or time limits are reached.

Code extraction supports Python fences, Hermes/JSON `<tool_call>`, Qwen-style `<function=...>`, Anthropic `<invoke>`, and ReAct `Action` / `Action Input`. Bare tool calls are wrapped so return values appear in the Observation.

The LLM is never left guessing what happened:

- When a non-Python format was converted, the Observation starts with a note and shows the code that was actually run.
- When no code was found, the Observation starts with a warning.
- When the code printed nothing, the Observation suggests `print()` or `final_answer(...)`.
- When a run times out, the Observation keeps the partial output.

**Limits.** Before every LLM call the loop checks the remaining time and estimates the size of the next prompt. It stops *before* a call that would exceed the input-token budget. Each call is sent with `max_tokens` set to the remaining output budget (at most 2,048), and its request timeout is tied to the run deadline.

| Limit | MBPP | SWE-bench |
|---|---|---|
| Iterations | 10 | 30 |
| Input tokens | 6,000 | 300,000 |
| Output tokens | 1,500 | 10,000 |
| Time | 120 s | 900 s |

**Providers.** Providers are tried in order, each with its default model:

1. Google Gemini `gemini-3.5-flash-lite`
2. Groq `qwen/qwen3.8-27b`
3. OpenRouter `nvidia/nemotron-3-ultra-550b-a55b:free`

Errors are classified:

- **Transient errors** (503, rate limits) move to the next key or provider, with a back-off of 2/4/8/16 s.
- **Daily-quota and authentication errors** disable that key for the rest of the run.
- **Request-too-large errors** disable that provider for the rest of the run.

**Cleanup (SWE-bench).** The task container is always removed:

- **Normal end or error:** a `finally` block removes it.
- **SIGTERM / SIGINT:** the agent writes the current `git diff` to `solution.json` before cleanup.
- **`kill -9`:** a watchdog process, in its own session, removes the container when the agent dies.

---

## Sandbox Design

The sandbox is the safety boundary between untrusted LLM-generated code and the system. It is configured with a Pydantic model (`SandboxConfig`) that can be loaded from a JSON file (`sandbox_template.json`):

| Field | Default | Purpose |
|---|---|---|
| `authorized_imports` | `math`, `collections.*`, `re`, `json`... | Module allowlist (`pkg.*` also allows submodules) |
| `allowed_directories` | `/testbed`, `/tmp/agent` | Directories the code may access |
| `max_execution_time_seconds` | `30` | Execution timeout |
| `max_memory_mb` | `512` | Memory the code may allocate |

### Security layers

1. **Static analysis (AST), before any execution.** The code is parsed and rejected with a `SecurityError` if it contains:
   - access to dunder attributes or names (`obj.__class__`, `__subclasses__`, `__globals__`, `__builtins__`...), except a small allowlist of harmless ones such as `__init__` or `__name__`;
   - access to frame and code introspection attributes (`gi_frame`, `f_back`, `f_globals`, `tb_frame`...), which can be used to climb the call stack up to the runner's real builtins.

   A syntax error is not raised to the caller: it is returned as a failed execution so the LLM can fix it.

   Imports and calls to `eval`, `exec`, `compile` and `__import__` are **not** rejected statically. They are checked **at run time** by the guards below. This way a blocked import is a normal Python exception (`ImportSecurityError`, both a `SecurityError` and an `ImportError`): the code can catch it, and the lines before it still run. Calling `validate_code_security()` with its default `check_imports=True` keeps the full static check for other callers.

2. **Allowlisted builtins (`BuiltinsGuard`).** The `__builtins__` of the sandboxed code is built from an empty dictionary and only receives an explicit list of safe builtins, the builtin exception classes and `__build_class__` (needed by `class` statements). Everything else does not exist inside the sandbox, including `getattr`, `setattr`, `delattr`, `globals`, `locals`, `vars`, `eval`, `exec`, `compile`, `input` and `breakpoint`. `eval`, `exec` and `compile` exist only as stubs that raise `SecurityError`. Two builtins are replaced by guarded versions:
   - `__import__` checks every import against `authorized_imports` (`pkg.*` also allows submodules) and raises `ImportSecurityError` otherwise;
   - `open` goes through `FileSystemGuard`.

3. **Filesystem restriction (`FileSystemGuard`).** Paths are resolved with `Path.resolve()`, which normalizes `..` and follows symlinks, and are accepted only if they are inside one of the `allowed_directories` (`Path.is_relative_to`). Anything else raises a `SecurityError`.

4. **Network restriction (`NetworkGuard`).** `socket` is not in the default import allowlist, so it cannot be imported. As a second layer, `socket.socket` is replaced during execution by a function that raises `SecurityError`.

5. **Process isolation, memory limit and timeout.** Each `SandboxRunner.run()` forks a new child process to execute the code:
   - **Memory:** the child applies `resource.setrlimit(RLIMIT_AS, ...)` to itself, so the limit never affects the agent. `RLIMIT_AS` limits virtual address space, not resident RAM. The forked child already maps the interpreter and everything the agent imported, so the limit is that baseline plus `max_memory_mb`: the code itself can allocate at most `max_memory_mb`. Exceeding it produces a `MemoryError` that is reported to the LLM.
   - **Timeout:** the parent waits for the child with a deadline and kills it (`process.kill()`) when it expires. We did not use `signal.alarm`/`SIGALRM` because:
     - it only works in the main thread, while the MCP server may run tools in worker threads;
     - Python only runs signal handlers between bytecodes, so a long operation in C (e.g. `10 ** 10 ** 8`) is not interrupted;
     - the `TimeoutError` it raises is an `Exception`, so the sandboxed code could catch it with `except Exception` and keep running.
   - **Side effects:** the code cannot corrupt the agent's state, and patching `socket.socket` only affects the child, so the agent can keep using the network (LLM API, MCP over HTTP) while code runs.

6. **Results (`ExecutionResult`).** The child streams its `stdout` and `stderr` to the parent through a pipe as they are written, so the partial output is kept when the code times out. The result is an immutable dataclass with `success`, `stdout`, `stderr`, `error` and `result_env`. `result_env` holds the final variables of the execution namespace; only picklable values can be sent back, so modules and functions defined by the code are dropped. `SecurityError` and `PermissionError` are re-raised in the parent. `KeyboardInterrupt` and `SystemExit` are also propagated so they reach the agent loop, as the subject requires.

### Known limitations and trade-offs

- **The in-process restrictions can be bypassed with strings.** The AST validator only sees attribute names written in the code. Allowed modules can still access attributes by name at run time: for example, `operator.attrgetter("__class__")`, or a format string such as `"{0.__class__}".format(x)`. Removing `getattr` closes the most direct route, but not these.
- **Process isolation is what limits the damage.** Pure-Python sandboxes (`exec` with restricted globals) are known to be bypassable, so the child process is the real boundary. Even if code escapes the Python-level restrictions, it is still limited in memory and time, is killed at the end of each run and shares no state with the agent. Stronger isolation (seccomp, namespaces, containers) would require tools outside the standard library, which the subject does not allow.
- **`fork` start method.** It makes each run start in a few milliseconds and avoids serializing the sandbox configuration, but it is Unix-only, like `resource`.

---

## Tool Implementation Details

Tools are served by MCP servers and exposed inside the sandbox as regular Python functions. They run in the parent process, outside the sandbox limits, and the sandbox timeout does not count the time spent in them.

- **`final_answer(answer)`**: provided by the sandbox itself, not by an MCP server. It is always available and signals the agent loop that the task is complete.

### MBPP (`mcp_tools_mbpp.py`)

- **`run_tests(code, test_list, test_imports=None)`:** joins the test imports, the candidate code and the assertions, and executes them with `SandboxRunner`. Returns a JSON string `{"success": bool, "output": str}` as required by the subject.

### SWE-bench (`mcp_tools_swebench.py`)

Tools run inside the task Docker container when `SWE_CONTAINER` is set, or against `TESTBED_PATH` for isolated moulinette tool tests.

| Tool | Behavior |
|---|---|
| `read_file(filepath, start_line, end_line)` | Returns the requested lines in `cat -n` style: `<line_number>: <line_content>` |
| `edit_file(filepath, old_str, new_str)` | Replaces an exact string in a file |
| `list_files(directory, pattern)` | Lists the files matching a glob pattern |
| `search_code(pattern, file_pattern)` | grep-like search: `/absolute/path.py:<line_number> <line_content>` |
| `search_function_or_class_definition_in_code(name)` | Finds `def` / `class` definitions, same output format |
| `find_references(name, filepath, line)` | Finds usages of a symbol (whole-word match), same output format |
| `run_command(command, workdir)` | Runs a shell command (60 s timeout) and returns exit code, stdout and stderr |
| `get_patch()` | Returns `git -c core.fileMode=false diff` (never truncated) |
| `run_tests()` | Runs `SWE_BENCH_TEST_CMD`, `/eval.sh` or `pytest` (300 s timeout) |

Path checks resolve against `/testbed` and `/tmp/agent` (plus `TESTBED_PATH` when set). Long tool outputs are truncated to protect the LLM context, except `get_patch`.

---

## Instructions

### Requirements

- Python 3.10
- [`uv`](https://docs.astral.sh/uv/)
- Linux or macOS (the sandbox uses `fork` and the `resource` module)

### Installation

```bash
git clone <repository-url>
cd agent_smith
make install        # runs `uv sync`
```

### API keys

API keys are read from environment variables / `.env`, never hardcoded. Copy the template and fill in your own free-tier keys:

```bash
cp .env.example .env    # GOOGLE_GEMINI_KEYS, GROQ_API_KEYS, OPENROUTER_API_KEYS
```

Each variable accepts one key or a comma-separated list. The singular names (`GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`) also work.

### Configuration files

| File | Configures |
|---|---|
| `sandbox_template.json` | Sandbox: `authorized_imports`, `allowed_directories`, `max_execution_time_seconds` (30), `max_memory_mb` (512) |
| `.env.example` | Models: the API key variables, the provider order and the default model of each provider |
| `agent_smith/orchestrator/config_api.py` | Models: provider URLs and default models in code. `--model-name` / `--provider-url` override them for one run. |

### Sandbox

`uv run sandbox` opens an interactive console where every snippet runs inside the sandbox:

```bash
make run                                               # = uv run sandbox sandbox_template.json
uv run sandbox                                         # ./sandbox_template.json (created with defaults if missing)
uv run sandbox path/to/config.json                     # custom configuration
uv run sandbox --mcp-stdio "python mcp_tools_mbpp.py"  # start an MCP server and expose its tools
uv run sandbox --mcp-server http://localhost:8000/mcp  # connect to a running MCP server
uv run sandbox --help
```

Type one or more lines and an **empty line** to run them. Each snippet runs in a fresh sandbox. `exit`, `quit` or Ctrl+D leave; Ctrl+C stops a running snippet without closing the console.

### Agents

```bash
# MBPP
uv run python -m agent_mbpp --task-file cache/mbpp_task.json \
  --output cache/mbpp_solution.json \
  --model-name "qwen/qwen3.8-27b" --provider-url "https://api.groq.com/openai/v1"

# SWE-bench
uv run python -m agent_swebench --task-file cache/swebench_task.json \
  --output cache/swebench_solution.json \
  --model-name "qwen/qwen3.8-27b" --provider-url "https://api.groq.com/openai/v1"

# Or via moulinette quickstart
cd moulinette
./quickstart.sh mbpp --student-path .. --cache-dir ../cache --task-id 1
./quickstart.sh swebench --student-path .. --cache-dir ../cache --task-id sympy__sympy-14711
```

### Tests and code quality

```bash
make test           # pytest (project tests/)
make lint           # flake8 + mypy
make lint-strict    # flake8 + mypy --strict
make clean          # remove caches and the virtual environment
```

---

## Benchmark Results and Analysis

See [`BENCHMARK_REPORT.md`](BENCHMARK_REPORT.md) for the full multi-model comparison, provider reliability, intermediary metrics and ablation study.

Final code, official exam scripts, default configuration (no `--model-name`):

| Exam | Result | Pass target |
|---|---|---|
| `exam_mbpp.sh` | **5/5** | 4/5 |
| `exam_swebench.sh` | **3/3** (`sympy__sympy-18189`, `sympy__sympy-13480`, `django__django-11066`); no container left behind | 2/3 |
| `exam_sandbox.sh` | **14/14** | 14/14 |

The report has two parts: the final benchmark (Part A) and an earlier benchmark with the agent ablation it led to (Part B). Together they cover **8 models** that served steps (10 requested), **3 providers**, the same **3 SWE-bench tasks**, **3 intermediary metrics** and **4 ablations**.

Key findings:

- **Best SWE-bench model:** `qwen/qwen3.8-27b` on Groq: the only 3/3 in Part A and 8/8 on the trajectories it dominated in Part B, with the fewest input tokens.
- **Runner-up:** `gemini-3.5-flash-lite` on Gemini: 2/3 on its own model and the fastest per step.
- **Why Gemini is first in the shipped order:** the evaluation passes no model name, so the first provider also serves MBPP, and Qwen's reasoning used up MBPP's 1,500-token output budget (MBPP 1/5 with Qwen first, 5/5 with Gemini first).
- **Ablations:**
  - Cross-provider fallback on vs off: Qwen 3/3 → 2/3.
  - Agent fixes v0 → v4: limit violations 3/11 → 0/11 runs.
  - Fallback order: decides the hardest task.
  - Provider order: MBPP 1/5 vs 5/5.
- **Submission discipline:** the intermediary metrics show models (Nemotron-Ultra) that find the fix early but never submit.
- **Robustness:** all runs terminated cleanly and no container was left behind.

The backing `solution.json` files are in [`results/`](results/).

---

## Resources

### References

- Wang et al., *Executable Code Actions Elicit Better LLM Agents* (CodeAct), 2024: <https://arxiv.org/abs/2402.01030>
- Austin et al., *Program Synthesis with Large Language Models* (MBPP), 2021: <https://arxiv.org/abs/2108.07732>
- Jimenez et al., *SWE-bench: Can Language Models Resolve Real-World GitHub Issues?*, 2023: <https://arxiv.org/abs/2310.06770>
- Model Context Protocol specification: <https://modelcontextprotocol.io/>
- MCP Python SDK: <https://github.com/modelcontextprotocol/python-sdk>
- Python documentation: [`ast`](https://docs.python.org/3.10/library/ast.html), [`multiprocessing`](https://docs.python.org/3.10/library/multiprocessing.html), [`resource`](https://docs.python.org/3.10/library/resource.html), [`builtins`](https://docs.python.org/3.10/library/builtins.html)
- Hugging Face *smolagents* documentation, read as a reference for code agents (not used as a dependency, as the subject requires): <https://huggingface.co/docs/smolagents>

### Use of AI
- **Code review of the sandbox:** finding bugs and bad practices, such as imports failing inside the sandbox, the runner failing on `pkg.*` patterns, MBPP tests executed without the sandbox, and SWE-bench tools without path validation.
- **Sandbox design discussion:** the trade-offs between in-process `exec` and a child process, the builtins allowlist, the AST checks against sandbox escapes, and how to apply memory limits without affecting the agent.
- **Benchmark runs and analysis:** scripting the multi-model runs, extracting the metrics from the `solution.json` files and drafting `BENCHMARK_REPORT.md`. We chose the models and tasks and checked the conclusions against the data.
- **Agent fixes found by the benchmark and the exam scripts:** budget checks before each LLM call, SIGTERM handling, error classification, the container watchdog and the runtime import guard. Each fix came with unit tests, and we reviewed and reran it with the official exam scripts.
- **Documentation:** help structuring and reviewing this README and the benchmark report.

All AI output was reviewed by us. We can explain and modify every part of the code.