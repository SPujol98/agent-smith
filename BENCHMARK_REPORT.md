# Agent Smith — SWE-bench Model Benchmark Report

> **Dates:** 2026-12-12 13:56–14:12 CET and 2026-12-13 09:43–09:56 CET (benchmark), 2026-12-13 10:32–10:35 CET (ablation). Scheduled around the free tiers' daily quota windows.
> **Host:** Fedora Linux 45 (kernel 7.3.8), 20 vCPU, 31 GiB RAM · **Container engine:** Docker-compatible engine, driven through the `docker` CLI and the Docker Engine API (details in Appendix C) · **Python:** 3.10.22 via `uv`
>
> All raw evidence is in [`results/`](results/) (one `solution.json` per model × task, agent stdout logs, moulinette grading logs, container-cleanup checks) and in [`results/evaluations/swebench/`](results/evaluations/swebench/) (the agent's own audit logs).

---

## 0. Executive Summary

* **Scope:** **6 free models from 3 free-tier providers** (Google Gemini, Groq, OpenRouter), each evaluated on **3 SWE-bench Verified tasks**: **18 graded runs**, plus a 3-run ablation.
* **Grading:** every patch was graded with the official moulinette (`moulinette_eval validate swebench`). It applies the patch to a fresh container and runs the SWE-bench `FAIL_TO_PASS`/`PASS_TO_PASS` tests. **9 of the 18 runs resolved their task (50 %).** The agent's own `success` flag agreed with the moulinette in all 18 cases.
* **Best model:** `qwen/qwen3.8-27b` (Groq) was the only model to resolve **3/3**. It was also the most token-efficient (29.8 k input tokens per task on average) and the fastest (164 s wall-clock for all three tasks). Groq's free tier caps input at 7 000 tokens per minute, so 12 of its 30 steps were served by the cross-provider fallback (`gemini-3.5-flash-lite`). Without fallback, Qwen resolves **2/3** (§5).
* **Runners-up:** `gemini-3.5-flash-lite` (Gemini) resolved 2/3, with 57 of its 58 steps served by its own model. `nemotron-3.5-lightning` also scored 2/3, but OpenRouter's free daily quota limited it to 16 of 50 steps on its own model, so its score mostly reflects the fallback.
* **Weakest models:**
  * `nemotron-3-ultra` resolved **0/3** while serving 100 % of its own steps. It reached the 30-iteration limit in all three tasks without submitting, even though in `sympy-13480` the correct fix was in place from step 2.
  * `gemini-3.5-flash` and `muse-ember` resolved 1/3, mostly ending on the input- or output-token limits because of very long replies.
* **Task difficulty:** `sympy__sympy-14711` was the discriminating task. Only Qwen solved it.
* **Robustness:** all 18 runs terminated cleanly (exit code 0, no external timeouts) and **no SWE-bench container was left behind**. Across the benchmark the provider manager absorbed **70 LLM errors** (66 × HTTP 429, 4 × HTTP 413) through **41 key rotations** and **29 provider fallbacks**. No run failed because of a provider error.

**Recommendation:** for SWE-bench, use `qwen/qwen3.8-27b` (Groq) as the primary model with `gemini-3.5-flash-lite` (Gemini) as the first fallback, and keep the OpenRouter `:free` models as a last resort (§7).

**Final pipeline:** the shipped default order is Gemini Flash-Lite first and Qwen second. The evaluation scripts pass no model name, so the first provider also serves MBPP, and Qwen's reasoning used up MBPP's 1,500-token output budget (§7.1).

---

## 1. Setup & Methodology

### 1.1 Environment and pre-flight checks

| Check | Result |
| :--- | :--- |
| Container engine | ✅ Docker-compatible engine (rootless) answering the `docker` CLI and the Docker Engine API. No leftover containers before the benchmark (`docker ps -a`). |
| Local SWE-bench images | ✅ `sympy_1776_sympy-13480` (2.8 GB), `sympy_1776_sympy-14711` (2.8 GB), `pydata_1776_xarray-4629` (5.26 GB), already pulled. |
| Task files in the project | ❌ None (`data/` doesn't exist and no task JSON at the root). Generated with the moulinette from the locally cached SWE-bench Verified dataset (offline): `uv run moulinette_eval dump swebench --task-id <id> --output ../results/tasks/<id>.json`. |
| `agent_swebench.py` CLI | `--task-file <path> --output <path> [--model-name <id>] [--provider-url <url>]` (Python Fire). It also writes audit logs to `evaluations/swebench/<timestamp>/<task_id>/`. |

**Container engine.** The orchestrator (`agent_smith/orchestrator/swebench.py`), the watchdog and `mcp_tools_swebench.py` drive containers through the `docker` CLI (`run`, `exec`, `kill`, `rm -f`). The moulinette grader uses the official Docker SDK for Python. Both ran unchanged against a Docker-compatible engine, using the **official, unmodified SWE-bench images** from Docker Hub (`swebench/sweb.eval.x86_64.*`). Grading uses the same `FAIL_TO_PASS`/`PASS_TO_PASS` tests as any SWE-bench evaluation, so results don't depend on the engine. The exact engine configuration is in Appendix C.

### 1.2 Providers and API keys (free tiers only)

API keys are read by `agent_smith/orchestrator/config_api.py` from `.env` (comma-separated plural variables, nothing hard-coded). **Two keys per provider** were configured, enabling in-provider key rotation:

| Provider | Base URL | Env var | Keys | Default model used for *fallback* steps |
| :--- | :--- | :--- | :---: | :--- |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` | `GOOGLE_GEMINI_KEYS` | 2 | `gemini-3.5-flash-lite` |
| Groq | `https://api.groq.com/openai/v1` | `GROQ_API_KEYS` | 2 | `qwen/qwen3.8-27b` |
| OpenRouter | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEYS` | 2 | `nvidia/nemotron-3-ultra-550b-a55b:free` |

`LLMProviderManager` puts the provider matching `--provider-url` first and keeps the others as **fallback providers**. Each fallback provider is called with **its own default model**, so a fallback step switches the *model* as well as the provider. Every step records which model served it (`steps[].model_name` / `steps[].api_url`), and the tables below report this.

### 1.3 Models evaluated (≥ 5) and selection

Available models were listed via each provider's `/models` endpoint, and every candidate was smoke-tested with a one-line prompt on both keys before the benchmark:

1. `qwen/qwen3.8-27b` (Groq)
2. `gemini-3.5-flash-lite` (Google Gemini)
3. `gemini-3.5-flash` (Google Gemini)
4. `meta/muse-ember-1.1:free` (OpenRouter)
5. `nvidia/nemotron-3-ultra-550b-a55b:free` (OpenRouter)
6. `nvidia/nemotron-3.5-lightning:free` (OpenRouter)

Candidates discarded during the smoke test:

* `google/gemma-4-31b-it:free` (OpenRouter): HTTP 429 from the upstream provider on both keys.
* `gemma-4-31b-it` (Gemini): 60 s timeout on one key, 35 s on the other.
* `openai/gpt-oss-120b` / `gpt-oss-20b` (Groq): free and working, but **excluded to honour the "no OpenAI models" rule**. As a result, Groq contributes a single model: its only other chat LLM, `allam-2-7b`, has a context window too small for SWE-bench prompts.

### 1.4 SWE-bench tasks (≥ 3)

| `instance_id` | Repository | Bug type | Why selected |
| :--- | :--- | :--- | :--- |
| `sympy__sympy-13480` | sympy/sympy | `NameError` typo (`cotm` vs `cothm`) in `coth.eval` | Easy, one-line fix with a clear traceback. Checks basic localisation and submission. |
| `sympy__sympy-14711` | sympy/sympy | `Vector.__add__` must accept `0` so that `sum([...])` works | Medium: needs reasoning about Python's `__radd__`/`sum()` protocol and API semantics, not just a traceback. |
| `pydata__xarray-4629` | pydata/xarray | `merge(combine_attrs="override")` returns the first object's `attrs` by reference instead of copying | Different repository and a much larger image (5.3 GB) and codebase. Checks navigation in an unfamiliar project and aliasing semantics. |

All three come from the moulinette's seed/exam pool (verified solvable by reference models), cover two repositories and three bug categories, and were already available locally as images.

### 1.5 Limits and execution protocol

* **Agent limits** (set in `SWEBenchOrchestrator`): max **30 iterations**, **300 000 input tokens**, **10 000 output tokens**, internal deadline **840 s** (−10 s margin), ≤ 2 048 output tokens per call, temperature 0.2. These match or are stricter than the moulinette's SWE-bench limits (30 / 300 000 / 10 000 / 900 s).
* **External timeout:** every run was wrapped in `timeout -s TERM -k 30 900`. It never fired.
* **Command** (one per model × task, explicit provider and model):
  ```bash
  uv run python agent_swebench.py --task-file results/tasks/<task>.json \
      --output results/<provider>_<model>_<task>.json \
      --model-name <model> --provider-url <provider_url>
  ```
  Model ids were slugified for file names (`/` and `:` → `-`).
* **Parallelism:** one lane per provider, so that providers never shared a quota. Within a lane, runs were sequential.
* **Quota scheduling:** the OpenRouter-hosted Nemotron models and `gemini-3.5-flash` were benchmarked right after their daily free quotas reset (00:00 UTC and midnight Pacific respectively). Before starting, OpenRouter's `/key` endpoint reported 50 free requests/day per key, 0 used.
* **Container hygiene:** after every run, `docker ps -a --filter name=agent_smith` was appended to [`results/logs/container_checks.log`](results/logs/container_checks.log), followed by a final unfiltered listing after grading. Every listing taken after a run finished showed its container gone, and the final listing was empty.
* **Grading:** `moulinette_eval validate swebench results/tasks/<task>.json <solution>.json`, with output in `validation/` next to the solutions. "Resolved" in this report always means the moulinette verdict `RESOLVED_FULL`.

---

## 2. Global Comparison Table

One row per model, aggregated over its 3 tasks. Tokens are as reported by the provider (`usage`). Models are ordered by resolved tasks, then by efficiency.

| Provider | Model | Tasks | Resolved (moulinette) | Avg. iterations | Input tokens total / avg | Output tokens total / avg | Avg. latency per step (ms) | Agent time total (s) | Wall-clock total (s) | Retries | LLM errors (429 / 413) | Key rotations | Provider fallbacks | Steps served by the named model |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Groq | `qwen/qwen3.8-27b` | 3 | **3/3** | 10.0 | 89,402 / 29,800 | 1,593 / 531 | 3,836 | 130.9 | 164 | 29 | 29 (28 / 1) | 15 | 14 | 18/30 |
| Google Gemini | `gemini-3.5-flash-lite` | 3 | **2/3** | 19.3 | 374,479 / 124,826 | 2,194 / 731 | 2,638 | 185.2 | 219 | 20 | 20 (19 / 1) | 13 | 7 | 57/58 |
| Google Gemini | `gemini-3.5-flash` | 3 | **1/3** | 14.0 | 400,781 / 133,593 | 18,999 / 6,333 | 6,035 | 277.8 | 312 | 10 | 10 (9 / 1) | 6 | 4 | 39/42 |
| OpenRouter | `meta/muse-ember-1.1:free` | 3 | **1/3** | 11.7 | 403,766 / 134,588 | 22,103 / 7,367 | 3,175 | 131.8 | 165 | 0 | 0 (0 / 0) | 0 | 0 | 35/35 |
| OpenRouter | `nvidia/nemotron-3-ultra-550b-a55b:free` | 3 | **0/3** | 30.0 | 593,729 / 197,909 | 14,332 / 4,777 | 4,370 | 422.0 | 456 | 2 | 2 (2 / 0) | 2 | 0 | 90/90 |
| OpenRouter | `nvidia/nemotron-3.5-lightning:free` | 3 | **2/3** | 16.7 | 456,870 / 152,290 | 10,203 / 3,401 | 2,202 | 133.9 | 168 | 9 | 9 (8 / 1) | 5 | 4 | 16/50 |

**How to read the table.**

* *Avg. latency per step* is `request_time_ms`, measured from the first attempt of an LLM call until a successful answer. It therefore **includes retries, back-off sleeps and fallback hops**: it measures latency as the agent experiences it, not raw model speed.
* *Agent time* is `total_time_seconds` (the LLM loop only). *Wall-clock* additionally includes container start/stop and MCP server start-up, about 11 s per run.
* *LLM errors*, *key rotations* and *provider fallbacks* are counted from the `[Warning] LLM error`, `[Token Rotation]` and `[Provider Fallback]` lines of each run's stdout. 429s include errors raised by fallback providers during a hop (for example OpenRouter's daily quota).
* *Steps served by the named model* shows how much of the trajectory the evaluated model produced itself; the rest came from fallback providers (§1.2).

**Totals:** 18 runs · 9 resolved (50 %) · 305 agent steps · 2 319 027 input tokens · 69 424 output tokens · 1 282 s agent time · 1 484 s wall-clock.

---

## 3. Per-Task Breakdown and Evidence Links

Every row links to the solution JSON written by the CLI (`--output`), the agent's audit directory in `evaluations/` (`task.json`, `solution.json`, `stdout.log`, `stderr.log`) and the moulinette grading log.

| Model | Provider | Task (`instance_id`) | Moulinette | Iter. | Input tok. | Output tok. | Agent time (s) | Wall (s) | Retries | Steps by named model | Exit reason | Solution JSON | Evaluation logs | Grading log |
| :--- | :--- | :--- | :---: | :---: | ---: | ---: | ---: | ---: | :---: | :---: | :--- | :--- | :--- | :--- |
| `qwen/qwen3.8-27b` | Groq | `sympy__sympy-13480` | ✅ RESOLVED_FULL | 4 | 5,458 | 219 | 5.7 | 17 | 0 | 4/4 | `final_answer` | [json](results/groq_qwen-qwen3.8-27b_sympy__sympy-13480.json) | [dir](results/evaluations/swebench/2026-12-12_13-56-21/sympy__sympy-13480/) · [stdout](results/evaluations/swebench/2026-12-12_13-56-21/sympy__sympy-13480/stdout.log) | [log](results/validation/groq_qwen-qwen3.8-27b_sympy__sympy-13480.log) |
| `qwen/qwen3.8-27b` | Groq | `sympy__sympy-14711` | ✅ RESOLVED_FULL | 19 | 66,689 | 939 | 89.6 | 100 | 22 | 10/19 | `final_answer` | [json](results/groq_qwen-qwen3.8-27b_sympy__sympy-14711.json) | [dir](results/evaluations/swebench/2026-12-12_13-58-07/sympy__sympy-14711/) · [stdout](results/evaluations/swebench/2026-12-12_13-58-07/sympy__sympy-14711/stdout.log) | [log](results/validation/groq_qwen-qwen3.8-27b_sympy__sympy-14711.log) |
| `qwen/qwen3.8-27b` | Groq | `pydata__xarray-4629` | ✅ RESOLVED_FULL | 7 | 17,255 | 435 | 35.6 | 47 | 7 | 4/7 | `final_answer` | [json](results/groq_qwen-qwen3.8-27b_pydata__xarray-4629.json) | [dir](results/evaluations/swebench/2026-12-12_13-58-59/pydata__xarray-4629/) · [stdout](results/evaluations/swebench/2026-12-12_13-58-59/pydata__xarray-4629/stdout.log) | [log](results/validation/groq_qwen-qwen3.8-27b_pydata__xarray-4629.log) |
| `gemini-3.5-flash-lite` | Google Gemini | `sympy__sympy-13480` | ✅ RESOLVED_FULL | 8 | 15,912 | 229 | 9.0 | 20 | 0 | 8/8 | `final_answer` | [json](results/gemini_gemini-3.5-flash-lite_sympy__sympy-13480.json) | [dir](results/evaluations/swebench/2026-12-12_13-56-45/sympy__sympy-13480/) · [stdout](results/evaluations/swebench/2026-12-12_13-56-45/sympy__sympy-13480/stdout.log) | [log](results/validation/gemini_gemini-3.5-flash-lite_sympy__sympy-13480.log) |
| `gemini-3.5-flash-lite` | Google Gemini | `sympy__sympy-14711` | ❌ no patch | 30 | 187,835 | 1,016 | 103.5 | 115 | 10 | 29/30 | 30-iteration limit | [json](results/gemini_gemini-3.5-flash-lite_sympy__sympy-14711.json) | [dir](results/evaluations/swebench/2026-12-12_13-58-45/sympy__sympy-14711/) · [stdout](results/evaluations/swebench/2026-12-12_13-58-45/sympy__sympy-14711/stdout.log) | [log](results/validation/gemini_gemini-3.5-flash-lite_sympy__sympy-14711.log) |
| `gemini-3.5-flash-lite` | Google Gemini | `pydata__xarray-4629` | ✅ RESOLVED_FULL | 20 | 170,732 | 949 | 72.7 | 84 | 10 | 20/20 | `final_answer` | [json](results/gemini_gemini-3.5-flash-lite_pydata__xarray-4629.json) | [dir](results/evaluations/swebench/2026-12-12_14-00-14/pydata__xarray-4629/) · [stdout](results/evaluations/swebench/2026-12-12_14-00-14/pydata__xarray-4629/stdout.log) | [log](results/validation/gemini_gemini-3.5-flash-lite_pydata__xarray-4629.log) |
| `gemini-3.5-flash` | Google Gemini | `sympy__sympy-13480` | ✅ RESOLVED_FULL | 16 | 64,167 | 773 | 62.1 | 73 | 5 | 14/16 | `final_answer` | [json](results/gemini_gemini-3.5-flash_sympy__sympy-13480.json) | [dir](results/evaluations/swebench/2026-12-13_09-44-47/sympy__sympy-13480/) · [stdout](results/evaluations/swebench/2026-12-13_09-44-47/sympy__sympy-13480/stdout.log) | [log](results/validation/gemini_gemini-3.5-flash_sympy__sympy-13480.log) |
| `gemini-3.5-flash` | Google Gemini | `sympy__sympy-14711` | ❌ no patch | 7 | 48,179 | 10,000 | 75.3 | 87 | 0 | 7/7 | Output-token limit | [json](results/gemini_gemini-3.5-flash_sympy__sympy-14711.json) | [dir](results/evaluations/swebench/2026-12-13_09-46-19/sympy__sympy-14711/) · [stdout](results/evaluations/swebench/2026-12-13_09-46-19/sympy__sympy-14711/stdout.log) | [log](results/validation/gemini_gemini-3.5-flash_sympy__sympy-14711.log) |
| `gemini-3.5-flash` | Google Gemini | `pydata__xarray-4629` | ❌ no patch | 19 | 288,435 | 8,226 | 140.4 | 152 | 5 | 18/19 | Input-token limit | [json](results/gemini_gemini-3.5-flash_pydata__xarray-4629.json) | [dir](results/evaluations/swebench/2026-12-13_09-48-56/pydata__xarray-4629/) · [stdout](results/evaluations/swebench/2026-12-13_09-48-56/pydata__xarray-4629/stdout.log) | [log](results/validation/gemini_gemini-3.5-flash_pydata__xarray-4629.log) |
| `meta/muse-ember-1.1:free` | OpenRouter | `sympy__sympy-13480` | ✅ RESOLVED_FULL | 5 | 11,069 | 2,731 | 12.8 | 24 | 0 | 5/5 | `final_answer` | [json](results/openrouter_meta-muse-ember-1.1-free_sympy__sympy-13480.json) | [dir](results/evaluations/swebench/2026-12-12_14-05-06/sympy__sympy-13480/) · [stdout](results/evaluations/swebench/2026-12-12_14-05-06/sympy__sympy-13480/stdout.log) | [log](results/validation/openrouter_meta-muse-ember-1.1-free_sympy__sympy-13480.log) |
| `meta/muse-ember-1.1:free` | OpenRouter | `sympy__sympy-14711` | ❌ no patch | 11 | 115,550 | 10,000 | 44.1 | 55 | 0 | 11/11 | Output-token limit | [json](results/openrouter_meta-muse-ember-1.1-free_sympy__sympy-14711.json) | [dir](results/evaluations/swebench/2026-12-12_14-06-06/sympy__sympy-14711/) · [stdout](results/evaluations/swebench/2026-12-12_14-06-06/sympy__sympy-14711/stdout.log) | [log](results/validation/openrouter_meta-muse-ember-1.1-free_sympy__sympy-14711.log) |
| `meta/muse-ember-1.1:free` | OpenRouter | `pydata__xarray-4629` | ❌ no patch | 19 | 277,147 | 9,372 | 74.9 | 86 | 0 | 19/19 | Input-token limit | [json](results/openrouter_meta-muse-ember-1.1-free_pydata__xarray-4629.json) | [dir](results/evaluations/swebench/2026-12-12_14-07-37/pydata__xarray-4629/) · [stdout](results/evaluations/swebench/2026-12-12_14-07-37/pydata__xarray-4629/stdout.log) | [log](results/validation/openrouter_meta-muse-ember-1.1-free_pydata__xarray-4629.log) |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | OpenRouter | `sympy__sympy-13480` | ❌ no patch | 30 | 143,850 | 2,838 | 99.1 | 110 | 0 | 30/30 | 30-iteration limit | [json](results/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_sympy__sympy-13480.json) | [dir](results/evaluations/swebench/2026-12-13_09-45-44/sympy__sympy-13480/) · [stdout](results/evaluations/swebench/2026-12-13_09-45-44/sympy__sympy-13480/stdout.log) | [log](results/validation/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_sympy__sympy-13480.log) |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | OpenRouter | `sympy__sympy-14711` | ❌ no patch | 30 | 201,425 | 4,805 | 175.2 | 187 | 1 | 30/30 | 30-iteration limit | [json](results/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_sympy__sympy-14711.json) | [dir](results/evaluations/swebench/2026-12-13_09-48-56/sympy__sympy-14711/) · [stdout](results/evaluations/swebench/2026-12-13_09-48-56/sympy__sympy-14711/stdout.log) | [log](results/validation/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_sympy__sympy-14711.log) |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | OpenRouter | `pydata__xarray-4629` | ❌ no patch | 30 | 248,454 | 6,689 | 147.7 | 159 | 1 | 30/30 | 30-iteration limit | [json](results/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_pydata__xarray-4629.json) | [dir](results/evaluations/swebench/2026-12-13_09-51-40/pydata__xarray-4629/) · [stdout](results/evaluations/swebench/2026-12-13_09-51-40/pydata__xarray-4629/stdout.log) | [log](results/validation/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_pydata__xarray-4629.log) |
| `nvidia/nemotron-3.5-lightning:free` | OpenRouter | `sympy__sympy-13480` | ✅ RESOLVED_FULL | 13 | 33,696 | 1,744 | 19.9 | 31 | 1 | 13/13 | `final_answer` | [json](results/openrouter_nvidia-nemotron-3.5-lightning-free_sympy__sympy-13480.json) | [dir](results/evaluations/swebench/2026-12-13_09-52-16/sympy__sympy-13480/) · [stdout](results/evaluations/swebench/2026-12-13_09-52-16/sympy__sympy-13480/stdout.log) | [log](results/validation/openrouter_nvidia-nemotron-3.5-lightning-free_sympy__sympy-13480.log) |
| `nvidia/nemotron-3.5-lightning:free` | OpenRouter | `sympy__sympy-14711` | ❌ no patch (metrics INVALID) | 21 | 304,158 | 7,240 | 72.2 | 84 | 3 | 3/21 | Input-token limit | [json](results/openrouter_nvidia-nemotron-3.5-lightning-free_sympy__sympy-14711.json) | [dir](results/evaluations/swebench/2026-12-13_09-53-45/sympy__sympy-14711/) · [stdout](results/evaluations/swebench/2026-12-13_09-53-45/sympy__sympy-14711/stdout.log) | [log](results/validation/openrouter_nvidia-nemotron-3.5-lightning-free_sympy__sympy-14711.log) |
| `nvidia/nemotron-3.5-lightning:free` | OpenRouter | `pydata__xarray-4629` | ✅ RESOLVED_FULL | 16 | 119,016 | 1,219 | 41.8 | 53 | 5 | 0/16 | `final_answer` | [json](results/openrouter_nvidia-nemotron-3.5-lightning-free_pydata__xarray-4629.json) | [dir](results/evaluations/swebench/2026-12-13_09-54-43/pydata__xarray-4629/) · [stdout](results/evaluations/swebench/2026-12-13_09-54-43/pydata__xarray-4629/stdout.log) | [log](results/validation/openrouter_nvidia-nemotron-3.5-lightning-free_pydata__xarray-4629.log) |

**Per task:**

| Task | Resolved by | Notes |
| :--- | :---: | :--- |
| `sympy__sympy-13480` | 5/6 | Every resolving model applied the one-token fix `cotm → cothm`. `nemotron-3-ultra` made the same edit at step 2 but never submitted it (§6.2). |
| `sympy__sympy-14711` | 1/6 | Only Qwen (with 9 fallback steps by `gemini-3.5-flash-lite`) solved it. The other runs ended on the 30-iteration limit (flash-lite, Nemotron-ultra) or on a token limit (`gemini-3.5-flash`, muse-ember, lightning). |
| `pydata__xarray-4629` | 3/6 | All three resolving trajectories produced the canonical one-line fix `return dict(variable_attrs[0])`. |

---

## 4. Provider Reliability

| Model / Provider | Avg. response time per step (ms) | LLM errors (429 / 413) | Availability / quota notes |
| :--- | :---: | :---: | :--- |
| `qwen/qwen3.8-27b` (Groq) | 3 836 (921 when not throttled) | 29 (28 / 1) | Very fast inference, but the free tier allows only **7 000 input and 1 000 output tokens per minute per organisation**. A SWE-bench context passes 7 000 tokens after a few steps, so Groq throttled most calls once the conversation grew. A 413 ("request too large") marked Groq unavailable for the rest of one run. 14 fallbacks to Gemini; 12/30 steps served by `gemini-3.5-flash-lite`. |
| `gemini-3.5-flash-lite` (Gemini) | 2 638 (680 when not throttled) | 20 (19 / 1) | Bursts of bare 429s on both Gemini keys in `xarray-4629` and `sympy-14711` triggered 7 fallback hops. Those hops met Groq's 413 and OpenRouter's daily quota (4 of the 429s), so the manager restored Gemini on the next call: 57/58 steps were still served by flash-lite. |
| `gemini-3.5-flash` (Gemini) | 6 035 | 10 (9 / 1) | Slowest model per step (≈ 10 s on `sympy-14711`), because its replies are very long. Bare 429s on both keys triggered 4 fallbacks; 39/42 steps were served by its own model. |
| `meta/muse-ember-1.1:free` (OpenRouter) | 3 175 | 0 | 100 % available, no provider errors. |
| `nvidia/nemotron-3-ultra-550b-a55b:free` (OpenRouter) | 4 370 | 2 (2 / 0) | Both errors were `free-models-per-day` on key 0, which ran out during `sympy-14711`. Rotation to key 1 kept all 90 steps on the model. |
| `nvidia/nemotron-3.5-lightning:free` (OpenRouter) | 2 202 | 9 (8 / 1) | Key 1 also ran out of daily quota during its `sympy-14711` task. From then on, every step went to the fallback chain: only 16/50 steps were served by lightning (13 in `sympy-13480`, 3 in `sympy-14711`). |

---

## 5. Ablation Study: Cross-Provider Fallback On vs Off

* **Change tested:** cross-provider fallback disabled. The Gemini and OpenRouter key variables were set to empty strings in the process environment only. `load_dotenv()` doesn't override existing variables, so `get_providers_config()` returned only Groq (verified before running). Key rotation inside Groq (2 keys) stayed active. No code or `.env` change was made.
* **Model and tasks held constant:** `qwen/qwen3.8-27b` (Groq), same 3 tasks, same CLI and limits. Evidence: [`results/ablation_no_fallback/`](results/ablation_no_fallback/).

| Task | Fallback on (§3) | Fallback off | Fallback off: iterations / requests / input tokens / retries | Notes (fallback off) | Evidence |
| :--- | :---: | :---: | :---: | :--- | :--- |
| `sympy__sympy-13480` | ✅ RESOLVED_FULL (4 it.) | ✅ RESOLVED_FULL | 6 / 7 / 10 097 / 1 | One ITPM 429, absorbed by key rotation. | [json](results/ablation_no_fallback/groq_qwen-qwen3.8-27b_sympy__sympy-13480.json) · [grading](results/ablation_no_fallback/validation/groq_qwen-qwen3.8-27b_sympy__sympy-13480.log) · [eval](results/evaluations/swebench/2026-12-13_10-32-10/sympy__sympy-13480/) |
| `sympy__sympy-14711` | ✅ RESOLVED_FULL (19 it., 9 by Gemini) | ❌ no patch | 11 / 26 / 31 318 / 15 | `Total failure: All providers exhausted`. Each request needed ≈ 4 900 tokens against Groq's 7 000-tokens-per-minute cap; four consecutive 429s (Groq asked for waits between 3 and 39 s across the task) used up the per-call attempts of both keys. | [json](results/ablation_no_fallback/groq_qwen-qwen3.8-27b_sympy__sympy-14711.json) · [grading](results/ablation_no_fallback/validation/groq_qwen-qwen3.8-27b_sympy__sympy-14711.log) · [eval](results/evaluations/swebench/2026-12-13_10-33-50/sympy__sympy-14711/) |
| `pydata__xarray-4629` | ✅ RESOLVED_FULL (7 it., 3 by Gemini) | ✅ RESOLVED_FULL | 7 / 18 / 20 256 / 11 | Resolved, but 11 retries pushed the average latency per step to 7.7 s (4.4 s with fallback). | [json](results/ablation_no_fallback/groq_qwen-qwen3.8-27b_pydata__xarray-4629.json) · [grading](results/ablation_no_fallback/validation/groq_qwen-qwen3.8-27b_pydata__xarray-4629.log) · [eval](results/evaluations/swebench/2026-12-13_10-35-07/pydata__xarray-4629/) |

**Before vs after:**

* Pass rate falls from **3/3 to 2/3**.
* Average latency per step rises from 3.8 s to 5.2 s, with 27 retries in 24 steps (vs 29 retries in 30 steps with fallback).
* Qwen was on the right track in the failed run: it read the correct file at step 1. Groq's per-minute token cap ran out before the agent's back-off (2/4/8 s) could absorb it.

**Conclusion:** on Groq's free tier, cross-provider fallback is what makes Qwen reliable on SWE-bench-sized contexts.

---

## 6. Behaviour and Resilience Analysis

### 6.1 Patch quality

* **Resolving patches matched the reference fix closely.**
  * `sympy-13480`: the one-token fix `cotm → cothm`.
  * `xarray-4629`: `return dict(variable_attrs[0])`.
  * `sympy-14711`: Qwen added `if other == 0: return self` at the start of `Vector.__add__`, together with a regression assertion `sum([A.x, (0 * A.x)]) == A.x` in `test_vector.py`.
* **Regression tests:** `gemini-3.5-flash-lite` (`xarray-4629`), `gemini-3.5-flash` (`sympy-13480`), Qwen (`sympy-14711`) and the fallback-driven lightning trajectory (`xarray-4629`) added tests to the repository's test files (25–31 line patches). The moulinette discards and re-applies the official tests, so these didn't affect grading, but they show good engineering behaviour. The other resolving runs produced **minimal 13-line patches**.
* **No-patch runs** (9/18) never submitted a diff:
  * 5 stopped on a token limit: input for `gemini-3.5-flash` and muse-ember on `xarray-4629` and lightning on `sympy-14711`; output for `gemini-3.5-flash` and muse-ember on `sympy-14711`.
  * 4 reached the 30-iteration limit: flash-lite on `sympy-14711`, Nemotron-ultra on all three tasks.
  * In most of these the model never edited the source file. The exceptions are Nemotron-ultra on `sympy-13480` (correct edit at step 2) and `gemini-3.5-flash` on `xarray-4629` (edits at steps 16 and 19, cut short by the input limit).

### 6.2 Tool and code-format adherence

* Every model used the expected `` ```python `` code-block protocol and the MCP tool functions (`read_file`, `edit_file`, `run_command`, `get_patch`, `final_answer`).
* **Format warnings** ("no executable code block") were rare (0–3 per run). They came mostly from Gemini models returning **empty replies** and from muse-ember writing prose inside code blocks (`invalid character '—'` syntax errors).
* **Qwen showed the best adherence:** 0 format warnings on the sympy tasks, at most 2 error observations, and the patched file read at step 1 or 2 in every task.
* **Nemotron-ultra: syntax errors in its own tool calls.** It produced the most error observations (27 in `xarray-4629`, 12 in `sympy-13480`, 9 in `sympy-14711`). They were mostly Python syntax errors in its own calls (12 × `'(' was never closed`, 6 × `unterminated string literal` in `xarray-4629`), caused by wrapping multi-line `python -c` scripts and heredocs inside single-quoted strings.
* **Nemotron-ultra: no submission.**
  * `sympy-13480`: it applied the correct edit at step 2, then spent 27 steps writing and re-running a `test_fix.py`. At step 30 it called `get_patch()`, which printed the correct diff, but it never called `final_answer`, so the run ended with an empty solution.
  * `xarray-4629`: it never edited `merge.py`. Its only edit, at step 11, was a test script, and that call failed with a syntax error.
* **Nemotron-lightning on `sympy-13480`:** it applied the fix at step 3, then called `final_answer` three times with the diff pasted as unquoted text (`SyntaxError`). It finally submitted with `final_answer(get_patch())` at step 13.
* **muse-ember** issued 150-line-plus `read_file` windows (5 each on its failing tasks), which pushed observations to ≈ 4–5 k characters per step. Its attempts to import `pathlib` were blocked by the sandbox's import allow-list, which shows the security layer working as intended.

**Intermediary metrics.**

* *Exploration efficiency:* first step whose code references a file that appears in the final patch.
* *Submission discipline:* the gap between the first source edit and `final_answer`.
* *Error observations:* steps whose sandbox output contains an `Error:` string, including Python tracebacks printed by the repository code.

| Model | Task | First read/edit of patched file (step) | First source edit (step) | `final_answer` (step) | Patch lines | Format warnings | Error observations | Steps by fallback model |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `qwen/qwen3.8-27b` | `sympy__sympy-13480` | Step 1 | Step 2 | Step 4 | 13 | 0 | 0 | — |
| `qwen/qwen3.8-27b` | `sympy__sympy-14711` | Step 1 | Step 11 | Step 19 | 27 | 0 | 0 | `gemini-3.5-flash-lite`×9 |
| `qwen/qwen3.8-27b` | `pydata__xarray-4629` | Step 2 | Step 3 | Step 7 | 13 | 1 | 2 | `gemini-3.5-flash-lite`×3 |
| `gemini-3.5-flash-lite` | `sympy__sympy-13480` | Step 1 | Step 3 | Step 8 | 13 | 1 | 1 | — |
| `gemini-3.5-flash-lite` | `sympy__sympy-14711` | — | — | — | 0 | 3 | 6 | `qwen/qwen3.8-27b`×1 |
| `gemini-3.5-flash-lite` | `pydata__xarray-4629` | Step 5 | Step 8 | Step 20 | 31 | 3 | 2 | — |
| `gemini-3.5-flash` | `sympy__sympy-13480` | Step 2 | Step 6 | Step 16 | 25 | 1 | 1 | `qwen/qwen3.8-27b`×2 |
| `gemini-3.5-flash` | `sympy__sympy-14711` | — | — | — | 0 | 2 | 1 | — |
| `gemini-3.5-flash` | `pydata__xarray-4629` | — | Step 16 | — | 0 | 1 | 7 | `nvidia/nemotron-3-ultra-550b-a55b:free`×1 |
| `meta/muse-ember-1.1:free` | `sympy__sympy-13480` | Step 2 | Step 3 | Step 5 | 13 | 1 | 1 | — |
| `meta/muse-ember-1.1:free` | `sympy__sympy-14711` | — | — | — | 0 | 2 | 5 | — |
| `meta/muse-ember-1.1:free` | `pydata__xarray-4629` | — | — | — | 0 | 1 | 8 | — |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | `sympy__sympy-13480` | — | Step 2 | — | 0 | 0 | 12 | — |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | `sympy__sympy-14711` | — | — | — | 0 | 0 | 9 | — |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | `pydata__xarray-4629` | — | — | — | 0 | 0 | 27 | — |
| `nvidia/nemotron-3.5-lightning:free` | `sympy__sympy-13480` | Step 2 | Step 3 | Step 13 | 13 | 0 | 6 | — |
| `nvidia/nemotron-3.5-lightning:free` | `sympy__sympy-14711` | — | — | — | 0 | 2 | 9 | `gemini-3.5-flash-lite`×18 |
| `nvidia/nemotron-3.5-lightning:free` | `pydata__xarray-4629` | Step 2 | Step 7 | Step 16 | 31 | 3 | 3 | `gemini-3.5-flash-lite`×16 |

Qwen had the tightest submission discipline: 2 steps from edit to submission on `sympy-13480`, 4 on `xarray-4629`. `gemini-3.5-flash-lite` (12 steps on `xarray-4629`) and `gemini-3.5-flash` (10 on `sympy-13480`) spent extra steps writing and running regression tests before submitting.

### 6.3 Quota and rate-limit handling (key rotation and fallback)

The provider manager behaved as designed in every observed case:

* **Bare / transient 429** (Gemini, Groq ITPM): rotation to the next key. Once all keys of the provider fail, exponential back-off (2/4/8/16 s), then `[Provider Fallback]` to the next provider and its default model. Then `[Provider Restore]` on the next call, so the preferred model is always retried first. Qwen on `sympy-14711` shows this in full: 11 fallbacks within one task, resolved anyway.
* **Daily quota** (`free-models-per-day` on OpenRouter, 14 occurrences): classified as a dead key and skipped for the rest of the run. The next key was used immediately, with no back-off.
* **413 on Groq** (a single request larger than the 7 000-token per-minute cap, 4 occurrences): classified as a dead provider. Groq was dropped for the rest of that task and the chain moved on to OpenRouter.
* **Totals:** **70 LLM errors** (66 × HTTP 429, 4 × HTTP 413), **41 key rotations** and **29 provider fallbacks** were absorbed. **None of the 18 runs failed because of a provider error.** The only provider-induced failure was in the ablation, with fallback disabled (§5).

### 6.4 Limitations observed in each free tier

| Free tier | Limits hit during this benchmark | Impact on the agent |
| :--- | :--- | :--- |
| **Google Gemini** | Bursts of bare 429s (no body) on both keys. `gemini-3.5-flash` sometimes returns empty content, otherwise very long replies (≈ 1 900 tokens per step on `sympy-14711`). `gemma-4-31b-it` timed out. Daily quota resets at midnight Pacific (09:00 CET) and applies per Google Cloud project, not per key. | `flash-lite` is fast and reliable as both a primary and a fallback model. `flash` used its whole 10 000 output-token budget in 7 steps on `sympy-14711`. |
| **Groq** | **7 000 input TPM / 1 000 output TPM per organisation** for `qwen/qwen3.8-27b`. 413 when a single prompt exceeds 7 000 tokens. Only one non-OpenAI general-purpose chat model is available. | Fastest raw inference, but SWE-bench contexts (10–25 k tokens after a few steps) can't be served at full speed. Weaker alone (2/3 in the ablation), best with fallback (3/3). |
| **OpenRouter (`:free`)** | **50 free requests/day per key** (reported by `/key`) for accounts with less than 10 $ of credits, resetting at 00:00 UTC; failed requests count too. One Nemotron model's three tasks (92 requests) consumed most of the two keys' combined 100. Upstream 429 for `gemma-4-31b-it:free`. | A second key is effectively mandatory, and one day's free quota covers about one model × three tasks. Model quality varies widely (0/3 to 2/3). |

---

## 7. Conclusions and Recommendations

* **Primary model: `qwen/qwen3.8-27b` (Groq).**
  * The only model to resolve 3/3.
  * Best tool-format discipline and the leanest trajectories: 10 steps and 29.8 k input tokens per task on average, with sub-second inference when not throttled.
  * Its free tier's 7 000-ITPM cap means it should always run **with cross-provider fallback** (2/3 without, §5).
* **First fallback: `gemini-3.5-flash-lite` (Gemini).**
  * 2/3 on its own model, fastest per step when not throttled (≈ 0.7 s).
  * Robust enough to carry other models' trajectories as a fallback: it served 12 of Qwen's steps and 34 of lightning's.
  * Its weakness is `sympy-14711`, where it explored until the iteration limit without editing.
* **Last resort: OpenRouter `:free` models.**
  * `nemotron-3.5-lightning` solved `sympy-13480` on its own model, but the free daily quota left too few requests to judge it on the other two tasks.
* **Disregarded:**
  * `nvidia/nemotron-3-ultra-550b-a55b:free`: 0/3. It localises and even fixes bugs, but doesn't submit within 30 iterations, and its multi-line shell commands are error-prone.
  * `gemini-3.5-flash`: 1/3. Very long replies exhaust the token budgets, and it is the slowest per step.
  * `meta/muse-ember-1.1:free`: 1/3. The most verbose model: 7.4 k output tokens per task, plus wide file reads that exhaust the input budget.
* **Suggested provider order for `.env` / `config_api.py`:** Groq (`qwen/qwen3.8-27b`) → Gemini (`gemini-3.5-flash-lite`) → OpenRouter (`nemotron-3.5-lightning:free`). Use API keys from **separate Google Cloud projects / OpenRouter accounts**, because Gemini quotas are per project and OpenRouter's free counter is per key. Consider 10 $ of OpenRouter credits (1 000 free requests/day) if OpenRouter models are to be benchmarked on more tasks.

### 7.1 Final pipeline: why Gemini Flash-Lite is first

The order above is the best one for SWE-bench alone. The default order shipped in `config_api.py` is different: **Gemini `gemini-3.5-flash-lite` → Groq `qwen/qwen3.8-27b` → OpenRouter `nvidia/nemotron-3-ultra-550b-a55b:free`**. There are two reasons:

1. **The evaluation scripts pass no `--model-name`,** so the first configured provider serves both benchmarks, and MBPP's budget is tiny (1,500 output tokens, 6,000 input tokens). With Qwen first, Qwen's reasoning used up that budget. In a run of the exam's MBPP setup, 4 of 5 tasks failed with `TokenBudgetExceeded`, three of them within one or two calls ([progress log](results/final_pipeline/mbpp_qwen_first/progress.tsv); for example, [seed 9](results/final_pipeline/mbpp_qwen_first/mbpp_seed9/mbpp_solution.json) used 1 iteration and all 1,500 output tokens). With Gemini Flash-Lite first, the final code passed the official exam scripts: **MBPP 5/5, SWE-bench 3/3, sandbox 14/14** ([MBPP log](results/final_pipeline/exam_final/mbpp.log), [SWE-bench log](results/final_pipeline/exam_final/swe.log), [sandbox log](results/final_pipeline/exam_final/sandbox.log)).
2. **Flash-Lite resolved 2/3 SWE-bench tasks on its own model in this benchmark,** and it was the fastest model per step. Qwen stays second, so it still serves when Gemini is unavailable.

For SWE-bench-only runs, `--model-name qwen/qwen3.8-27b --provider-url https://api.groq.com/openai/v1` makes Qwen the primary model.

---

## Appendix A: Artefact Index

| Path | Content |
| :--- | :--- |
| [`results/tasks/`](results/tasks/) | The 3 SWE-bench task JSONs (dumped with the moulinette). |
| `results/<provider>_<model>_<task>.json` | The 18 solution files (`SolutionOutput`, full step traces). |
| [`results/logs/`](results/logs/) | Agent stdout/stderr per run, per-lane timing logs (`lane_*.log`) and [`container_checks.log`](results/logs/container_checks.log). |
| [`results/validation/`](results/validation/) | Moulinette grading output (correctness + metrics) per run. |
| [`results/ablation_no_fallback/`](results/ablation_no_fallback/) | Ablation solutions, logs and grading. |
| [`results/evaluations/swebench/`](results/evaluations/swebench/) | The agent's own audit logs (`task.json`, `solution.json`, `stdout.log`, `stderr.log`) per run. |

## Appendix B: Reproduction

```bash
# 0. Prerequisite: `docker` on PATH must reach a running Docker-compatible engine
docker info >/dev/null && echo "container engine OK"

# 1. Task files
(cd moulinette && uv sync && for t in sympy__sympy-13480 sympy__sympy-14711 pydata__xarray-4629; do
   uv run moulinette_eval dump swebench --task-id $t --output ../results/tasks/$t.json; done)

# 2. One run (repeat for each model x task)
timeout -s TERM -k 30 900 uv run python agent_swebench.py \
  --task-file results/tasks/sympy__sympy-13480.json \
  --output results/groq_qwen-qwen3.8-27b_sympy__sympy-13480.json \
  --model-name qwen/qwen3.8-27b --provider-url https://api.groq.com/openai/v1
docker ps -a --filter name=agent_smith      # must be empty after each run

# 3. Grading (Docker SDK; set DOCKER_HOST if the engine's API socket isn't the default)
(cd moulinette && uv run moulinette_eval validate swebench ../results/tasks/sympy__sympy-13480.json \
   ../results/groq_qwen-qwen3.8-27b_sympy__sympy-13480.json)

# 4. Ablation (fallback off, process env only)
env OPENROUTER_API_KEYS= GOOGLE_GEMINI_KEYS= uv run python agent_swebench.py ...
```

## Appendix C: Container Engine Configuration

* **Engine:** Podman 6.2.1, rootless, on Fedora Linux 45. It provides a Docker-compatible CLI and a Docker Engine–compatible REST API.
* **Agent side:** for the benchmark processes only, a directory containing a symlink `docker → podman` was put first on `PATH`, so the agent's unchanged `docker run/exec/kill/rm` calls reached this engine. No source file was modified for this.
* **Grader side:** the moulinette's Docker SDK was pointed (`DOCKER_HOST`) at the engine's Docker-compatible API socket, served by `podman system service`.
* **Images and results:** the official SWE-bench images were used as published. Every container was created, used and removed through the Docker CLI/API semantics the agent expects. The per-run listings in `container_checks.log` were taken with `docker ps -a --filter name=agent_smith` (through the same `PATH` entry); the final unfiltered listings were taken with `podman ps -a`.
