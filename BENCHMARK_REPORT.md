# Agent Smith — SWE-bench Model Benchmark Report

> **Run date:** 2026-12-09 · **Host:** Fedora 45 (kernel 7.3.8) · **Container engine:** Podman 6.2.1 (Docker CLI 29.10.1 routed to Podman) · **Agent:** `agent_swebench.py` at commit `efc333a` (unmodified)

## 0. Executive Summary

We ran 8 free-tier models from 3 free providers (OpenRouter `:free`, Groq, Google Gemini) on 3 SWE-bench instances. That makes **24 benchmark runs plus 1 retry**, every one through `uv run python agent_swebench.py` with an explicit `--provider-url` and `--model-name`. We checked each patch independently with the course moulinette (`moulinette_eval validate swebench`). The moulinette applies the patch inside the official SWE-bench image and runs the FAIL_TO_PASS / PASS_TO_PASS tests.

Key results:

* **The best model in practice is `qwen/qwen3.8-27b` on Groq.** On the trajectories it served alone it was the cheapest and most precise model: 2/2 resolved, 6–7 iterations, about 10–20k input tokens and under 1k output tokens per task. It also carried **8 of the 9 trajectories it dominated** to a verified fix, including six runs where it was only reached through provider fallback.
* **`gemini-3.5-flash-lite` is the fastest model by a wide margin:** about 1.2 s per LLM call and 22–37 s per solved task. It is also the most token-hungry, at 224k input tokens per task on average, and it ran out of input-token budget on `sympy__sympy-14711`.
* **`nvidia/nemotron-3-ultra-550b-a55b:free` (OpenRouter)** finds the bug quickly but has poor *submission discipline*. It fixed `pydata__xarray-4629` correctly at step 21, then spent the remaining 9 iterations re-testing and never called `final_answer`.
* **Results for 2 of the 8 requested models were never produced by those models.** On `google/gemma-4-31b-it:free` and `nvidia/nemotron-3.5-super-vl:free`, **0 % of the steps** were served by the requested model. The OpenRouter account hit its `free-models-per-day` quota at about 10:12, and the agent's provider fallback silently sent every step to Groq/Qwen (and some to Gemini Flash-Lite). Their 3/3 "resolved" rows are really Qwen results. The agent reports them as successes of the requested model, which is the most important observability finding of this report.
* **Three models scored 0 because of integration problems, not reasoning.** `gemini-3.5-flash` spent its whole output budget on hidden reasoning tokens (52,869 output tokens and empty content in a single call). `gemini-3.1-flash-lite` and `openai/gpt-oss-120b` (Groq) try to emit **native function calls**, which the plain-text ReAct agent cannot accept (`MALFORMED_FUNCTION_CALL` / `400 Tool choice is none, but model called a tool`).
* **Agent `success` is not correctness.** `success` only means "`final_answer` was called". `gpt-oss-120b` reported `success: true` on `sympy__sympy-14711` with a hand-written, invalid diff that does not resolve the issue (`RESOLVED_NO`). An earlier, discarded run reported `success: true` while every tool call had failed.
* **Ablation (§7.1): fixing the budget checks, SIGTERM handling and retries removes every limit violation.** With `gemini-3.5-flash-lite` on the same tasks, v0 broke a hard limit in 3 of 11 runs and v4 in 0 of 11. MBPP went from 4/5 to 5/5. SWE-bench stayed at 4/6, because the model never edits a file on `sympy__sympy-14711`.
* **Final pipeline (§9): Gemini Flash-Lite first, Qwen second.** The exam scripts pass no model name, and Qwen's reasoning used up MBPP's 1,500-token output budget. With this order, the final code passed the official exam scripts with MBPP 5/5, SWE-bench 3/3 and sandbox 14/14.
* **Container hygiene is correct.** All 25 runs, including the SIGTERM-killed timeout, removed their containers (`docker ps -a` was empty after every stream and at the end).

---

## 1. Setup & Methodology

### 1.1 Environment

| Item | Value |
| :--- | :--- |
| OS | Fedora 45, kernel `7.3.8-300.fc45.x86_64` |
| Container engine | **Podman 6.2.1** (rootless). The `docker` CLI (Docker Engine Community 29.10.1) is installed, but `/var/run/docker.sock` is not accessible to the user (`permission denied`). |
| Python / package manager | Python 3.10.22 (project `.venv`), `uv` 0.13.4 |
| Orchestrator | `SWEBenchOrchestrator` → `BaseOrchestrator.run()` (Thought → Python code → Observation loop) with `LLMProviderManager` (multi-key rotation + cross-provider fallback) and an MCP stdio tool server (`mcp_tools_swebench.py`: `read_file`, `edit_file`, `search_code`, `run_command`, `run_tests`, `get_patch`, …) executing via `docker exec` inside the task container |
| SWE-bench images | `swebench/sweb.eval.x86_64.{sympy_1776_sympy-14711, sympy_1776_sympy-13480, pydata_1776_xarray-4629}:latest` (pre-pulled, 2.8 / 2.8 / 5.3 GB) |
| Validator | `moulinette/` → `uv run moulinette_eval validate swebench <task> <solution>` (Docker SDK, pointed to the Podman socket) |

**How Docker was mapped to Podman, without code changes.** The agent shells out to the literal `docker` binary in two places: in the orchestrator, and again inside the MCP tool server subprocess.

1. *First attempt:* `systemctl --user start podman.socket` + `DOCKER_HOST=unix:///run/user/1000/podman/podman.sock`. This works for the orchestrator (container start and cleanup) but **not for the tools**. The MCP SDK launches the tool server with a whitelisted environment (PATH, HOME, …) plus `mcp_env`, so `DOCKER_HOST` is dropped. Every `docker exec` in the tools failed with `permission denied … /var/run/docker.sock`. See [Finding F1](#f1). Those runs were discarded and archived in [`results/invalid_run_mcp_docker_host/`](results/invalid_run_mcp_docker_host/).
2. *Adopted solution:* a two-line `docker` shim placed first on `PATH`. PATH *is* inherited by the MCP server.
   ```sh
   #!/bin/sh
   exec /usr/bin/podman "$@"
   ```
   The moulinette validator uses the Docker Python SDK rather than the CLI, so it ran with `DOCKER_HOST` set to the Podman socket.

### 1.2 Providers & keys (free tiers only)

Keys are read **only** from `.env` via `config_api.get_providers_config()`, as comma-separated lists. Nothing is hardcoded and no key appears in any artefact. Each provider had **2 keys**.

| Provider | Base URL | Keys | Default (fallback) model in `config_api.py` |
| :--- | :--- | :-: | :--- |
| OpenRouter (`:free` models) | `https://openrouter.ai/api/v1` | 2 | `nvidia/nemotron-3-ultra-550b-a55b:free` |
| Groq (free tier) | `https://api.groq.com/openai/v1` | 2 | `qwen/qwen3.8-27b` |
| Google Gemini (AI Studio free tier, OpenAI-compatible endpoint) | `https://generativelanguage.googleapis.com/v1beta/openai/` | 2 | `gemini-3.5-flash-lite` |

No OpenAI endpoint and no paid model was used. When `--provider-url` matches a configured provider, the manager orders the providers as *[requested provider, others in config order]*. On errors it rotates keys first, then providers. On cross-provider fallback it switches to the **fallback provider's default model** (see §5.3).

### 1.3 Models evaluated (8 requested, ≥ 5 genuinely exercised)

| # | Model | Provider | Notes |
| :-: | :--- | :--- | :--- |
| 1 | `nvidia/nemotron-3-ultra-550b-a55b:free` | OpenRouter | Served 100 % of its own steps |
| 2 | `nvidia/nemotron-3.5-super-vl:free` | OpenRouter | **0 % served by itself** (OpenRouter daily quota exhausted → fallback) |
| 3 | `google/gemma-4-31b-it:free` | OpenRouter | **0 % served by itself** (rate-limited upstream already at the smoke test, then daily quota) |
| 4 | `qwen/qwen3.8-27b` | Groq | 58 % of its own steps; Groq per-request TPM limit pushed later steps to fallback |
| 5 | `openai/gpt-oss-120b` | Groq | 80 % of its own steps |
| 6 | `gemini-3.5-flash-lite` | Google Gemini | 100 % |
| 7 | `gemini-3.5-flash` | Google Gemini | 100 % |
| 8 | `gemini-3.1-flash-lite` | Google Gemini | 100 % (added once models 2–3 turned out to be untestable) |

Six models (1, 4, 5, 6, 7, 8) were genuinely evaluated on their own outputs across 3 providers. Models 2 and 3 are kept in the report as resilience evidence.

### 1.4 SWE-bench tasks

Tasks were dumped with `moulinette_eval dump swebench --task-id …` into [`results/tasks/`](results/tasks/):

| Instance | Repo | Why it was selected |
| :--- | :--- | :--- |
| [`sympy__sympy-13480`](results/tasks/sympy__sympy-13480.json) | sympy/sympy | *Easy / localised:* `NameError` typo (`cotm` → `cothm`) in `coth.eval`. The stack trace in the issue points straight at the line. Tests whether a model can do a minimal, surgical fix. |
| [`sympy__sympy-14711`](results/tasks/sympy__sympy-14711.json) | sympy/sympy | *Medium / semantic:* `sum([N.x, 0*N.x])` raises `TypeError`. The model has to understand Python's `sum` start value and `Vector.__add__`/`__radd__`. It also requires reading a large file (`vector.py`, about 750 lines), which stresses the context and token budget. |
| [`pydata__xarray-4629`](results/tasks/pydata__xarray-4629.json) | pydata/xarray | *Different repo and stack:* aliasing bug (`combine_attrs="override"` returns the same dict instead of a copy). The issue names the exact line. Larger image (5.3 GB) and a heavier test suite. |

### 1.5 Limits & run parameters

| Parameter | Value (hard-coded in `SWEBenchOrchestrator`) |
| :--- | :--- |
| Max iterations | 30 |
| Max input tokens (cumulative) | 300,000 |
| Max output tokens (cumulative) | 10,000 |
| Max wall time | 900 s (checked between iterations) |
| Temperature / stop | `0.2` / `["</end_code>", "<end_code>", "</tool_call>"]` |
| External guard | `timeout -s TERM 1000` around each run (so the agent's SIGTERM handler can clean the container) |

**Execution layout.** There was one sequential stream per provider, and the 3 streams ran in parallel. Task order was rotated per stream so that evaluation-log timestamps cannot collide. Each run:

```bash
uv run python agent_swebench.py \
  --task-file results/tasks/<task>.json \
  --output    results/<provider>_<model>_<task>.json \
  --model-name <model> --provider-url <url>
```

Model names are sanitised in file names (`/` and `:` → `-`). Agent stdout/stderr is also stored in `results/logs/<same-name>.log`. The per-run start/end timeline is in [`results/logs/_runs.log`](results/logs/_runs.log), and `docker ps -a` snapshots taken after each run are in [`results/logs/_docker_ps.log`](results/logs/_docker_ps.log).

---

## 2. Global Comparison Table (per model)

*`success` (agent)* is what the agent reports, i.e. `final_answer` was called. *Verified resolved* is the moulinette's verdict after it ran the SWE-bench tests on the patch. Latency is the mean `request_time_ms` per step, and includes retry back-off time. *Retries* is the sum of per-step `retries`. Rotations and fallbacks are counted from the `[Token Rotation]` / `[Provider Fallback]` log lines.

| Provider | Model (requested) | Tasks run | `success` (agent) | Verified resolved | Avg iter. | Input tokens total / avg | Output tokens total / avg | Agent time total / avg (s) | Avg LLM latency per step (s) | Retries | Key rotations / provider fallbacks | Steps actually served by requested model |
|:--|:--|:-:|:-:|:-:|--:|--:|--:|--:|--:|--:|:-:|:-:|
| OpenRouter | `nvidia/nemotron-3-ultra-550b-a55b:free` | 3 | 1/3 | 1/3 | 26.7 | 657,437 / 219,145 | 10,204 / 3,401 | 537.5 / 179.2 | 5.1 | 2 | 2 / 0 | 80/80 (100%) |
| OpenRouter | `nvidia/nemotron-3.5-super-vl:free` ⚠️ | 3 (+1 timed-out attempt) | 3/3 | 3/3 ⚠️ | 13.3 | 174,794 / 58,264 | 3,684 / 1,228 | 951.4 / 317.1 | 23.3 | 105 | 59 / 46 | **0/40 (0%)** |
| OpenRouter | `google/gemma-4-31b-it:free` ⚠️ | 3 | 3/3 | 3/3 ⚠️ | 12.0 | 135,542 / 45,180 | 2,616 / 872 | 584.5 / 194.8 | 15.6 | 80 | 40 / 40 | **0/36 (0%)** |
| Groq | `qwen/qwen3.8-27b` | 3 | 2/3 | 2/3 | 14.3 | 274,034 / 91,344 | 3,932 / 1,310 | 782.9 / 261.0 | 17.5 | 55 | 36 / 19 | 25/43 (58%) |
| Groq | `openai/gpt-oss-120b` | 3 | 2/3 | **1/3** | 14.7 | 142,461 / 47,487 | 25,970 / 8,656 | 653.3 / 217.8 | 14.2 | 38 | 20 / 18 | 35/44 (80%) |
| Google Gemini | `gemini-3.5-flash-lite` | 3 | 2/3 | 2/3 | 21.3 | 673,238 / 224,412 | 6,420 / 2,140 | **112.3 / 37.4** | **1.2** | 1 | 1 / 0 | 64/64 (100%) |
| Google Gemini | `gemini-3.5-flash` | 3 | 0/3 | 0/3 | 3.3 | 16,560 / 5,520 | **120,096 / 40,032** | 637.4 / 212.5 | 17.6 | 0 | 0 / 0 | 10/10 (100%) |
| Google Gemini | `gemini-3.1-flash-lite` | 3 | 0/3 | 0/3 | 27.7 | 176,154 / 58,718 | 66,280 / 22,093 | 1955.8 / 651.9 | 21.5 | 0 | 0 / 0 | 83/83 (100%) |

⚠️ = the requested model never answered. The row measures the fallback chain (mostly `qwen/qwen3.8-27b` on Groq), not the model in the first column.

**Effective, attribution-corrected view.** This groups runs by the model that served most of the steps:

| Model that actually did the work | Runs dominated | Verified resolved | Notes |
| :--- | :-: | :-: | :--- |
| `qwen/qwen3.8-27b` (Groq) | 8 | **8/8** | 2 as primary, 6 via fallback from OpenRouter (Gemma/Super-VL rows). Includes **the fix for the hardest task (14711) in both runs that solved it**. In both, Gemini Flash-Lite then submitted it as the next fallback hop. |
| `gemini-3.5-flash-lite` (Gemini) | 3 | 2/3 | Fastest; 14711 failed on the input-token budget. |
| `nvidia/nemotron-3-ultra-550b-a55b:free` (OpenRouter) | 4 | 1/4 | Includes the `qwen` 14711 run, where Nemotron took over after Qwen had already applied a correct fix, then failed to submit it. |
| `openai/gpt-oss-120b` (Groq) | 3 | 1/3 | Mostly prose diffs instead of tool calls. |
| `gemini-3.5-flash` / `gemini-3.1-flash-lite` | 3 / 3 | 0/3 / 0/3 | Integration-level failures (§5.2). |

---

## 3. Per-task Breakdown & Evidence

Each row links to the agent's solution JSON in `results/`, the moulinette validation transcript in `results/validation/`, and the agent's captured stdout in `evaluations/swebench/<timestamp>/<task>/`. That `evaluations/` directory also holds `solution.json`, `stderr.log` and `task.json` for the run.

| Model (requested) | Provider | Task | `success` | Verified (moulinette) | Iter. | Requests | In tok | Out tok | Agent time (s) | Retries | Steps served by requested model | Evidence |
|:--|:--|:--|:-:|:-:|--:|--:|--:|--:|--:|--:|:--|:--|
| `nvidia/nemotron-3-ultra-550b-a55b:free` | OpenRouter | `sympy__sympy-13480` | ✅ | ✅ RESOLVED_FULL | 29 | 30 | 142,108 | 2,545 | 225.5 | 1 | 100% (nemotron-3-ultra×29) | [json](results/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_sympy__sympy-13480.json) · [validation](results/validation/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_10-12-14/sympy__sympy-13480/stdout.log) |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | OpenRouter | `sympy__sympy-14711` | ❌ | ❌ no patch | 21 | 21 | 300,885 | 2,950 | 135.2 | 0 | 100% (nemotron-3-ultra×21) | [json](results/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_sympy__sympy-14711.json) · [validation](results/validation/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_10-08-16/sympy__sympy-14711/stdout.log) |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | OpenRouter | `pydata__xarray-4629` | ❌ | ❌ no patch | 30 | 31 | 214,444 | 4,709 | 176.8 | 1 | 100% (nemotron-3-ultra×30) | [json](results/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_pydata__xarray-4629.json) · [validation](results/validation/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_10-15-22/pydata__xarray-4629/stdout.log) |
| `nvidia/nemotron-3.5-super-vl:free` | OpenRouter | `sympy__sympy-13480` | ✅ | ✅ RESOLVED_FULL | 6 | 18 | 9,994 | 503 | 62.3 | 12 | 0% (qwen3.8-27b×6) | [json](results/openrouter_nvidia-nemotron-3.5-super-vl-free_sympy__sympy-13480.json) · [validation](results/validation/openrouter_nvidia-nemotron-3.5-super-vl-free_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_10-33-26/sympy__sympy-13480/stdout.log) |
| `nvidia/nemotron-3.5-super-vl:free` (attempt 1) | OpenRouter | `sympy__sympy-14711` | — | — (killed at 1000 s, rc=124, no JSON) | — | — | — | — | 1010 (wall) | — | — | [empty log](results/logs/openrouter_nvidia-nemotron-3.5-super-vl-free_sympy__sympy-14711.attempt1_timeout.log) · see [F5](#f5) |
| `nvidia/nemotron-3.5-super-vl:free` (attempt 2) | OpenRouter | `sympy__sympy-14711` | ✅ | ✅ RESOLVED_FULL | 26 | 103 | 143,876 | 2,296 | 745.0 | 77 | 0% (qwen3.8-27b×20, gemini-3.5-flash-lite×6) | [json](results/openrouter_nvidia-nemotron-3.5-super-vl-free_sympy__sympy-14711.json) · [validation](results/validation/openrouter_nvidia-nemotron-3.5-super-vl-free_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_10-59-05/sympy__sympy-14711/stdout.log) |
| `nvidia/nemotron-3.5-super-vl:free` | OpenRouter | `pydata__xarray-4629` | ✅ | ✅ RESOLVED_FULL | 8 | 24 | 20,924 | 885 | 144.1 | 16 | 0% (qwen3.8-27b×8) | [json](results/openrouter_nvidia-nemotron-3.5-super-vl-free_pydata__xarray-4629.json) · [validation](results/validation/openrouter_nvidia-nemotron-3.5-super-vl-free_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_10-36-02/pydata__xarray-4629/stdout.log) |
| `google/gemma-4-31b-it:free` | OpenRouter | `sympy__sympy-13480` | ✅ | ✅ RESOLVED_FULL | 6 | 18 | 9,992 | 502 | 63.8 | 12 | 0% (qwen3.8-27b×6) | [json](results/openrouter_google-gemma-4-31b-it-free_sympy__sympy-13480.json) · [validation](results/validation/openrouter_google-gemma-4-31b-it-free_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_10-44-41/sympy__sympy-13480/stdout.log) |
| `google/gemma-4-31b-it:free` | OpenRouter | `sympy__sympy-14711` | ✅ | ✅ RESOLVED_FULL | 23 | 77 | 105,428 | 1,274 | 432.3 | 54 | 0% (qwen3.8-27b×19, gemini-3.5-flash-lite×4) | [json](results/openrouter_google-gemma-4-31b-it-free_sympy__sympy-14711.json) · [validation](results/validation/openrouter_google-gemma-4-31b-it-free_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_10-43-26/sympy__sympy-14711/stdout.log) |
| `google/gemma-4-31b-it:free` | OpenRouter | `pydata__xarray-4629` | ✅ | ✅ RESOLVED_FULL | 7 | 21 | 20,122 | 840 | 88.4 | 14 | 0% (qwen3.8-27b×7) | [json](results/openrouter_google-gemma-4-31b-it-free_pydata__xarray-4629.json) · [validation](results/validation/openrouter_google-gemma-4-31b-it-free_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_10-46-21/pydata__xarray-4629/stdout.log) |
| `qwen/qwen3.8-27b` | Groq | `sympy__sympy-13480` | ✅ | ✅ RESOLVED_FULL | 6 | 6 | 9,994 | 503 | 41.2 | 0 | 100% (qwen3.8-27b×6) | [json](results/groq_qwen-qwen3.8-27b_sympy__sympy-13480.json) · [validation](results/validation/groq_qwen-qwen3.8-27b_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_10-06-45/sympy__sympy-13480/stdout.log) |
| `qwen/qwen3.8-27b` | Groq | `sympy__sympy-14711` | ❌ | ❌ no patch | 30 | 85 | 243,788 | 2,495 | 579.4 | 55 | 40% (nemotron-3-ultra×17, qwen3.8-27b×12, gemini-3.5-flash-lite×1) | [json](results/groq_qwen-qwen3.8-27b_sympy__sympy-14711.json) · [validation](results/validation/groq_qwen-qwen3.8-27b_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_10-19-31/sympy__sympy-14711/stdout.log) |
| `qwen/qwen3.8-27b` | Groq | `pydata__xarray-4629` | ✅ | ✅ RESOLVED_FULL | 7 | 7 | 20,252 | 934 | 162.3 | 0 | 100% (qwen3.8-27b×7) | [json](results/groq_qwen-qwen3.8-27b_pydata__xarray-4629.json) · [validation](results/validation/groq_qwen-qwen3.8-27b_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_10-09-40/pydata__xarray-4629/stdout.log) |
| `openai/gpt-oss-120b` | Groq | `sympy__sympy-13480` | ✅ | ✅ RESOLVED_FULL | 25 | 41 | 80,212 | 5,734 | 239.9 | 16 | 84% (gpt-oss-120b×21, gemini-3.5-flash-lite×4) | [json](results/groq_openai-gpt-oss-120b_sympy__sympy-13480.json) · [validation](results/validation/groq_openai-gpt-oss-120b_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_10-23-42/sympy__sympy-13480/stdout.log) |
| `openai/gpt-oss-120b` | Groq | `sympy__sympy-14711` | ✅ | ❌ RESOLVED_NO | 10 | 23 | 25,906 | 9,258 | 208.4 | 13 | 70% (gpt-oss-120b×7, gemini-3.5-flash-lite×3) | [json](results/groq_openai-gpt-oss-120b_sympy__sympy-14711.json) · [validation](results/validation/groq_openai-gpt-oss-120b_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_10-30-59/sympy__sympy-14711/stdout.log) |
| `openai/gpt-oss-120b` | Groq | `pydata__xarray-4629` | ❌ | ❌ no patch | 9 | 19 | 36,343 | 10,978 | 205.0 | 9 | 78% (gpt-oss-120b×7, gemini-3.5-flash-lite×2) | [json](results/groq_openai-gpt-oss-120b_pydata__xarray-4629.json) · [validation](results/validation/groq_openai-gpt-oss-120b_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_10-27-19/pydata__xarray-4629/stdout.log) |
| `gemini-3.5-flash-lite` | Google Gemini | `sympy__sympy-13480` | ✅ | ✅ RESOLVED_FULL | 16 | 16 | 122,680 | 1,224 | 22.7 | 0 | 100% (gemini-3.5-flash-lite×16) | [json](results/gemini_gemini-3.5-flash-lite_sympy__sympy-13480.json) · [validation](results/validation/gemini_gemini-3.5-flash-lite_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_10-08-23/sympy__sympy-13480/stdout.log) |
| `gemini-3.5-flash-lite` | Google Gemini | `sympy__sympy-14711` | ❌ | ❌ no patch | 29 | 30 | 313,279 | 3,916 | 52.2 | 1 | 100% (gemini-3.5-flash-lite×29) | [json](results/gemini_gemini-3.5-flash-lite_sympy__sympy-14711.json) · [validation](results/validation/gemini_gemini-3.5-flash-lite_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_10-07-48/sympy__sympy-14711/stdout.log) |
| `gemini-3.5-flash-lite` | Google Gemini | `pydata__xarray-4629` | ✅ | ✅ RESOLVED_FULL | 19 | 19 | 237,279 | 1,280 | 37.4 | 0 | 100% (gemini-3.5-flash-lite×19) | [json](results/gemini_gemini-3.5-flash-lite_pydata__xarray-4629.json) · [validation](results/validation/gemini_gemini-3.5-flash-lite_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_10-06-45/pydata__xarray-4629/stdout.log) |
| `gemini-3.5-flash` | Google Gemini | `sympy__sympy-13480` | ❌ | ❌ no patch | 5 | 6 | 6,771 | 40,845 | 157.7 | 0 | 100% (gemini-3.5-flash×5) | [json](results/gemini_gemini-3.5-flash_sympy__sympy-13480.json) · [validation](results/validation/gemini_gemini-3.5-flash_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_10-19-35/sympy__sympy-13480/stdout.log) |
| `gemini-3.5-flash` | Google Gemini | `sympy__sympy-14711` | ❌ | ❌ no patch | 4 | 5 | 6,080 | 26,382 | 236.0 | 0 | 100% (gemini-3.5-flash×4) | [json](results/gemini_gemini-3.5-flash_sympy__sympy-14711.json) · [validation](results/validation/gemini_gemini-3.5-flash_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_10-16-46/sympy__sympy-14711/stdout.log) |
| `gemini-3.5-flash` | Google Gemini | `pydata__xarray-4629` | ❌ | ❌ no patch | 1 | 2 | 3,709 | 52,869 | 243.7 | 0 | 100% (gemini-3.5-flash×1) | [json](results/gemini_gemini-3.5-flash_pydata__xarray-4629.json) · [validation](results/validation/gemini_gemini-3.5-flash_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_10-12-38/pydata__xarray-4629/stdout.log) |
| `gemini-3.1-flash-lite` | Google Gemini | `sympy__sympy-13480` | ❌ | ❌ no patch | 30 | 30 | 54,405 | 512 | 667.1 | 0 | 100% (gemini-3.1-flash-lite×30) | [json](results/gemini_gemini-3.1-flash-lite_sympy__sympy-13480.json) · [validation](results/validation/gemini_gemini-3.1-flash-lite_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_11-15-12/sympy__sympy-13480/stdout.log) |
| `gemini-3.1-flash-lite` | Google Gemini | `sympy__sympy-14711` | ❌ | ❌ no patch | 23 | 24 | 42,204 | 65,714 | 846.3 | 0 | 100% (gemini-3.1-flash-lite×23) | [json](results/gemini_gemini-3.1-flash-lite_sympy__sympy-14711.json) · [validation](results/validation/gemini_gemini-3.1-flash-lite_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_11-03-54/sympy__sympy-14711/stdout.log) |
| `gemini-3.1-flash-lite` | Google Gemini | `pydata__xarray-4629` | ❌ | ❌ no patch | 30 | 30 | 79,545 | 54 | 442.4 | 0 | 100% (gemini-3.1-flash-lite×30) | [json](results/gemini_gemini-3.1-flash-lite_pydata__xarray-4629.json) · [validation](results/validation/gemini_gemini-3.1-flash-lite_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_11-22-46/pydata__xarray-4629/stdout.log) |

**Per-task resolution, verified, across the 24 scored runs:**

| Task | Resolved | Notes |
| :--- | :-: | :--- |
| `sympy__sympy-13480` (easy) | 6/8 | Every model that produced code solved it. Only `gemini-3.5-flash` and `gemini-3.1-flash-lite` failed (integration problems). |
| `pydata__xarray-4629` (localised, other repo) | 4/8 | Nemotron-Ultra had a correct fix but never submitted it. |
| `sympy__sympy-14711` (semantic, large file) | 2/8 | Both solves came from Qwen-dominated fallback trajectories. Every primary model failed here. |

**Discarded artefacts** (kept for transparency): [`results/invalid_run_mcp_docker_host/`](results/invalid_run_mcp_docker_host/), the first launch, in which the tool server could not reach Podman ([F1](#f1)). The matching agent log is `evaluations/swebench/2026-12-09_10-04-40/pydata__xarray-4629/`.

---

## 4. Provider Reliability

| Model / Provider | Avg. response time per step (ms) | Max step latency (ms) | Total retries | Error breakdown (from `stdout.log`) | Availability / quota notes |
| :--- | :-: | :-: | :-: | :--- | :--- |
| `nemotron-3-ultra-550b:free` (OpenRouter) | 5,132 | 30,771 | 2 | 2× `429 free-models-per-day` | Fully served until the daily cap hit at about 10:12. Each 429 was absorbed by rotating to key 2. |
| `nemotron-3.5-super-vl:free` (OpenRouter) | 23,288 | 56,469 | 105 | 80× `429 free-models-per-day`, 25× Groq TPM | **Unavailable**: OpenRouter's daily free quota was exhausted for both keys. |
| `gemma-4-31b-it:free` (OpenRouter) | 15,606 | 57,738 | 80 | 72× `429 free-models-per-day`, 8× Groq TPM | **Unavailable**. It was already "temporarily rate-limited upstream" during the pre-run smoke test. |
| `qwen3.8-27b` (Groq) | 17,482 | 57,326 | 55 | 36× Groq TPM (`Limit 7000, Requested 8650–9474`), 19× OpenRouter 429 (during fallback) | Fast and stable while the prompt stays under about 7k tokens. Any single request above the per-minute token limit is rejected outright, and retrying cannot fix it. |
| `gpt-oss-120b` (Groq) | 14,195 | 54,410 | 38 | 19× `400 Tool choice is none, but model called a tool`, 18× OpenRouter 429, 1× Groq TPM (`Limit 8000`) | The service was available. The 400s are a *model/agent format incompatibility*, not an outage. |
| `gemini-3.5-flash-lite` (Gemini) | **1,220** | 4,642 | 1 | 1× `429` (key 1 → key 2 rotation succeeded) | Very stable and fast. |
| `gemini-3.5-flash` (Gemini) | 17,576 | 119,941 | 0 | — | Available, but each call spends 25k–53k hidden "thinking" tokens. |
| `gemini-3.1-flash-lite` (Gemini) | 21,519 | 188,613 | 0 | — (the HTTP calls "succeed") | Every response was empty: `finish_reason = MALFORMED_FUNCTION_CALL` ([F7](#f7)). Latency is high and erratic. |

Latency here includes the exponential back-off sleeps of the retry loop (`2^(attempt % 3)` s), which is why it is inflated for chains with many retries.

---

## 5. Behaviour & Resilience Analysis

### 5.1 Quality of the generated patches

* **Minimal and canonical (best):** `qwen3.8-27b` produced the one-line canonical fixes. It changed `cotm` → `cothm` in `hyperbolic.py`, and `return variable_attrs[0]` → `return dict(variable_attrs[0])` in `merge.py`, with a 13-line diff and no unrelated changes. On 14711, Qwen (in the two fallback trajectories) restored the commented-out `if other == 0: return self` in `Vector.__add__`, which is the upstream fix. Gemini Flash-Lite, as the next hop, then submitted it.
* **Correct but with test additions:** `gemini-3.5-flash-lite` fixed the bug *and* added a regression test (`test_merge_attrs_override_copy`, and new asserts in `test_hyperbolic.py`). That is good engineering practice, and the extra test does not break PASS_TO_PASS.
* **Invalid / hallucinated diffs:** `gpt-oss-120b` often *wrote* a unified diff in prose (`--- a/… +++ b/… @@` with no line numbers) instead of calling `edit_file`. On 14711 it then passed that handcrafted diff to `final_answer`, which gave `success: true` and `RESOLVED_NO`. On 13480 the submitted "patch" still contained the tool wrapper text (`Exit code: 0\nSTDOUT: diff --git …`), because it passed the `run_command` result rather than `get_patch()`. The moulinette's patch application tolerated the prefix.
* **Fixed but never submitted:** Nemotron-Ultra edited `merge.py` correctly at step 21 on xarray and confirmed it with its own reproducer and `pytest`. It then used every remaining iteration on re-tests and `git stash` / `stash pop`, and never called `final_answer`. In the `qwen` 14711 run, Qwen applied the right fix at step 11. Nemotron-Ultra then took over through fallback, spent 17 steps re-verifying, and the run ended at 30 iterations with no submission.

### 5.2 Adherence to the tool / code format

The agent expects plain-text ReAct with fenced ```` ```python ```` blocks that call the Python tool functions. `extract_code()` treats any response without a code block as raw code and adds a formatting warning.

| Model | Formatting warnings (steps without a code block) | Observed behaviour |
| :--- | :-: | :--- |
| `qwen3.8-27b` | 0 | Perfect adherence. One tool call per turn, always `print`s the result. |
| `nemotron-3-ultra` | 0 (but 12 Python `SyntaxError`s, 7 on xarray) | Correct format, but it repeatedly built shell heredocs and nested quotes inside `run_command('…')` strings, which broke Python parsing. It once tried `import xarray` inside the sandbox (`SecurityError: Unauthorized import`). |
| `gemini-3.5-flash-lite` | 6 / 64 | Mostly compliant. It occasionally narrated without code and often duplicated `print(content)`. It got confused by `search_code`'s `file_pattern` semantics (`search_code('__', 'sympy/…/vector.py')` → "No matches"), which wasted about 5 steps on 14711. |
| `gpt-oss-120b` | 38 / 44 | Emits Harmony-style native tool calls. Groq rejects these (`400 Tool choice is none, but model called a tool`) or returns empty content. Otherwise it writes diffs as prose. |
| `gemini-3.5-flash` | 10 / 10 | Returned **empty content**. All tokens went to hidden reasoning (40k–53k per call), so the cumulative 10k output budget was exceeded at step 1–5. |
| `gemini-3.1-flash-lite` | 83 / 83 | Every response was empty. We replayed the agent's first request directly against the API and got `finish_reason: "function_call_filter: MALFORMED_FUNCTION_CALL"` with 0 completion tokens, both with and without the agent's `stop` list. The model reads the "Available functions" manual as a tool schema and tries a native call that the endpoint filters out. |

### 5.3 Quota / rate-limit management (key rotation & fallback)

How `LLMProviderManager.call_llm()` behaves (`agent_smith/orchestrator/llm_manager.py:103-171`):

1. On any exception it rotates to the next key of the same provider (`[Token Rotation]`). After the last key it moves to the next provider (`[Provider Fallback]`) **and switches to that provider's default model** (`_model_for_provider`, `llm_manager.py:64`).
2. At the start of every new step it resets to provider 0 and the primary model (`[Provider Restore]`, `llm_manager.py:108`).
3. It gives up after `2 × total_keys` attempts (12 here), sleeping `2^(attempt % 3)` s between attempts.

Observed effects:

* **Rotation works as designed for transient 429s.** Single 429s on Gemini key 1 and OpenRouter key 1 were absorbed by key 2 with one retry and no fallback.
* **Rotation is useless against account-level caps.** Both OpenRouter keys hit `free-models-per-day` together, which suggests the same account or the same daily allowance. The same is true for *request-size* limits: Groq rejects any single request larger than the model's TPM (7,000 tokens for Qwen), whichever key is used. Neither error can be fixed by retrying, yet the manager retries them.
* **Restore-every-step makes this expensive.** Once OpenRouter was exhausted, every step of a "Gemma" or "Super-VL" run started with 2 doomed OpenRouter calls and 2 back-off sleeps before falling back to Groq. That is why those runs show 2–4 retries per step (`total_requests` = 18 for a 6-step run) and 10–28 s of average latency.
* **Fallback silently changes the model under test.** The chosen model is recorded per step in `StepMetrics.model_name`, but `SolutionOutput` reports `success` at the run level with no attribution. Gemma and Super-VL "scored" 3/3 with **0 steps** of their own. The `qwen` 14711 run also shows the opposite problem: a mid-trajectory switch to a model with different habits (Nemotron-Ultra over-verifying) can lose a fix that is already done.
* **Fallback also rescued runs.** Without it, the Gemma and Super-VL runs, and half of the `qwen` 14711 steps, would have failed hard. For an exam-style "get it resolved" goal, cross-provider fallback is a net positive, as long as reports attribute steps correctly.

### 5.4 Limitations observed in each free tier

| Provider | Limits hit | Practical impact on this agent |
| :--- | :--- | :--- |
| **OpenRouter `:free`** | `free-models-per-day` (account-wide daily request cap; the error suggests buying 10 credits to unlock 1,000/day). Upstream per-model throttling (`gemma-4-31b-it:free` "temporarily rate-limited upstream"). | The cap was reached after only **97 successful agent requests** (plus 3 smoke-test calls) across both keys, about 8 minutes into the benchmark. That is consistent with a small fixed daily allowance per key. After that, every `:free` model on the account was unusable for the rest of the day. One SWE-bench run costs 20–30 requests, so the free tier covers only a handful of runs per day. |
| **Groq free tier** | Per-minute token limit (TPM) that also caps the *size of a single request*: `Limit 7000` for `qwen3.8-27b` and `Limit 8000` for `gpt-oss-120b`. | The agent re-sends the full history every step, so prompts outgrow 7k tokens after about 10–12 steps on file-heavy tasks (14711). From then on Qwen cannot be called at all. This explains Qwen's 58 % own-step share and its failure on 14711 as primary. |
| **Google Gemini (AI Studio)** | Occasional 429s (one observed). No daily cap was reached in 204 successful agent requests plus the probes. | The most generous tier. The limits here are *model behaviour on the OpenAI-compatible endpoint*: hidden-reasoning token burn (`3.5-flash`), native function-call filtering (`3.1-flash-lite`), and very large per-step latency variance (up to 189 s). |

### 5.5 Token-budget dynamics

Input tokens grow quadratically with the number of steps, because the whole conversation is re-sent each step. `gemini-3.5-flash-lite` reached 313k cumulative input tokens in 29 steps on 14711, and `nemotron-3-ultra` reached 301k in 21 steps after reading `vector.py` in 100-line chunks. Both runs ended on `TokenBudgetExceeded`, and **both overshot the 300k limit**, because the check happens *before* the call but counts only the tokens already spent ([F3](#f3)). The output budget is enforced only after the response arrives and no `max_tokens` is sent, so `gemini-3.5-flash` reached 52,869 output tokens on a 10,000 budget in a single call.

### 5.6 Container lifecycle (`docker ps -a` checks)

* `docker ps -a` was captured after every run ([`results/logs/_docker_ps.log`](results/logs/_docker_ps.log)). Every agent stdout log contains `Container … successfully deleted` (24/24 scored runs). After all streams and validations finished, `docker ps -a` was **empty**.
* The SIGTERM path also worked. The three processes we stopped during the discarded first launch, and the 1000 s timeout of Super-VL attempt 1, all removed their containers.
* Each removal takes about 10 s. The container's PID 1 is `sleep infinity`, which ignores SIGTERM, so Podman waits for its stop timeout and then sends SIGKILL (`StopSignal SIGTERM failed to stop container … resorting to SIGKILL`).

---

## 6. Intermediary Metrics

*First touch* is the first step whose code references the file changed by the gold patch. *First edit* is the first successful `edit_file` on that file. *Edit → `final_answer` gap* counts iterations from that edit to submission; it is a proxy for the template's "tests first pass → final_answer", and 0–4 is good.

| Model (step-dominant) | Task | First touch of patched file | First successful edit | Edit → `final_answer` gap | Observation |
| :--- | :--- | :-: | :-: | :-: | :--- |
| qwen3.8-27b | 13480 | 1 | 2 | 4 | Reads the traceback line, fixes it, reproduces it, submits. Ideal. |
| qwen3.8-27b | xarray-4629 | 1 | 2 | 5 | Same pattern. |
| qwen3.8-27b → nemotron-ultra | 14711 | 1 | 11 | — (never) | Correct fix at step 11. After fallback, Nemotron re-verified for 17 steps and the iteration limit was reached. |
| qwen → gemini-3.5-flash-lite (Gemma row) | 14711 | 1 | 17 (Qwen) | 6 | Qwen made the fix. Gemini Flash-Lite took over at step 20 and submitted at step 23. Solved despite 54 retries. |
| qwen → gemini-3.5-flash-lite (Super-VL row) | 14711 | 1 | 14 (Qwen) | 12 | Qwen made the fix. Gemini Flash-Lite added a regression test (step 23) and submitted (step 26). |
| nemotron-3-ultra | 13480 | 1 | 2 | **27** | Fixed at step 2, then spent 27 iterations exploring before submitting. Poor submission discipline. |
| nemotron-3-ultra | xarray-4629 | 1 | 21 | — (never) | Steps 3–19 lost to heredoc/quoting `SyntaxError`s (7) and attempts to create a reproducer file. Never submitted. |
| nemotron-3-ultra | 14711 | 1 | — | — | Read `vector.py` in 100-line chunks and ran out of input budget (301k). |
| gemini-3.5-flash-lite | 13480 | 1 | 2 | 14 | Fixed early, then wrote and ran a regression test. |
| gemini-3.5-flash-lite | xarray-4629 | 2 | 5 | 14 | Same. Thorough, but token-hungry. |
| gemini-3.5-flash-lite | 14711 | 1 | — | — | Located `__add__` / `_check_vector` but never edited; ran out of input budget. |
| gpt-oss-120b | 13480 | 1 | 9 | 16 | Edits interleaved with prose diffs and 400 errors. |
| gpt-oss-120b | 14711 / xarray | 2 / 6 | — | — | Never used `edit_file`; diffs written as prose. |
| gemini-3.5-flash / 3.1-flash-lite | all | — | — | — | No usable content returned. |

---

## 7. Ablation study

### 7.1 Agent change: budget, termination and retry fixes (v0 → v4)

This is a real before/after on the agent code, as the subject requires: **same model, same tasks, same provider, same day**, run through the moulinette's own `quickstart.sh` (dump → `run-agent` with the 900 s / 120 s hard kill → `validate`).

* **Model:** `gemini-3.5-flash-lite` on Google Gemini only. The OpenRouter and Groq key variables were exported empty, so no fallback could change the model under test.
* **Tasks:** the same 3 SWE-bench instances as above, **2 runs each**, plus **5 MBPP tasks** (`--seed 1..5`).
* **v0:** `main` at `9c98fd4`, unmodified (worktree `../agent_smith_base`).
* **v4:** the same commit plus the changes below (developed in a separate worktree, now merged into `main`). Full diff: [`results/v4_ablation/v4_changes.diff`](results/v4_ablation/v4_changes.diff). It adds 7 unit tests in `tests/test_orchestrator_limits.py`; the suite is at 165 passed, with flake8 and mypy clean.

| # | Change in v4 | Finding it targets | Where |
| :- | :--- | :--- | :--- |
| 1 | Before each call, estimate the next prompt (last prompt size + new messages at 3 chars/token) and **stop before** the input budget would be exceeded | [F3](#f3) | `base_orchestrator.py` |
| 2 | Send `max_tokens = min(remaining output budget, 2048)` on every call | [F3](#f3) | `base_orchestrator.py`, `llm_manager.py` |
| 3 | SIGTERM/SIGINT raise `AgentTerminated` instead of `os._exit()`: the loop returns the steps done so far, the CLI writes `solution.json`, and the container is still removed. Repeated signals are ignored | [F5](#f5) | `swebench.py`, `base_orchestrator.py` |
| 4 | If the run ends without a submitted diff (budget, time, signal), use the `git diff` left in the container | [F2](#f2), [F5](#f5) | `swebench.py` |
| 5 | Daily-quota and request-too-large errors **disable the provider for the rest of the run**, and the per-step restore skips it | [F6](#f6) | `llm_manager.py` |
| 6 | 90 s request timeout, SDK hidden retries off (`max_retries=0`), back-off of 2/4/8/16 s | [F5](#f5), [F6](#f6) | `llm_manager.py` |
| 7 | When the code prints nothing, the observation says so and suggests `print()` or `final_answer(...)` | MBPP loop seen in v0 seed 3 | `base_orchestrator.py` |
| 8 | Stop starting new steps at 840 s instead of 900 s | [F5](#f5) | `swebench.py` |

**Per-run results**

| Version | Task | Pass (moulinette) | Iter. | In tok | Out tok | Agent time (s) | Retries | Diff submitted | Stop reason | Evidence |
| :--- | :--- | :-: | :-: | --: | --: | --: | :-: | :-: | :--- | :--- |
| v0 (main) | before | ✅ | 5 | 5,353 | 939 | 21 | 0 | no | — | [json](results/v4_ablation/before/mbpp_seed1/mbpp_solution.json) |
| v0 (main) | before | ✅ | 4 | 3,092 | 207 | 20 | 0 | no | — | [json](results/v4_ablation/before/mbpp_seed2/mbpp_solution.json) |
| v0 (main) | before | ❌ | 8 | 6,072 | 173 | 11 | 0 | no | Input budget exceeded (after the fact) | [json](results/v4_ablation/before/mbpp_seed3/mbpp_solution.json) |
| v0 (main) | before | ✅ | 5 | 3,795 | 273 | 7 | 0 | no | — | [json](results/v4_ablation/before/mbpp_seed4/mbpp_solution.json) |
| v0 (main) | before | ✅ | 5 | 4,871 | 445 | 10 | 0 | no | — | [json](results/v4_ablation/before/mbpp_seed5/mbpp_solution.json) |
| v0 (main) | before | ✅ | 22 | 224,617 | 1,684 | 59 | 1 | yes | — | [json](results/v4_ablation/before/swebench_pydata__xarray-4629_run1/swebench_solution.json) |
| v0 (main) | before | ✅ | 25 | 208,906 | 1,477 | 77 | 0 | yes | — | [json](results/v4_ablation/before/swebench_pydata__xarray-4629_run2/swebench_solution.json) |
| v0 (main) | before | ✅ | 6 | 43,549 | 161 | 20 | 0 | yes | — | [json](results/v4_ablation/before/swebench_sympy__sympy-13480_run1/swebench_solution.json) |
| v0 (main) | before | ✅ | 20 | 236,738 | 1,565 | 83 | 1 | yes | — | [json](results/v4_ablation/before/swebench_sympy__sympy-13480_run2/swebench_solution.json) |
| v0 (main) | before | ❌ | 28 | 305,894 | 3,695 | 75 | 1 | no | Input budget exceeded (after the fact) | [json](results/v4_ablation/before/swebench_sympy__sympy-14711_run1/swebench_solution.json) |
| v0 (main) | before | ❌ | 22 | 325,373 | 4,829 | 62 | 1 | no | Input budget exceeded (after the fact) | [json](results/v4_ablation/before/swebench_sympy__sympy-14711_run2/swebench_solution.json) |
| v4 | after | ✅ | 2 | 1,315 | 132 | 4 | 0 | no | — | [json](results/v4_ablation/after/mbpp_seed1/mbpp_solution.json) |
| v4 | after | ✅ | 2 | 1,298 | 169 | 5 | 0 | no | — | [json](results/v4_ablation/after/mbpp_seed2/mbpp_solution.json) |
| v4 | after | ✅ | 6 | 5,267 | 246 | 14 | 2 | no | — | [json](results/v4_ablation/after/mbpp_seed3/mbpp_solution.json) |
| v4 | after | ✅ | 4 | 2,995 | 191 | 4 | 0 | no | — | [json](results/v4_ablation/after/mbpp_seed4/mbpp_solution.json) |
| v4 | after | ❌ | 0 | 0 | 0 | 13 | 0 | no | Gemini 503 on all 4 attempts | [json](results/v4_ablation/after/mbpp_seed5/mbpp_solution.json) |
| v4 | after | ✅ | 9 | 33,052 | 199 | 215 | 4 | yes | — | [json](results/v4_ablation/after/swebench_pydata__xarray-4629_run1/swebench_solution.json) |
| v4 | after | ✅ | 22 | 183,206 | 988 | 49 | 2 | yes | — | [json](results/v4_ablation/after/swebench_pydata__xarray-4629_run2/swebench_solution.json) |
| v4 | after | ✅ | 6 | 15,621 | 450 | 24 | 3 | yes | — | [json](results/v4_ablation/after/swebench_sympy__sympy-13480_run1/swebench_solution.json) |
| v4 | after | ✅ | 7 | 17,136 | 273 | 12 | 0 | yes | — | [json](results/v4_ablation/after/swebench_sympy__sympy-13480_run2/swebench_solution.json) |
| v4 | after | ❌ | 30 | 262,997 | 2,592 | 108 | 2 | no | Iteration limit | [json](results/v4_ablation/after/swebench_sympy__sympy-14711_run1/swebench_solution.json) |
| v4 | after | ❌ | 26 | 279,672 | 3,174 | 57 | 1 | no | Stopped before exceeding input budget | [json](results/v4_ablation/after/swebench_sympy__sympy-14711_run2/swebench_solution.json) |
| v4 + backoff | after_backoff | ✅ | 5 | 4,268 | 674 | 6 | 0 | no | — | [json](results/v4_ablation/after_backoff/mbpp_seed1/mbpp_solution.json) |
| v4 + backoff | after_backoff | ✅ | 4 | 3,237 | 226 | 9 | 0 | no | — | [json](results/v4_ablation/after_backoff/mbpp_seed2/mbpp_solution.json) |
| v4 + backoff | after_backoff | ✅ | 5 | 4,105 | 207 | 19 | 1 | no | — | [json](results/v4_ablation/after_backoff/mbpp_seed3/mbpp_solution.json) |
| v4 + backoff | after_backoff | ✅ | 4 | 2,907 | 213 | 5 | 0 | no | — | [json](results/v4_ablation/after_backoff/mbpp_seed4/mbpp_solution.json) |
| v4 + backoff | after_backoff | ✅ | 5 | 4,240 | 302 | 7 | 0 | no | — | [json](results/v4_ablation/after_backoff/mbpp_seed5/mbpp_solution.json) |

**Summary**

| Metric | v0 (`main`) | v4 |
| :--- | :-: | :-: |
| MBPP pass | 4/5 | 4/5 first run (one Gemini 503 outage), **5/5** with the longer back-off |
| SWE-bench pass | 4/6 | 4/6 |
| Runs that broke a hard limit | **3** (MBPP seed 3: 6,072 / 6,000; 14711: 305,894 and 325,373 / 300,000) | **0** |
| Avg iterations, solved SWE runs | 18.3 | 11.0 |
| Avg input tokens, solved SWE runs | 178,453 | 62,254 |
| `solution.json` written when killed by the moulinette | No (`os._exit()`) | Yes |

**Forced-kill test.** We ran the v4 agent on `sympy__sympy-14711` with `moulinette_eval run-agent 20 …`, so the moulinette sent SIGTERM at 20 s ([log](results/v4_ablation/sigterm_test/run_killed.log)). The agent received **two** SIGTERMs: one from the process-group kill and one forwarded by `uv run`. It still wrote [`solution.json`](results/v4_ablation/sigterm_test/solution.json) (12 iterations, `error: "Terminated: signal 15"`) and removed its container, within about 3 s. That is well inside the 10 s the moulinette allows before SIGKILL. A first v4 draft that called `os._exit()` on the second signal lost the JSON; this is why repeated signals are now ignored.

**Reading the results**

* **v4 removes every limit violation.** In v0, all 3 failures came from the input budget being checked after the fact. In v4 the agent stops before crossing it, so a run is either solved or fails on the task, never on the metrics.
* **14711 is a model limitation, not an agent one.** In all 4 runs, v0 and v4, `gemini-3.5-flash-lite` explored `vector.py` but never edited a file, so there was no diff to collect. In §3 the only solves of 14711 came from trajectories dominated by `qwen/qwen3.8-27b`.
* **The token drop on solved tasks fits changes 1, 2 and 7, but the sample is small.** With 2 runs per task, `flash-lite` varies a lot between runs: v0 13480 took 6 iterations in one run and 20 in the other. Treat the averages as indicative.
* **Change 6 caused a regression, and the follow-up fixed it.** Turning off the SDK's hidden retries left only 4 short-spaced attempts. In the first v4 MBPP batch, a Gemini 503 outage used them all up in 13 s (seed 5). With the 2/4/8/16 s back-off the rerun passed 5/5, but the 503 did not recur, so the rerun shows no regression rather than proving the back-off survives an outage.
* **New observation:** `gemini-3.5-flash-lite` also returns empty content with `finish_reason: function_call_filter: MALFORMED_FUNCTION_CALL` from time to time, the same failure as [F7](#f7) for `gemini-3.1-flash-lite`. It caused the two empty replies at the start of v0 MBPP seed 3.

### 7.2 Natural experiment: fallback order (no code change)

The run did produce a **natural before/after on the resilience configuration**, with the model and tasks held constant: `qwen/qwen3.8-27b` on the same 3 tasks.

| Configuration | 13480 | xarray-4629 | 14711 | Avg retries / run | Avg agent time (s) |
| :--- | :-: | :-: | :-: | :-: | :-: |
| Qwen as **primary** (Groq first, fallback → OpenRouter Nemotron-Ultra → Gemini) | ✅ 6 it | ✅ 7 it | ❌ (fallback to Nemotron lost the fix) | 18.3 | 261 |
| Qwen as **fallback** behind an exhausted OpenRouter (Groq second, Gemini third), Gemma row | ✅ 6 it | ✅ 7 it | ✅ 23 it | 26.7 | 195 |

On the easy tasks the trajectories are practically identical: the same edits, the same number of iterations, and input tokens within 1 %. Only latency differs, because of the retry overhead. On 14711 the outcome depended on **which model received the overflow** when Groq's TPM cap was hit. Gemini Flash-Lite as the next hop submitted promptly. Nemotron-Ultra as the next hop over-verified until the iteration limit. **Fallback order matters as much as model choice.**

---

## 8. Findings (defects observed in the benchmark code)

These findings describe the code as it was during the benchmark (`9c98fd4`). The line numbers refer to that commit. Their status in the final code:

| Finding | Status in the final code |
| :--- | :--- |
| [F1](#f1) MCP server does not inherit `DOCKER_HOST` | **Fixed.** `mcp_client.server_environment()` forwards `TESTBED_PATH`, `SWE_CONTAINER`, `SWE_BENCH_TEST_CMD`, `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_CONFIG` and `CONTAINER_HOST` (never API keys). |
| [F2](#f2) `success` is not "resolved" | **Partly.** A killed or exhausted run now keeps the `git diff` left in the container. `success` still means "`final_answer` was called"; correctness is decided by the moulinette. |
| [F3](#f3) Token budgets checked after the fact | **Fixed** (§7.1, changes 1–2). |
| [F4](#f4) Silent model change on fallback | **Partly.** Each step logs the model that answered (`StepMetrics.model_name`); there is no run-level summary. |
| [F5](#f5) A killed run loses its trace | **Fixed** (§7.1, changes 3, 4, 6 and 8). A `kill -9` also no longer leaves a container: a watchdog process removes it. |
| [F6](#f6) Retrying errors that cannot succeed | **Fixed** (§7.1, change 5). |
| [F7](#f7) Empty or filtered completions | **Open.** Mitigated by the provider order chosen in §9. |
| F8 Slow cleanup | **Partly.** The watchdog uses `docker kill` before `docker rm -f`; the normal path still uses `docker rm -f`. |

<a id="f1"></a>**F1. MCP tool server does not inherit `DOCKER_HOST`.** `SandboxRunner` passes `mcp_env={SWE_CONTAINER, SWE_BENCH_TEST_CMD}` to `MCPClient.from_stdio` (`agent_smith/sandbox/mcp_client.py:97`). The MCP SDK merges this with only its whitelisted default environment. On hosts that reach Docker or Podman through `DOCKER_HOST` or a context, the orchestrator can start containers but every tool call fails. *Suggested fix:* forward `DOCKER_HOST`, `DOCKER_CONTEXT` and `CONTAINER_HOST` in `mcp_env`.

<a id="f2"></a>**F2. `success` means "called `final_answer`", not "resolved".** In the discarded launch, `gemini-3.5-flash-lite` called `final_answer` with a diff written from memory after every tool had failed, and got `success: true`. `gpt-oss-120b` on 14711 got `success: true` with `RESOLVED_NO`. *Suggested fix:* run `/eval.sh` (already installed in the container) before accepting `final_answer`, or validate that the patch applies.

<a id="f3"></a>**F3. Token budgets are checked after the fact.** The input check (`base_orchestrator.py:77`) runs before the call but ignores the size of the next prompt, which caused overshoots to 313k and 301k on a 300k budget. The output check (`base_orchestrator.py:92`) runs after the call, and `chat.completions.create` (`llm_manager.py:122`) sends no `max_tokens`, so one Gemini Flash call used 52,869 of a 10,000-token budget. In both cases the moulinette metric validation fails. *Suggested fix:* send `max_tokens = remaining_output_budget`, and estimate the next prompt size before calling.

<a id="f4"></a>**F4. Fallback changes the model silently, and the run-level output does not report it.** `_model_for_provider` (`llm_manager.py:64`) switches to the fallback provider's default model. `SolutionOutput` has no field for "models used", so a run labelled `gemma-4-31b-it:free` can be 100 % Qwen. *Suggested fix:* add per-model step counts to `SolutionOutput`, and/or an option to disallow cross-model fallback in benchmark mode.

<a id="f5"></a>**F5. A killed run loses its whole trace.** `agent_swebench.py:53-56` buffers stdout and stderr in `StringIO`. The SIGTERM handler (`swebench.py:186`) calls `os._exit()`, so on an external timeout nothing is printed or written: no `results/*.json`, no `evaluations/` entry, and an empty log (Super-VL 14711 attempt 1, 1010 s). The 900 s internal limit is checked only between iterations (`base_orchestrator.py:70`), and the OpenAI client is created without a request `timeout`, so a single stalled call can exceed the external limit. *Suggested fix:* set `timeout=` on the client, write the `SolutionOutput` on SIGTERM, and stream logs instead of buffering them.

<a id="f6"></a>**F6. Retrying errors that cannot succeed.** `call_llm` retries every exception the same way. A daily-quota 429 (`free-models-per-day`) or a request larger than the TPM limit will never succeed on retry, but because the primary is restored every step (`llm_manager.py:108`), the agent pays 2+ doomed calls and back-off sleeps on every step. *Suggested fix:* classify errors, and put a provider on cooldown or mark it dead after non-retryable errors.

<a id="f7"></a>**F7. Empty or filtered completions are not detected.** `finish_reason` is ignored. `MALFORMED_FUNCTION_CALL` (Gemini 3.1 Flash-Lite), reasoning-only replies (Gemini 3.5 Flash) and Groq's `tool_choice` 400s (gpt-oss) all surface as either an empty observation with a generic "no code block" warning, or as a rotation or fallback. The agent then loops 30 times. *Suggested fix:* detect `finish_reason` and empty content, re-prompt with an explicit "answer in a ```python block``` only" message, and/or send `tool_choice="none"` and `reasoning_effort="low"` for models that support them.

**F8. Cleanup is correct but slow.** Each `docker rm -f` takes about 10 s because `sleep infinity` ignores SIGTERM (`swebench.py:111`). *Suggested fix:* `docker run --init …`, or `docker rm -f -t 0`.

---

## 9. Conclusions & Recommendations

**Best overall balance for this agent on free tiers: `qwen/qwen3.8-27b` on Groq, with `gemini-3.5-flash-lite` as the next hop in the fallback chain.**

* **Precision:** Qwen was 8/8 verified-resolved on the trajectories it dominated, including the hardest task twice. It produces minimal, canonical patches and follows the tool format perfectly.
* **Efficiency:** It uses about 10–20k input tokens and under 1k output tokens per solved task, roughly 10× less input than Gemini Flash-Lite or Nemotron-Ultra on the same tasks.
* **Stability:** Groq answered every request that fit under the per-request TPM limit. The one weakness is that limit (about 7k tokens), which long trajectories eventually exceed. Gemini 3.5 Flash-Lite is the ideal overflow target: about 1.2 s per call, the most generous free quota, and good format adherence. It is also the best choice when wall-clock time matters most (22–37 s per solved task).

**Final pipeline (what `config_api.py` ships): Gemini `gemini-3.5-flash-lite` → Groq `qwen/qwen3.8-27b` → OpenRouter `nemotron-3-ultra-550b-a55b:free`.**

On SWE-bench alone, the data above favours Qwen as primary. We still put Gemini Flash-Lite first, for two reasons:

1. **The evaluation scripts pass no `--model-name`,** so the first configured provider serves both benchmarks, and MBPP's budget is tiny (1,500 output tokens, 6,000 input tokens). With Qwen first, Qwen's reasoning used up that budget: in a run of the exam's MBPP setup, 4 of 5 tasks failed on `TokenBudgetExceeded`, three of them in one or two calls ([evidence](results/v4_ablation/exam_default/progress.tsv), for example [seed 9](results/v4_ablation/exam_default/mbpp_seed9/mbpp_solution.json): 1 iteration, 1,500 output tokens). With Gemini Flash-Lite first, the final code passed the exam scripts with **MBPP 5/5 and SWE-bench 3/3** ([MBPP log](results/v4_ablation/exam_final_524582d/mbpp.log), [SWE-bench log](results/v4_ablation/exam_final_524582d/swe.log)).
2. **Flash-Lite is the fastest model** (about 1.2 s per call) and has the most generous free quota. Its weakness, high input-token use, matters much less with the budget checks of §7.1.

Qwen stays second, so it serves when Gemini is unavailable. For SWE-bench-only runs, `--model-name qwen/qwen3.8-27b --provider-url https://api.groq.com/openai/v1` makes it primary. OpenRouter stays last, because of its daily cap and Nemotron's over-verification habit. Add more keys from *separate accounts* for OpenRouter: rotation within one account does not help against `free-models-per-day`.

**Discarded for this agent (as integrated today):**

* `gemini-3.5-flash`: hidden reasoning tokens blow through the 10k output budget in one call ([F3](#f3)).
* `gemini-3.1-flash-lite`: native function-call attempts are filtered (`MALFORMED_FUNCTION_CALL`, [F7](#f7)).
* `openai/gpt-oss-120b` (Groq): native tool-call format clashes with the plain-text ReAct loop, and it produces hallucinated prose diffs.
* `gemma-4-31b-it:free` and `nemotron-3.5-super-vl:free` (OpenRouter): **not assessable**, because they never served a step. Re-test them on a day with fresh OpenRouter quota, as the first runs of the day.
* `nemotron-3-ultra-550b-a55b:free`: capable at localisation, but costly (219k input tokens on average) and weak at submission discipline (gaps of 27 iterations, or no submission at all). Keep it only as a last-resort fallback.

**Highest-value agent fixes**, ordered by expected impact on pass rate:

1. Validate before accepting `final_answer` ([F2](#f2)).
2. Send `max_tokens` and handle `finish_reason` and empty content ([F3](#f3), [F7](#f7)).
3. Treat daily-quota and oversize-request errors as non-retryable ([F6](#f6)).
4. Record which models were used in `SolutionOutput` ([F4](#f4)).
5. Trim or summarise old observations so Groq's TPM limit and the 300k input budget are reached later ([§5.5](#55-token-budget-dynamics)).
