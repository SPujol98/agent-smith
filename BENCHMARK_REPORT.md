# Agent Smith — SWE-bench Model Benchmark Report

> **Dates:** 2026-12-12 13:56–14:12 CET and 2026-12-13 09:43–09:56 CET (benchmark), 2026-12-13 10:32–10:35 CET (ablation). Scheduled around the free tiers' daily quota windows.
> **Host:** Fedora Linux 45 (kernel 7.3.8), 20 vCPU, 31 GiB RAM · **Container engine:** Docker-compatible engine, driven through the `docker` CLI and the Docker Engine API (details in Appendix C) · **Python:** 3.10.22 via `uv`
>
> All raw evidence is in [`results/`](results/) (one `solution.json` per model × task, agent stdout logs, moulinette grading logs, container-cleanup checks) and in [`results/evaluations/swebench/`](results/evaluations/swebench/) (the agent's own audit logs).

---

## Report scope at a glance

This report has two parts. **Part A** (§0–§7) is the final benchmark, run on the near-final agent. **Part B** (§B1–§B9) is an earlier benchmark and the agent ablation it led to. Together they cover:

| Dimension | Count | Where |
| :--- | :-: | :--- |
| Models that served steps | **8** (10 requested) | Part A: `qwen3.8-27b`, `gemini-3.5-flash-lite`, `gemini-3.5-flash`, `nemotron-3-ultra`, `nemotron-3.5-lightning`, `muse-ember-1.1`. Part B adds `gemini-3.1-flash-lite` and `gpt-oss-120b`; `gemma-4-31b-it` and `nemotron-3.5-super-vl` never served a step (§B1.3). |
| Providers | **3** | Google Gemini, Groq, OpenRouter (all free tiers) |
| SWE-bench tasks | **3** | `sympy-13480`, `sympy-14711`, `pydata/xarray-4629` (same 3 in both parts, so results are comparable) |
| Graded SWE-bench runs | **18 + 3 + 12** | §3 (benchmark), §5 (ablation), §B7.1 (v0 vs v4, 2 runs per task each); plus the runs of §B3 |
| Intermediary metrics | **3** | First read/edit of the patched file, first source edit, gap between the edit and `final_answer` (§6, §B6) |
| Ablations | **4** | 1. Cross-provider fallback on vs off (§5) · 2. Agent change v0 → v4: budget checks, SIGTERM, retries (§B7.1) · 3. Fallback order (§B7.2) · 4. Provider order for the final pipeline, measured on MBPP (§7.1) |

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

## 8. What both benchmarks agree on

Part A and Part B were run a week apart, on different versions of the agent, with overlapping model sets. Where they agree, the conclusion is more robust than either run alone:

* **Qwen 3.8 27B on Groq is the most accurate and cheapest model, but only with fallback.** It was 8/8 on the trajectories it dominated in Part B and the only 3/3 in Part A. Both parts show the same weakness: Groq's per-minute token cap. Without fallback it drops to 2/3 (§5), and which model takes the overflow decides the hard task (§B7.2).
* **Pass rate hides submission discipline; the intermediary metrics expose it.** Nemotron-Ultra localised the bug early in both parts: it fixed `sympy-13480` at step 2 in Part A and took 27 more iterations to submit in Part B. In Part A it never submitted within 30 iterations. A model that finds the fix but does not submit scores the same as one that never finds it.
* **The agent matters as much as the model.** With the same model and tasks, the v0 → v4 changes took limit violations from 3/11 runs to 0/11 (§B7.1). In Part A, run on the fixed agent, all 18 runs terminated cleanly, with no external timeouts: runs that hit a budget stopped before crossing it.
* **Provider order is a measurable design choice, not a detail.** It changed the outcome three times: the hard SWE-bench task (§B7.2), Qwen's pass rate (§5) and MBPP (1/5 with Qwen first, 5/5 with Gemini Flash-Lite first, §7.1).
* **`success` must be checked against the grader.** In Part B, `gpt-oss-120b` reported success with an invalid diff. In Part A, `success` agreed with the moulinette in all 18 runs. That is a good sign, but every result in this report is still graded with the moulinette.
* **Verbosity is the main cause of failure for the weaker models.** `gemini-3.5-flash` (both parts) and `muse-ember` (Part A) ran into the token budgets through long replies, not wrong reasoning. Smaller budgets favour concise models.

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

---

# Part B: Earlier benchmark and agent ablation (2026-12-09)

Part B is our first benchmark, run on an earlier version of the agent (commit `efc333a`), and the agent ablation it led to (v0 → v4). It adds 2 more models, 2 more ablations and a second set of intermediary metrics to Part A. Its raw data is in [`results/earlier_benchmark/`](results/earlier_benchmark/) and [`results/ablation_v0_v4/`](results/ablation_v0_v4/). Section numbers carry a "B" prefix; line numbers in the findings (§B8) refer to the code at that time.

> **Run date (Part B):** 2026-12-09 · **Host:** Fedora 45 (kernel 7.3.8) · **Container engine:** Podman 6.2.1 (Docker CLI 29.10.1 routed to Podman) · **Agent:** `agent_swebench.py` at commit `efc333a` (unmodified)

## B1. Setup & Methodology

### B1.1 Environment

| Item | Value |
| :--- | :--- |
| OS | Fedora 45, kernel `7.3.8-300.fc45.x86_64` |
| Container engine | **Podman 6.2.1** (rootless). The `docker` CLI (Docker Engine Community 29.10.1) is installed, but `/var/run/docker.sock` is not accessible to the user (`permission denied`). |
| Python / package manager | Python 3.10.22 (project `.venv`), `uv` 0.13.4 |
| Orchestrator | `SWEBenchOrchestrator` → `BaseOrchestrator.run()` (Thought → Python code → Observation loop) with `LLMProviderManager` (multi-key rotation + cross-provider fallback) and an MCP stdio tool server (`mcp_tools_swebench.py`: `read_file`, `edit_file`, `search_code`, `run_command`, `run_tests`, `get_patch`, …) executing via `docker exec` inside the task container |
| SWE-bench images | `swebench/sweb.eval.x86_64.{sympy_1776_sympy-14711, sympy_1776_sympy-13480, pydata_1776_xarray-4629}:latest` (pre-pulled, 2.8 / 2.8 / 5.3 GB) |
| Validator | `moulinette/` → `uv run moulinette_eval validate swebench <task> <solution>` (Docker SDK, pointed to the Podman socket) |

**How Docker was mapped to Podman, without code changes.** The agent shells out to the literal `docker` binary in two places: in the orchestrator, and again inside the MCP tool server subprocess.

1. *First attempt:* `systemctl --user start podman.socket` + `DOCKER_HOST=unix:///run/user/1000/podman/podman.sock`. This works for the orchestrator (container start and cleanup) but **not for the tools**. The MCP SDK launches the tool server with a whitelisted environment (PATH, HOME, …) plus `mcp_env`, so `DOCKER_HOST` is dropped. Every `docker exec` in the tools failed with `permission denied … /var/run/docker.sock`. See [Finding F1](#f1). Those runs were discarded and archived in [`results/invalid_run_mcp_docker_host/`](results/earlier_benchmark/invalid_run_mcp_docker_host/).
2. *Adopted solution:* a two-line `docker` shim placed first on `PATH`. PATH *is* inherited by the MCP server.
   ```sh
   #!/bin/sh
   exec /usr/bin/podman "$@"
   ```
   The moulinette validator uses the Docker Python SDK rather than the CLI, so it ran with `DOCKER_HOST` set to the Podman socket.

### B1.2 Providers & keys (free tiers only)

Keys are read **only** from `.env` via `config_api.get_providers_config()`, as comma-separated lists. Nothing is hardcoded and no key appears in any artefact. Each provider had **2 keys**.

| Provider | Base URL | Keys | Default (fallback) model in `config_api.py` |
| :--- | :--- | :-: | :--- |
| OpenRouter (`:free` models) | `https://openrouter.ai/api/v1` | 2 | `nvidia/nemotron-3-ultra-550b-a55b:free` |
| Groq (free tier) | `https://api.groq.com/openai/v1` | 2 | `qwen/qwen3.8-27b` |
| Google Gemini (AI Studio free tier, OpenAI-compatible endpoint) | `https://generativelanguage.googleapis.com/v1beta/openai/` | 2 | `gemini-3.5-flash-lite` |

No OpenAI endpoint and no paid model was used. When `--provider-url` matches a configured provider, the manager orders the providers as *[requested provider, others in config order]*. On errors it rotates keys first, then providers. On cross-provider fallback it switches to the **fallback provider's default model** (see §B5.3).

### B1.3 Models evaluated (8 requested, ≥ 5 genuinely exercised)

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

### B1.4 SWE-bench tasks

Tasks were dumped with `moulinette_eval dump swebench --task-id …` into [`results/tasks/`](results/earlier_benchmark/tasks/):

| Instance | Repo | Why it was selected |
| :--- | :--- | :--- |
| [`sympy__sympy-13480`](results/earlier_benchmark/tasks/sympy__sympy-13480.json) | sympy/sympy | *Easy / localised:* `NameError` typo (`cotm` → `cothm`) in `coth.eval`. The stack trace in the issue points straight at the line. Tests whether a model can do a minimal, surgical fix. |
| [`sympy__sympy-14711`](results/earlier_benchmark/tasks/sympy__sympy-14711.json) | sympy/sympy | *Medium / semantic:* `sum([N.x, 0*N.x])` raises `TypeError`. The model has to understand Python's `sum` start value and `Vector.__add__`/`__radd__`. It also requires reading a large file (`vector.py`, about 750 lines), which stresses the context and token budget. |
| [`pydata__xarray-4629`](results/earlier_benchmark/tasks/pydata__xarray-4629.json) | pydata/xarray | *Different repo and stack:* aliasing bug (`combine_attrs="override"` returns the same dict instead of a copy). The issue names the exact line. Larger image (5.3 GB) and a heavier test suite. |

### B1.5 Limits & run parameters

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

Model names are sanitised in file names (`/` and `:` → `-`). Agent stdout/stderr is also stored in `results/logs/<same-name>.log`. The per-run start/end timeline is in [`results/logs/_runs.log`](results/earlier_benchmark/logs/_runs.log), and `docker ps -a` snapshots taken after each run are in [`results/logs/_docker_ps.log`](results/earlier_benchmark/logs/_docker_ps.log).

---

## B2. Global Comparison Table (per model)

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
| `gemini-3.5-flash` / `gemini-3.1-flash-lite` | 3 / 3 | 0/3 / 0/3 | Integration-level failures (§B5.2). |

---

## B3. Per-task Breakdown & Evidence

Each row links to the agent's solution JSON in `results/`, the moulinette validation transcript in `results/validation/`, and the agent's captured stdout in `evaluations/swebench/<timestamp>/<task>/`. That `evaluations/` directory also holds `solution.json`, `stderr.log` and `task.json` for the run.

| Model (requested) | Provider | Task | `success` | Verified (moulinette) | Iter. | Requests | In tok | Out tok | Agent time (s) | Retries | Steps served by requested model | Evidence |
|:--|:--|:--|:-:|:-:|--:|--:|--:|--:|--:|--:|:--|:--|
| `nvidia/nemotron-3-ultra-550b-a55b:free` | OpenRouter | `sympy__sympy-13480` | ✅ | ✅ RESOLVED_FULL | 29 | 30 | 142,108 | 2,545 | 225.5 | 1 | 100% (nemotron-3-ultra×29) | [json](results/earlier_benchmark/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_sympy__sympy-13480.json) · [validation](results/earlier_benchmark/validation/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_10-12-14/sympy__sympy-13480/stdout.log) |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | OpenRouter | `sympy__sympy-14711` | ❌ | ❌ no patch | 21 | 21 | 300,885 | 2,950 | 135.2 | 0 | 100% (nemotron-3-ultra×21) | [json](results/earlier_benchmark/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_sympy__sympy-14711.json) · [validation](results/earlier_benchmark/validation/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_10-08-16/sympy__sympy-14711/stdout.log) |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | OpenRouter | `pydata__xarray-4629` | ❌ | ❌ no patch | 30 | 31 | 214,444 | 4,709 | 176.8 | 1 | 100% (nemotron-3-ultra×30) | [json](results/earlier_benchmark/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_pydata__xarray-4629.json) · [validation](results/earlier_benchmark/validation/openrouter_nvidia-nemotron-3-ultra-550b-a55b-free_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_10-15-22/pydata__xarray-4629/stdout.log) |
| `nvidia/nemotron-3.5-super-vl:free` | OpenRouter | `sympy__sympy-13480` | ✅ | ✅ RESOLVED_FULL | 6 | 18 | 9,994 | 503 | 62.3 | 12 | 0% (qwen3.8-27b×6) | [json](results/earlier_benchmark/openrouter_nvidia-nemotron-3.5-super-vl-free_sympy__sympy-13480.json) · [validation](results/earlier_benchmark/validation/openrouter_nvidia-nemotron-3.5-super-vl-free_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_10-33-26/sympy__sympy-13480/stdout.log) |
| `nvidia/nemotron-3.5-super-vl:free` (attempt 1) | OpenRouter | `sympy__sympy-14711` | — | — (killed at 1000 s, rc=124, no JSON) | — | — | — | — | 1010 (wall) | — | — | [empty log](results/earlier_benchmark/logs/openrouter_nvidia-nemotron-3.5-super-vl-free_sympy__sympy-14711.attempt1_timeout.log) · see [F5](#f5) |
| `nvidia/nemotron-3.5-super-vl:free` (attempt 2) | OpenRouter | `sympy__sympy-14711` | ✅ | ✅ RESOLVED_FULL | 26 | 103 | 143,876 | 2,296 | 745.0 | 77 | 0% (qwen3.8-27b×20, gemini-3.5-flash-lite×6) | [json](results/earlier_benchmark/openrouter_nvidia-nemotron-3.5-super-vl-free_sympy__sympy-14711.json) · [validation](results/earlier_benchmark/validation/openrouter_nvidia-nemotron-3.5-super-vl-free_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_10-59-05/sympy__sympy-14711/stdout.log) |
| `nvidia/nemotron-3.5-super-vl:free` | OpenRouter | `pydata__xarray-4629` | ✅ | ✅ RESOLVED_FULL | 8 | 24 | 20,924 | 885 | 144.1 | 16 | 0% (qwen3.8-27b×8) | [json](results/earlier_benchmark/openrouter_nvidia-nemotron-3.5-super-vl-free_pydata__xarray-4629.json) · [validation](results/earlier_benchmark/validation/openrouter_nvidia-nemotron-3.5-super-vl-free_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_10-36-02/pydata__xarray-4629/stdout.log) |
| `google/gemma-4-31b-it:free` | OpenRouter | `sympy__sympy-13480` | ✅ | ✅ RESOLVED_FULL | 6 | 18 | 9,992 | 502 | 63.8 | 12 | 0% (qwen3.8-27b×6) | [json](results/earlier_benchmark/openrouter_google-gemma-4-31b-it-free_sympy__sympy-13480.json) · [validation](results/earlier_benchmark/validation/openrouter_google-gemma-4-31b-it-free_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_10-44-41/sympy__sympy-13480/stdout.log) |
| `google/gemma-4-31b-it:free` | OpenRouter | `sympy__sympy-14711` | ✅ | ✅ RESOLVED_FULL | 23 | 77 | 105,428 | 1,274 | 432.3 | 54 | 0% (qwen3.8-27b×19, gemini-3.5-flash-lite×4) | [json](results/earlier_benchmark/openrouter_google-gemma-4-31b-it-free_sympy__sympy-14711.json) · [validation](results/earlier_benchmark/validation/openrouter_google-gemma-4-31b-it-free_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_10-43-26/sympy__sympy-14711/stdout.log) |
| `google/gemma-4-31b-it:free` | OpenRouter | `pydata__xarray-4629` | ✅ | ✅ RESOLVED_FULL | 7 | 21 | 20,122 | 840 | 88.4 | 14 | 0% (qwen3.8-27b×7) | [json](results/earlier_benchmark/openrouter_google-gemma-4-31b-it-free_pydata__xarray-4629.json) · [validation](results/earlier_benchmark/validation/openrouter_google-gemma-4-31b-it-free_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_10-46-21/pydata__xarray-4629/stdout.log) |
| `qwen/qwen3.8-27b` | Groq | `sympy__sympy-13480` | ✅ | ✅ RESOLVED_FULL | 6 | 6 | 9,994 | 503 | 41.2 | 0 | 100% (qwen3.8-27b×6) | [json](results/earlier_benchmark/groq_qwen-qwen3.8-27b_sympy__sympy-13480.json) · [validation](results/earlier_benchmark/validation/groq_qwen-qwen3.8-27b_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_10-06-45/sympy__sympy-13480/stdout.log) |
| `qwen/qwen3.8-27b` | Groq | `sympy__sympy-14711` | ❌ | ❌ no patch | 30 | 85 | 243,788 | 2,495 | 579.4 | 55 | 40% (nemotron-3-ultra×17, qwen3.8-27b×12, gemini-3.5-flash-lite×1) | [json](results/earlier_benchmark/groq_qwen-qwen3.8-27b_sympy__sympy-14711.json) · [validation](results/earlier_benchmark/validation/groq_qwen-qwen3.8-27b_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_10-19-31/sympy__sympy-14711/stdout.log) |
| `qwen/qwen3.8-27b` | Groq | `pydata__xarray-4629` | ✅ | ✅ RESOLVED_FULL | 7 | 7 | 20,252 | 934 | 162.3 | 0 | 100% (qwen3.8-27b×7) | [json](results/earlier_benchmark/groq_qwen-qwen3.8-27b_pydata__xarray-4629.json) · [validation](results/earlier_benchmark/validation/groq_qwen-qwen3.8-27b_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_10-09-40/pydata__xarray-4629/stdout.log) |
| `openai/gpt-oss-120b` | Groq | `sympy__sympy-13480` | ✅ | ✅ RESOLVED_FULL | 25 | 41 | 80,212 | 5,734 | 239.9 | 16 | 84% (gpt-oss-120b×21, gemini-3.5-flash-lite×4) | [json](results/earlier_benchmark/groq_openai-gpt-oss-120b_sympy__sympy-13480.json) · [validation](results/earlier_benchmark/validation/groq_openai-gpt-oss-120b_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_10-23-42/sympy__sympy-13480/stdout.log) |
| `openai/gpt-oss-120b` | Groq | `sympy__sympy-14711` | ✅ | ❌ RESOLVED_NO | 10 | 23 | 25,906 | 9,258 | 208.4 | 13 | 70% (gpt-oss-120b×7, gemini-3.5-flash-lite×3) | [json](results/earlier_benchmark/groq_openai-gpt-oss-120b_sympy__sympy-14711.json) · [validation](results/earlier_benchmark/validation/groq_openai-gpt-oss-120b_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_10-30-59/sympy__sympy-14711/stdout.log) |
| `openai/gpt-oss-120b` | Groq | `pydata__xarray-4629` | ❌ | ❌ no patch | 9 | 19 | 36,343 | 10,978 | 205.0 | 9 | 78% (gpt-oss-120b×7, gemini-3.5-flash-lite×2) | [json](results/earlier_benchmark/groq_openai-gpt-oss-120b_pydata__xarray-4629.json) · [validation](results/earlier_benchmark/validation/groq_openai-gpt-oss-120b_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_10-27-19/pydata__xarray-4629/stdout.log) |
| `gemini-3.5-flash-lite` | Google Gemini | `sympy__sympy-13480` | ✅ | ✅ RESOLVED_FULL | 16 | 16 | 122,680 | 1,224 | 22.7 | 0 | 100% (gemini-3.5-flash-lite×16) | [json](results/earlier_benchmark/gemini_gemini-3.5-flash-lite_sympy__sympy-13480.json) · [validation](results/earlier_benchmark/validation/gemini_gemini-3.5-flash-lite_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_10-08-23/sympy__sympy-13480/stdout.log) |
| `gemini-3.5-flash-lite` | Google Gemini | `sympy__sympy-14711` | ❌ | ❌ no patch | 29 | 30 | 313,279 | 3,916 | 52.2 | 1 | 100% (gemini-3.5-flash-lite×29) | [json](results/earlier_benchmark/gemini_gemini-3.5-flash-lite_sympy__sympy-14711.json) · [validation](results/earlier_benchmark/validation/gemini_gemini-3.5-flash-lite_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_10-07-48/sympy__sympy-14711/stdout.log) |
| `gemini-3.5-flash-lite` | Google Gemini | `pydata__xarray-4629` | ✅ | ✅ RESOLVED_FULL | 19 | 19 | 237,279 | 1,280 | 37.4 | 0 | 100% (gemini-3.5-flash-lite×19) | [json](results/earlier_benchmark/gemini_gemini-3.5-flash-lite_pydata__xarray-4629.json) · [validation](results/earlier_benchmark/validation/gemini_gemini-3.5-flash-lite_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_10-06-45/pydata__xarray-4629/stdout.log) |
| `gemini-3.5-flash` | Google Gemini | `sympy__sympy-13480` | ❌ | ❌ no patch | 5 | 6 | 6,771 | 40,845 | 157.7 | 0 | 100% (gemini-3.5-flash×5) | [json](results/earlier_benchmark/gemini_gemini-3.5-flash_sympy__sympy-13480.json) · [validation](results/earlier_benchmark/validation/gemini_gemini-3.5-flash_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_10-19-35/sympy__sympy-13480/stdout.log) |
| `gemini-3.5-flash` | Google Gemini | `sympy__sympy-14711` | ❌ | ❌ no patch | 4 | 5 | 6,080 | 26,382 | 236.0 | 0 | 100% (gemini-3.5-flash×4) | [json](results/earlier_benchmark/gemini_gemini-3.5-flash_sympy__sympy-14711.json) · [validation](results/earlier_benchmark/validation/gemini_gemini-3.5-flash_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_10-16-46/sympy__sympy-14711/stdout.log) |
| `gemini-3.5-flash` | Google Gemini | `pydata__xarray-4629` | ❌ | ❌ no patch | 1 | 2 | 3,709 | 52,869 | 243.7 | 0 | 100% (gemini-3.5-flash×1) | [json](results/earlier_benchmark/gemini_gemini-3.5-flash_pydata__xarray-4629.json) · [validation](results/earlier_benchmark/validation/gemini_gemini-3.5-flash_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_10-12-38/pydata__xarray-4629/stdout.log) |
| `gemini-3.1-flash-lite` | Google Gemini | `sympy__sympy-13480` | ❌ | ❌ no patch | 30 | 30 | 54,405 | 512 | 667.1 | 0 | 100% (gemini-3.1-flash-lite×30) | [json](results/earlier_benchmark/gemini_gemini-3.1-flash-lite_sympy__sympy-13480.json) · [validation](results/earlier_benchmark/validation/gemini_gemini-3.1-flash-lite_sympy__sympy-13480.txt) · [log](evaluations/swebench/2026-12-09_11-15-12/sympy__sympy-13480/stdout.log) |
| `gemini-3.1-flash-lite` | Google Gemini | `sympy__sympy-14711` | ❌ | ❌ no patch | 23 | 24 | 42,204 | 65,714 | 846.3 | 0 | 100% (gemini-3.1-flash-lite×23) | [json](results/earlier_benchmark/gemini_gemini-3.1-flash-lite_sympy__sympy-14711.json) · [validation](results/earlier_benchmark/validation/gemini_gemini-3.1-flash-lite_sympy__sympy-14711.txt) · [log](evaluations/swebench/2026-12-09_11-03-54/sympy__sympy-14711/stdout.log) |
| `gemini-3.1-flash-lite` | Google Gemini | `pydata__xarray-4629` | ❌ | ❌ no patch | 30 | 30 | 79,545 | 54 | 442.4 | 0 | 100% (gemini-3.1-flash-lite×30) | [json](results/earlier_benchmark/gemini_gemini-3.1-flash-lite_pydata__xarray-4629.json) · [validation](results/earlier_benchmark/validation/gemini_gemini-3.1-flash-lite_pydata__xarray-4629.txt) · [log](evaluations/swebench/2026-12-09_11-22-46/pydata__xarray-4629/stdout.log) |

**Per-task resolution, verified, across the 24 scored runs:**

| Task | Resolved | Notes |
| :--- | :-: | :--- |
| `sympy__sympy-13480` (easy) | 6/8 | Every model that produced code solved it. Only `gemini-3.5-flash` and `gemini-3.1-flash-lite` failed (integration problems). |
| `pydata__xarray-4629` (localised, other repo) | 4/8 | Nemotron-Ultra had a correct fix but never submitted it. |
| `sympy__sympy-14711` (semantic, large file) | 2/8 | Both solves came from Qwen-dominated fallback trajectories. Every primary model failed here. |

**Discarded artefacts** (kept for transparency): [`results/invalid_run_mcp_docker_host/`](results/earlier_benchmark/invalid_run_mcp_docker_host/), the first launch, in which the tool server could not reach Podman ([F1](#f1)). The matching agent log is `evaluations/swebench/2026-12-09_10-04-40/pydata__xarray-4629/`.

---

## B4. Provider Reliability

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

## B5. Behaviour & Resilience Analysis

### B5.1 Quality of the generated patches

* **Minimal and canonical (best):** `qwen3.8-27b` produced the one-line canonical fixes. It changed `cotm` → `cothm` in `hyperbolic.py`, and `return variable_attrs[0]` → `return dict(variable_attrs[0])` in `merge.py`, with a 13-line diff and no unrelated changes. On 14711, Qwen (in the two fallback trajectories) restored the commented-out `if other == 0: return self` in `Vector.__add__`, which is the upstream fix. Gemini Flash-Lite, as the next hop, then submitted it.
* **Correct but with test additions:** `gemini-3.5-flash-lite` fixed the bug *and* added a regression test (`test_merge_attrs_override_copy`, and new asserts in `test_hyperbolic.py`). That is good engineering practice, and the extra test does not break PASS_TO_PASS.
* **Invalid / hallucinated diffs:** `gpt-oss-120b` often *wrote* a unified diff in prose (`--- a/… +++ b/… @@` with no line numbers) instead of calling `edit_file`. On 14711 it then passed that handcrafted diff to `final_answer`, which gave `success: true` and `RESOLVED_NO`. On 13480 the submitted "patch" still contained the tool wrapper text (`Exit code: 0\nSTDOUT: diff --git …`), because it passed the `run_command` result rather than `get_patch()`. The moulinette's patch application tolerated the prefix.
* **Fixed but never submitted:** Nemotron-Ultra edited `merge.py` correctly at step 21 on xarray and confirmed it with its own reproducer and `pytest`. It then used every remaining iteration on re-tests and `git stash` / `stash pop`, and never called `final_answer`. In the `qwen` 14711 run, Qwen applied the right fix at step 11. Nemotron-Ultra then took over through fallback, spent 17 steps re-verifying, and the run ended at 30 iterations with no submission.

### B5.2 Adherence to the tool / code format

The agent expects plain-text ReAct with fenced ```` ```python ```` blocks that call the Python tool functions. `extract_code()` treats any response without a code block as raw code and adds a formatting warning.

| Model | Formatting warnings (steps without a code block) | Observed behaviour |
| :--- | :-: | :--- |
| `qwen3.8-27b` | 0 | Perfect adherence. One tool call per turn, always `print`s the result. |
| `nemotron-3-ultra` | 0 (but 12 Python `SyntaxError`s, 7 on xarray) | Correct format, but it repeatedly built shell heredocs and nested quotes inside `run_command('…')` strings, which broke Python parsing. It once tried `import xarray` inside the sandbox (`SecurityError: Unauthorized import`). |
| `gemini-3.5-flash-lite` | 6 / 64 | Mostly compliant. It occasionally narrated without code and often duplicated `print(content)`. It got confused by `search_code`'s `file_pattern` semantics (`search_code('__', 'sympy/…/vector.py')` → "No matches"), which wasted about 5 steps on 14711. |
| `gpt-oss-120b` | 38 / 44 | Emits Harmony-style native tool calls. Groq rejects these (`400 Tool choice is none, but model called a tool`) or returns empty content. Otherwise it writes diffs as prose. |
| `gemini-3.5-flash` | 10 / 10 | Returned **empty content**. All tokens went to hidden reasoning (40k–53k per call), so the cumulative 10k output budget was exceeded at step 1–5. |
| `gemini-3.1-flash-lite` | 83 / 83 | Every response was empty. We replayed the agent's first request directly against the API and got `finish_reason: "function_call_filter: MALFORMED_FUNCTION_CALL"` with 0 completion tokens, both with and without the agent's `stop` list. The model reads the "Available functions" manual as a tool schema and tries a native call that the endpoint filters out. |

### B5.3 Quota / rate-limit management (key rotation & fallback)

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

### B5.4 Limitations observed in each free tier

| Provider | Limits hit | Practical impact on this agent |
| :--- | :--- | :--- |
| **OpenRouter `:free`** | `free-models-per-day` (account-wide daily request cap; the error suggests buying 10 credits to unlock 1,000/day). Upstream per-model throttling (`gemma-4-31b-it:free` "temporarily rate-limited upstream"). | The cap was reached after only **97 successful agent requests** (plus 3 smoke-test calls) across both keys, about 8 minutes into the benchmark. That is consistent with a small fixed daily allowance per key. After that, every `:free` model on the account was unusable for the rest of the day. One SWE-bench run costs 20–30 requests, so the free tier covers only a handful of runs per day. |
| **Groq free tier** | Per-minute token limit (TPM) that also caps the *size of a single request*: `Limit 7000` for `qwen3.8-27b` and `Limit 8000` for `gpt-oss-120b`. | The agent re-sends the full history every step, so prompts outgrow 7k tokens after about 10–12 steps on file-heavy tasks (14711). From then on Qwen cannot be called at all. This explains Qwen's 58 % own-step share and its failure on 14711 as primary. |
| **Google Gemini (AI Studio)** | Occasional 429s (one observed). No daily cap was reached in 204 successful agent requests plus the probes. | The most generous tier. The limits here are *model behaviour on the OpenAI-compatible endpoint*: hidden-reasoning token burn (`3.5-flash`), native function-call filtering (`3.1-flash-lite`), and very large per-step latency variance (up to 189 s). |

### B5.5 Token-budget dynamics

Input tokens grow quadratically with the number of steps, because the whole conversation is re-sent each step. `gemini-3.5-flash-lite` reached 313k cumulative input tokens in 29 steps on 14711, and `nemotron-3-ultra` reached 301k in 21 steps after reading `vector.py` in 100-line chunks. Both runs ended on `TokenBudgetExceeded`, and **both overshot the 300k limit**, because the check happens *before* the call but counts only the tokens already spent ([F3](#f3)). The output budget is enforced only after the response arrives and no `max_tokens` is sent, so `gemini-3.5-flash` reached 52,869 output tokens on a 10,000 budget in a single call.

### B5.6 Container lifecycle (`docker ps -a` checks)

* `docker ps -a` was captured after every run ([`results/logs/_docker_ps.log`](results/earlier_benchmark/logs/_docker_ps.log)). Every agent stdout log contains `Container … successfully deleted` (24/24 scored runs). After all streams and validations finished, `docker ps -a` was **empty**.
* The SIGTERM path also worked. The three processes we stopped during the discarded first launch, and the 1000 s timeout of Super-VL attempt 1, all removed their containers.
* Each removal takes about 10 s. The container's PID 1 is `sleep infinity`, which ignores SIGTERM, so Podman waits for its stop timeout and then sends SIGKILL (`StopSignal SIGTERM failed to stop container … resorting to SIGKILL`).

---

## B6. Intermediary Metrics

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

## B7. Ablation study

### B7.1 Agent change: budget, termination and retry fixes (v0 → v4)

This is a real before/after on the agent code, as the subject requires: **same model, same tasks, same provider, same day**, run through the moulinette's own `quickstart.sh` (dump → `run-agent` with the 900 s / 120 s hard kill → `validate`).

* **Model:** `gemini-3.5-flash-lite` on Google Gemini only. The OpenRouter and Groq key variables were exported empty, so no fallback could change the model under test.
* **Tasks:** the same 3 SWE-bench instances as above, **2 runs each**, plus **5 MBPP tasks** (`--seed 1..5`).
* **v0:** `main` at `9c98fd4`, unmodified (worktree `../agent_smith_base`).
* **v4:** the same commit plus the changes below (developed in a separate worktree, now merged into `main`). Full diff: [`results/ablation_v0_v4/v4_changes.diff`](results/ablation_v0_v4/v4_changes.diff). It adds 7 unit tests in `tests/test_orchestrator_limits.py`; the suite is at 165 passed, with flake8 and mypy clean.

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
| v0 (main) | before | ✅ | 5 | 5,353 | 939 | 21 | 0 | no | — | [json](results/ablation_v0_v4/before/mbpp_seed1/mbpp_solution.json) |
| v0 (main) | before | ✅ | 4 | 3,092 | 207 | 20 | 0 | no | — | [json](results/ablation_v0_v4/before/mbpp_seed2/mbpp_solution.json) |
| v0 (main) | before | ❌ | 8 | 6,072 | 173 | 11 | 0 | no | Input budget exceeded (after the fact) | [json](results/ablation_v0_v4/before/mbpp_seed3/mbpp_solution.json) |
| v0 (main) | before | ✅ | 5 | 3,795 | 273 | 7 | 0 | no | — | [json](results/ablation_v0_v4/before/mbpp_seed4/mbpp_solution.json) |
| v0 (main) | before | ✅ | 5 | 4,871 | 445 | 10 | 0 | no | — | [json](results/ablation_v0_v4/before/mbpp_seed5/mbpp_solution.json) |
| v0 (main) | before | ✅ | 22 | 224,617 | 1,684 | 59 | 1 | yes | — | [json](results/ablation_v0_v4/before/swebench_pydata__xarray-4629_run1/swebench_solution.json) |
| v0 (main) | before | ✅ | 25 | 208,906 | 1,477 | 77 | 0 | yes | — | [json](results/ablation_v0_v4/before/swebench_pydata__xarray-4629_run2/swebench_solution.json) |
| v0 (main) | before | ✅ | 6 | 43,549 | 161 | 20 | 0 | yes | — | [json](results/ablation_v0_v4/before/swebench_sympy__sympy-13480_run1/swebench_solution.json) |
| v0 (main) | before | ✅ | 20 | 236,738 | 1,565 | 83 | 1 | yes | — | [json](results/ablation_v0_v4/before/swebench_sympy__sympy-13480_run2/swebench_solution.json) |
| v0 (main) | before | ❌ | 28 | 305,894 | 3,695 | 75 | 1 | no | Input budget exceeded (after the fact) | [json](results/ablation_v0_v4/before/swebench_sympy__sympy-14711_run1/swebench_solution.json) |
| v0 (main) | before | ❌ | 22 | 325,373 | 4,829 | 62 | 1 | no | Input budget exceeded (after the fact) | [json](results/ablation_v0_v4/before/swebench_sympy__sympy-14711_run2/swebench_solution.json) |
| v4 | after | ✅ | 2 | 1,315 | 132 | 4 | 0 | no | — | [json](results/ablation_v0_v4/after/mbpp_seed1/mbpp_solution.json) |
| v4 | after | ✅ | 2 | 1,298 | 169 | 5 | 0 | no | — | [json](results/ablation_v0_v4/after/mbpp_seed2/mbpp_solution.json) |
| v4 | after | ✅ | 6 | 5,267 | 246 | 14 | 2 | no | — | [json](results/ablation_v0_v4/after/mbpp_seed3/mbpp_solution.json) |
| v4 | after | ✅ | 4 | 2,995 | 191 | 4 | 0 | no | — | [json](results/ablation_v0_v4/after/mbpp_seed4/mbpp_solution.json) |
| v4 | after | ❌ | 0 | 0 | 0 | 13 | 0 | no | Gemini 503 on all 4 attempts | [json](results/ablation_v0_v4/after/mbpp_seed5/mbpp_solution.json) |
| v4 | after | ✅ | 9 | 33,052 | 199 | 215 | 4 | yes | — | [json](results/ablation_v0_v4/after/swebench_pydata__xarray-4629_run1/swebench_solution.json) |
| v4 | after | ✅ | 22 | 183,206 | 988 | 49 | 2 | yes | — | [json](results/ablation_v0_v4/after/swebench_pydata__xarray-4629_run2/swebench_solution.json) |
| v4 | after | ✅ | 6 | 15,621 | 450 | 24 | 3 | yes | — | [json](results/ablation_v0_v4/after/swebench_sympy__sympy-13480_run1/swebench_solution.json) |
| v4 | after | ✅ | 7 | 17,136 | 273 | 12 | 0 | yes | — | [json](results/ablation_v0_v4/after/swebench_sympy__sympy-13480_run2/swebench_solution.json) |
| v4 | after | ❌ | 30 | 262,997 | 2,592 | 108 | 2 | no | Iteration limit | [json](results/ablation_v0_v4/after/swebench_sympy__sympy-14711_run1/swebench_solution.json) |
| v4 | after | ❌ | 26 | 279,672 | 3,174 | 57 | 1 | no | Stopped before exceeding input budget | [json](results/ablation_v0_v4/after/swebench_sympy__sympy-14711_run2/swebench_solution.json) |
| v4 + backoff | after_backoff | ✅ | 5 | 4,268 | 674 | 6 | 0 | no | — | [json](results/ablation_v0_v4/after_backoff/mbpp_seed1/mbpp_solution.json) |
| v4 + backoff | after_backoff | ✅ | 4 | 3,237 | 226 | 9 | 0 | no | — | [json](results/ablation_v0_v4/after_backoff/mbpp_seed2/mbpp_solution.json) |
| v4 + backoff | after_backoff | ✅ | 5 | 4,105 | 207 | 19 | 1 | no | — | [json](results/ablation_v0_v4/after_backoff/mbpp_seed3/mbpp_solution.json) |
| v4 + backoff | after_backoff | ✅ | 4 | 2,907 | 213 | 5 | 0 | no | — | [json](results/ablation_v0_v4/after_backoff/mbpp_seed4/mbpp_solution.json) |
| v4 + backoff | after_backoff | ✅ | 5 | 4,240 | 302 | 7 | 0 | no | — | [json](results/ablation_v0_v4/after_backoff/mbpp_seed5/mbpp_solution.json) |

**Summary**

| Metric | v0 (`main`) | v4 |
| :--- | :-: | :-: |
| MBPP pass | 4/5 | 4/5 first run (one Gemini 503 outage), **5/5** with the longer back-off |
| SWE-bench pass | 4/6 | 4/6 |
| Runs that broke a hard limit | **3** (MBPP seed 3: 6,072 / 6,000; 14711: 305,894 and 325,373 / 300,000) | **0** |
| Avg iterations, solved SWE runs | 18.3 | 11.0 |
| Avg input tokens, solved SWE runs | 178,453 | 62,254 |
| `solution.json` written when killed by the moulinette | No (`os._exit()`) | Yes |

**Forced-kill test.** We ran the v4 agent on `sympy__sympy-14711` with `moulinette_eval run-agent 20 …`, so the moulinette sent SIGTERM at 20 s ([log](results/ablation_v0_v4/sigterm_test/run_killed.log)). The agent received **two** SIGTERMs: one from the process-group kill and one forwarded by `uv run`. It still wrote [`solution.json`](results/ablation_v0_v4/sigterm_test/solution.json) (12 iterations, `error: "Terminated: signal 15"`) and removed its container, within about 3 s. That is well inside the 10 s the moulinette allows before SIGKILL. A first v4 draft that called `os._exit()` on the second signal lost the JSON; this is why repeated signals are now ignored.

**Reading the results**

* **v4 removes every limit violation.** In v0, all 3 failures came from the input budget being checked after the fact. In v4 the agent stops before crossing it, so a run is either solved or fails on the task, never on the metrics.
* **14711 is a model limitation, not an agent one.** In all 4 runs, v0 and v4, `gemini-3.5-flash-lite` explored `vector.py` but never edited a file, so there was no diff to collect. In §B3 the only solves of 14711 came from trajectories dominated by `qwen/qwen3.8-27b`.
* **The token drop on solved tasks fits changes 1, 2 and 7, but the sample is small.** With 2 runs per task, `flash-lite` varies a lot between runs: v0 13480 took 6 iterations in one run and 20 in the other. Treat the averages as indicative.
* **Change 6 caused a regression, and the follow-up fixed it.** Turning off the SDK's hidden retries left only 4 short-spaced attempts. In the first v4 MBPP batch, a Gemini 503 outage used them all up in 13 s (seed 5). With the 2/4/8/16 s back-off the rerun passed 5/5, but the 503 did not recur, so the rerun shows no regression rather than proving the back-off survives an outage.
* **New observation:** `gemini-3.5-flash-lite` also returns empty content with `finish_reason: function_call_filter: MALFORMED_FUNCTION_CALL` from time to time, the same failure as [F7](#f7) for `gemini-3.1-flash-lite`. It caused the two empty replies at the start of v0 MBPP seed 3.

### B7.2 Natural experiment: fallback order (no code change)

The run did produce a **natural before/after on the resilience configuration**, with the model and tasks held constant: `qwen/qwen3.8-27b` on the same 3 tasks.

| Configuration | 13480 | xarray-4629 | 14711 | Avg retries / run | Avg agent time (s) |
| :--- | :-: | :-: | :-: | :-: | :-: |
| Qwen as **primary** (Groq first, fallback → OpenRouter Nemotron-Ultra → Gemini) | ✅ 6 it | ✅ 7 it | ❌ (fallback to Nemotron lost the fix) | 18.3 | 261 |
| Qwen as **fallback** behind an exhausted OpenRouter (Groq second, Gemini third), Gemma row | ✅ 6 it | ✅ 7 it | ✅ 23 it | 26.7 | 195 |

On the easy tasks the trajectories are practically identical: the same edits, the same number of iterations, and input tokens within 1 %. Only latency differs, because of the retry overhead. On 14711 the outcome depended on **which model received the overflow** when Groq's TPM cap was hit. Gemini Flash-Lite as the next hop submitted promptly. Nemotron-Ultra as the next hop over-verified until the iteration limit. **Fallback order matters as much as model choice.**

---

## B8. Findings (defects observed in the benchmark code)

These findings describe the code as it was during the benchmark (`9c98fd4`). The line numbers refer to that commit. Their status in the final code:

| Finding | Status in the final code |
| :--- | :--- |
| [F1](#f1) MCP server does not inherit `DOCKER_HOST` | **Fixed.** `mcp_client.server_environment()` forwards `TESTBED_PATH`, `SWE_CONTAINER`, `SWE_BENCH_TEST_CMD`, `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_CONFIG` and `CONTAINER_HOST` (never API keys). |
| [F2](#f2) `success` is not "resolved" | **Partly.** A killed or exhausted run now keeps the `git diff` left in the container. `success` still means "`final_answer` was called"; correctness is decided by the moulinette. |
| [F3](#f3) Token budgets checked after the fact | **Fixed** (§B7.1, changes 1–2). |
| [F4](#f4) Silent model change on fallback | **Partly.** Each step logs the model that answered (`StepMetrics.model_name`); there is no run-level summary. |
| [F5](#f5) A killed run loses its trace | **Fixed** (§B7.1, changes 3, 4, 6 and 8). A `kill -9` also no longer leaves a container: a watchdog process removes it. |
| [F6](#f6) Retrying errors that cannot succeed | **Fixed** (§B7.1, change 5). |
| [F7](#f7) Empty or filtered completions | **Open.** Mitigated by the provider order chosen in §B9. |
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

## B9. Conclusions of the earlier benchmark

**Best overall balance for this agent on free tiers: `qwen/qwen3.8-27b` on Groq, with `gemini-3.5-flash-lite` as the next hop in the fallback chain.**

* **Precision:** Qwen was 8/8 verified-resolved on the trajectories it dominated, including the hardest task twice. It produces minimal, canonical patches and follows the tool format perfectly.
* **Efficiency:** It uses about 10–20k input tokens and under 1k output tokens per solved task, roughly 10× less input than Gemini Flash-Lite or Nemotron-Ultra on the same tasks.
* **Stability:** Groq answered every request that fit under the per-request TPM limit. The one weakness is that limit (about 7k tokens), which long trajectories eventually exceed. Gemini 3.5 Flash-Lite is the ideal overflow target: about 1.2 s per call, the most generous free quota, and good format adherence. It is also the best choice when wall-clock time matters most (22–37 s per solved task).

The final provider order and its rationale are in [§B7.1](#71-final-pipeline-why-gemini-flash-lite-is-first).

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
5. Trim or summarise old observations so Groq's TPM limit and the 300k input budget are reached later ([§B5.5](#b55-token-budget-dynamics)).
