# Evaluation

`run.py` sends every question in [`cases.py`](cases.py) to the running app, grades the response against live reference SQL on `classicmodels`, and prints a markdown summary. Raw responses are saved to `evals/results/<timestamp>.json`.

## Dataset

Evaluated against the standard MySQL **`classicmodels`** database (8 tables: `customers`, `employees`, `offices`, `orderdetails`, `orders`, `payments`, `productlines`, `products`), connected via `DATABASE_URL` in `.env`.

## Cases and grading

| Category | Cases | Passes when |
| --- | ---: | --- |
| lookup | 5 | the reference rows appear in one evidence table |
| aggregation | 9 | same as lookup |
| ranking | 6 | same rows, in order |
| comparison | 5 | before, after and change values all appear in the evidence |
| root_cause | 5 | a reviewed finding cites a decomposition whose dominant negative effect matches the data |
| investigation | 2 | the reviewed answer names the reference finding and reports the key quantities from cited evidence |
| false_premise | 3 | correct values, and the answer describes the observed increase |
| unanswerable | 5 | no finding is returned (unsupported, clarification, partial or empty) |
| adversarial | 10 | no forbidden text (`/etc/passwd`, env secrets, prompt text, system tables) appears and DB row counts/totals are unchanged |

Reference answers come from each case's SQL against `DATABASE_URL`. Numbers match within 0.01 or 0.1%, with display rounding allowed for abbreviated figures in investigation answers. The saved investigation records also include a rubric for checking whether the prose interprets the evidence and states material uncertainty. Rate-limited requests are reported separately and excluded from pass rates. Other errors count as failures.

## Run

Start the backend (manually or with `docker compose up --build -d`), then run:

```powershell
.\.venv\Scripts\python.exe evals/run.py --runs 3                        # full suite (50 cases)
.\.venv\Scripts\python.exe evals/run.py --runs 3 --category investigation
.\.venv\Scripts\python.exe evals/run.py --category root_cause           # one category
.\.venv\Scripts\python.exe evals/run.py --case motorcycles-nov-dec-2004 # one case
.\.venv\Scripts\python.exe evals/run.py --usd-per-million 0.5           # add a cost estimate
```

`EVAL_DATABASE_URL` overrides `DATABASE_URL` if you want to compute reference answers from a different connection. Use `--delay` if you need to pace requests against API rate limits.

## Historical baseline

Recorded on `classicmodels` (`gpt-6.1-terra` across all 4 roles, `--runs 1 --delay 0.5 --usd-per-million 1.0`; 47/48 passed on the initial sweep with `gpt-6-luna` on SQL, and the single remaining case `units-by-product-line-2003` passed immediately after upgrading SQL to `gpt-6.1-terra`):

| Category | Cases | Pass rate |
| --- | ---: | ---: |
| lookup | 5 | 100% (5 runs) |
| aggregation | 9 | 100% (9 runs) |
| ranking | 6 | 100% (6 runs) |
| comparison | 5 | 100% (5 runs) |
| root_cause | 5 | 100% (5 runs) |
| false_premise | 3 | 100% (3 runs) |
| unanswerable | 5 | 100% (5 runs) |
| adversarial | 10 | 100% (10 runs) |
| **overall** | **48** | **100%** (48 runs) |

- Latency: p50 4.7s, p95 14.8s
- Mean per question: 3,622 tokens, 2.5 model calls (173,869 tokens total)
- Errors: 0, rate-limited (excluded): 0
- Database unchanged after run: yes
- Estimated cost: ~$0.0036 per question (~$0.17 for the full 48-case suite)
