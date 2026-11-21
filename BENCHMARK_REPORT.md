# Agent Smith — SWE-bench Model Benchmark Report

## 1. Setup
* **Providers & Free Tiers:** Describe the free-tier providers used (at least 2 providers; keeping more than 2 is helpful to avoid daily quota exhaustion) and how multi-token/API keys were loaded from environment variables / `.env` without hardcoding keys[cite: 25, 29].
  * Provider A: `<e.g., OpenRouter / Groq / Gemini / Together / etc.>`
  * Provider B: `<e.g., OpenRouter / Groq / Gemini / Together / etc.>`
* **Models Evaluated (≥ 5):**
  1. `<model_1>` (`<provider>`)
  2. `<model_2>` (`<provider>`)
  3. `<model_3>` (`<provider>`)
  4. `<model_4>` (`<provider>`)
  5. `<model_5>` (`<provider>`)
* **SWE-bench Tasks Selected (≥ 3):** List the `instance_id`s evaluated (for instance, `sympy__sympy-14711`, `sympy__sympy-13480`, `pydata__xarray-4629`, or your chosen tasks) and explain **why** they were selected (difficulty, repository variety, bug type, etc.)[cite: 21, 25].
* **Limits & Environment:** Note that runs respected SWE-bench limits (max 30 iterations, 300,000 input tokens, 10,000 output tokens, 900s timeout) and where the backing `solution.json` files are stored in the repository[cite: 26, 28].

---

## 2. Results Table
Include one row per **model × task** combination, backed by the corresponding `solution.json` files[cite: 25, 26].

| Model | Provider | Task (`instance_id`) | Pass/Fail | Iterations | Input Tokens | Output Tokens | Wall-Clock Time (s) | Solution JSON |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| `<model_1>` | `<prov_a>` | `<task_1>` | Pass/Fail | `0` | `0` | `0` | `0.0` | `path/to/sol.json` |
| `<model_1>` | `<prov_a>` | `<task_2>` | Pass/Fail | `0` | `0` | `0` | `0.0` | `path/to/sol.json` |
| `<model_1>` | `<prov_a>` | `<task_3>` | Pass/Fail | `0` | `0` | `0` | `0.0` | `path/to/sol.json` |
| `<model_2>` | `<prov_a>` | `<task_1>` | Pass/Fail | `0` | `0` | `0` | `0.0` | `path/to/sol.json` |
| ... | ... | ... | ... | ... | ... | ... | ... | ... |

---

## 3. Provider Reliability
For each model/provider combination, report response latency, retries, and availability observed across the benchmark runs:

| Model / Provider | Avg. Response Time per Request (ms) | Total Retries (429 / Timeout / Errors) | Availability / Quota Notes |
| :--- | :---: | :---: | :--- |
| `<model_1>` (`<prov_a>`) | `0.0` | `0` | `<e.g., 100% available / hit rate limit on step N>` |
| `<model_2>` (`<prov_a>`) | `0.0` | `0` | `<notes>` |
| `<model_3>` (`<prov_b>`) | `0.0` | `0` | `<notes>` |
| ... | ... | ... | ... |

---

## 4. Intermediary Metrics
Include at least **two** of the three metrics defined in the specification by inspecting your `solution.json` traces:

1. **Exploration efficiency:** Step at which the agent first reads/edits a file present in the final patch[cite: 26].
2. **Partial progress:** Step at which test failures first decrease compared to baseline[cite: 26].
3. **Submission discipline:** Iterations between "tests first pass" and `final_answer` (`0` is ideal)[cite: 26].

| Model | Task (`instance_id`) | First Read/Edit of Patched File (Step) | Iterations Between First Passing Tests & `final_answer` | Observations |
| :--- | :--- | :---: | :---: | :--- |
| `<model_1>` | `<task_1>` | `Step X` | `Y` | `<brief qualitative note>` |
| `<model_2>` | `<task_1>` | `Step X` | `Y` | `<brief qualitative note>` |
| ... | ... | ... | ... | ... |

---

## 5. Ablation Study
Document at least one **before/after** comparison of a concrete change to the agent (for example: system prompt / tool examples, parameters, or tool set) on the **same tasks** with the **same model**[cite: 21, 26]:

* **Change Tested:** `<e.g., Updated system prompt examples to pass start_line/end_line to read_file and old_str/new_str to edit_file, and prevented system_prompt accumulation>`[cite: 23].
* **Model & Tasks Held Constant:** `<model_name>` across `<task_1, task_2, task_3>`[cite: 26].
* **Before vs. After Summary:** Compare pass rate, average iterations, token usage, and common failure modes (such as malformed tool calls or wasted exploration steps)[cite: 12, 26].

---

## 6. Conclusions
* **Selected Model(s) for Final Pipeline:** Which model(s) you chose and why, grounded in pass rate, token/iteration efficiency, and provider reliability[cite: 25, 26].
* **Disregarded Model(s):** Which model(s) you ruled out and why (e.g., high token consumption, excessive retries/rate limits, reasoning-token budget pressure, or poor patch quality)[cite: 25, 26].