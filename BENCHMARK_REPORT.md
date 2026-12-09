# Agent Smith — Model Benchmark Report

**Honest status:** the agent + sandbox + MCP + logging pipeline is validated
(`make test` = 158 passed; `make lint` clean; **moulinette `validate` PASSED on
a real MBPP task**; **SWE-bench runs end-to-end in Docker, cleans up containers,
logs `solution.json`, metrics VALID**). The full **V.7 matrix is NOT yet
produced** (see *Remaining for V.7*). No previously reported numbers are kept:
the earlier `evaluations/` runs were removed, so all rows below come from the
**actual runs listed in this report**. Nothing is fabricated.

---

## 1. Setup

* **Providers & Free Tiers:** keys loaded from `.env`, **no hardcoded secrets**;
  multi-token (comma-separated), token rotation + provider fallback
  (`rotate_key_or_provider`), `.env` gitignored.
  * OpenRouter (`https://openrouter.ai/api/v1`, `OPENROUTER_API_KEYS`,
    `is_free_tier=true`, no `expires_at`; **multi-key** incl. an added key).
    Free model `nvidia/nemotron-3-ultra-550b-a55b:free` (+ `openrouter/free`).
    `openrouter/auto` **not** free-tier (402). `free-models-per-day` **429**
    observed on some keys under load.
  * Groq (`https://api.groq.com/openai/v1`, `GROQ_API_KEYS`, multi-key).
    Known-good chat models incl. `qwen/qwen3.8-27b`, `openai/gpt-oss-20b`,
    `openai/gpt-oss-120b`. (`qwen3-32b`, `llama-3.3-70b-versatile` → 404.)
  * Google Gemini (`https://generativelanguage.googleapis.com/v1beta/openai/`,
    `GOOGLE_GEMINI_KEYS`, multi-key). **`gemini-2.0-flash` → 404**;
    known-good **`gemini-3.5-flash-lite`**. **Default model corrected in
    `agent_smith/orchestrator/config_api.py`.**
  * `OPENAI_API_KEYS` exists in `.env` but key is `insufficient_quota` (not
    free-tier) and provider is **not wired** in `get_providers_config`.
* **Env vars:** `OPENROUTER_API_KEYS`, `GROQ_API_KEYS`, `GOOGLE_GEMINI_KEYS`
  (read); `OPENAI_API_KEYS` (present, unused). Keys provided at eval via
  `--env-file`. `.env` not committed.
* **SWE-bench tasks used (smoke):** `sympy__sympy-14711`. (Full V.7 needs the
  same **≥3** tasks across **≥5** models; not yet run.)
* **Limits:** MBPP 10 it / 6000 in / 1500 out / 120s; SWE-bench 30 it / 300k in /
  10k out / 900s. Free-tier only. `max_iterations` configurable.
* **Moulinette:** external `moulinette.zip`, `moulinette_eval dump/run-agent/
  validate`, real Docker (`python:3.11-slim` MBPP; `swebench/sweb.eval...`
  SWE-bench image), container cleanup.

---

## 2. Results Table — actual runs performed

### MBPP (`task_id` 2, moulinette `validate mbpp`)

| Model | Provider | Task | Pass/Fail | Iter | In | Out | Time (s) | Solution JSON |
|---|---|---|:--:|--:|--:|--:|--:|---|
| `nvidia/nemotron-3-ultra-550b-a55b:free` | OpenRouter | 2 | Fail (input>6000 + 429 rotation) | 7 | 6983 | 1055 | 31.0 | `evaluations/mbpp/2026-12-02_21-44-27/2/solution.json` |
| `qwen/qwen3.8-27b` | Groq | 2 | Fail (output>1500, no valid step) | 0 | 549 | 2048 | 4.8 | `evaluations/mbpp/2026-12-02_21-45-18/2/solution.json` |
| `gemini-3.5-flash-lite` | Gemini | 2 | **Pass (correctness + metrics)** | 2 | 1387 | 158 | 2.3 | `evaluations/mbpp/2026-12-02_21-45-41/2/solution.json` |

### SWE-bench (`sympy__sympy-14711`, moulinette `validate swebench`)

| Model (requested) | Provider | Task | Pass/Fail | Iter | In | Out | Time (s) | Solution JSON |
|---|---|---|:--:|--:|--:|--:|--:|---|
| `gemini-3.5-flash-lite` (+OR/Groq fallback) | Gemini→OpenRouter→Groq | sympy__sympy-14711 | Fail (no git patch; **metrics valid**) | 30 | 268448 | 4312 | 219.0 | `evaluations/swebench/2026-12-02_21-51-40/sympy__sympy-14711/solution.json` |
| `qwen/qwen3.8-27b` (+fallback) | Groq→Gemini→OpenRouter | sympy__sympy-14711 | Fail (`All providers exhausted` 429; **metrics valid**) | 27 | 182446 | 2705 | 409.0 | `evaluations/swebench/2026-12-02_21-59-27/sympy__sympy-14711/solution.json` |

**Proof of pipeline (not a V.7 matrix):** one real **MBPP PASS**; SWE-bench
**Docker + tools + `get_patch` + `final_answer` + cleanup + `solution.json`
+ `task.json` + `stdout.log`/`stderr.log` + metrics validation** all work; SWE
correctness not yet achieved in these smoke runs. No hardcoded keys; no external
solution lookup. `solution.json` schema = `StepMetrics`/`SolutionOutput` (V.1.1).

---

## 3. Provider Reliability — observed in these runs

| Model / Provider | Notes observed |
|---|---|
| `gemini-3.5-flash-lite` (Gemini) | auth OK; 200; clean MBPP; fast; fallback target. **`gemini-2.0-flash` 404.** |
| `qwen/qwen3.8-27b` (Groq) | auth OK; 200 on simple calls; **reasoning output can exceed MBPP 1500**; mixed SWE. |
| `nvidia/nemotron-3-ultra-550b-a55b:free` (OpenRouter) | listed + 200 on fresh key; **`free-models-per-day` 429**; fallback. |
| OpenRouter `openrouter/auto` / payant `:free` | **402 / 404** — not free-tier. |
| OpenAI (`OPENAI_API_KEYS`) | auth OK; **429 insufficient_quota**; not wired; not free-tier. |

Retries/rate-limits/fallback are tracked in `StepMetrics.retries` +
`total_requests`. Avg response time / availability **per model for the full
matrix: TODO (not measured at scale).**

---

## 4. Intermediary Metrics

Required by V.7 (≥2 of): first read/edit step of patched file; step tests first
decrease vs baseline; iterations between tests-first-pass and `final_answer`.
**Not yet measured for the V.7 matrix** (smoke runs only). MBPP-pass run: patched
logic produced in 2 iterations. **TODO.**

---

## 5. Ablation Study

Previously claimed ablation referenced removed runs. **Not currently
reproducible.** Required: ≥1 before/after change (prompt / tools / parameters),
same model + same tasks. **TODO.** (Concrete already-applied change to use:
Gemini `gemini-2.0-flash` → `gemini-3.5-flash-lite`; re-run before/after.)

---

## 6. Conclusions

* **Usable now (free-tier, verified):** **Gemini `gemini-3.5-flash-lite`**
  (only model producing a clean MBPP PASS + valid SWE metrics here); **Groq
  `qwen/qwen3.8-27b`**; **OpenRouter `nvidia/nemotron-3-ultra-550b-a55b:free`**
  (needs fresh/quota-available key). **Gemini default fixed.**
* **Not usable for free runs now:** OpenRouter `free-models-per-day`-exhausted
  keys; `openrouter/auto`; paid `:free`/deprecated models; `gemini-2.0-flash`;
  OpenAI (`insufficient_quota` + not wired).
* **Selected for final pipeline:** Gemini `gemini-3.5-flash-lite` primary;
  Groq `qwen/qwen3.8-27b` + OpenRouter fallback; multi-key rotation. **Not
  final until V.7 matrix + ablation + SWE passes are produced.**

---

## Backing Evidence (present in repo)

* `evaluations/mbpp/2026-12-02_21-45-41/2/` — **MBPP PASS** (+ task/logs)
* `evaluations/mbpp/2026-12-02_21-44-27/2/`, `evaluations/mbpp/2026-12-02_21-45-18/2/`
* `evaluations/swebench/2026-12-02_21-51-40/sympy__sympy-14711/`
* `evaluations/swebench/2026-12-02_21-59-27/sympy__sympy-14711/`

Structure `task.json`, `solution.json`, `stdout.log`, `stderr.log` (VI.5).
`evaluations/` is **not** gitignored → `git add` backing `solution.json`s.
`cache/` scratch not required. No Docker images / model weights / secrets.

---

## Remaining for V.7 (to be submission-ready) — NOT yet done

1. Real **≥5 distinct models × ≥2 providers × same ≥3 SWE-bench tasks**,
   free-tier, within limits; **pass/fail + iterations + in/out tokens +
   wall-clock** per cell; backing `solution.json`s in repo.
2. **Provider reliability** per model/provider (avg time, retries, availability).
3. **≥2 intermediary metrics**.
4. **Ablation** before/after.
5. **Conclusions** from real data.
6. At least **1 real SWE-bench PASS** (and MBPP 4/5, SWE 2/3 at exam).
7. `git add` backing evidence; `make test` + `make lint` + `make clean`.

**Current `git` state:** socle clean; V.7 evidence still to be produced.
