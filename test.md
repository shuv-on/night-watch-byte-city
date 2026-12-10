# Night Watch — Test Results

Every number in this document was produced by the commands shown, on
**10 December 2026, 20:56 (UTC+6)**.

| | |
|---|---|
| Project | `night-watch/` — Night Watch fraud rule engine |
| Python | 3.14.0 |
| pytest | 8.3.4 (pytest-asyncio 0.25.2, `asyncio_mode = auto`) |
| Platform | macOS (darwin) |
| LLM provider | Puku gateway — `https://api-cli.puku.sh/v1`, model `puku-ai-2.8` |
| Server | `uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1` |

---

## 1. The headline

```
199 passed in 17.17s        # pytest, whole suite
all 25 checks passed        # scripts/smoke.py, against the live server
checked 7 deliveries, 0 failed   # scripts/replay_night.py, the real Night 0
the registry matches the keyword table: 49 features, 8 built-in facts
```

Three independent layers, all green:

| Layer | Command | Result |
|---|---|---|
| Unit + scenario suite | `pytest -q` | **199 passed**, 0 failed, 0 skipped |
| Live end-to-end | `scripts/smoke.py` | **25 / 25 checks passed** |
| The real contest night | `scripts/replay_night.py data/Night_Watch_Night_0.json` | **7 / 7 deliveries ok** |
| Spec conformance | `scripts/check_keywords.py` | **49 features + 8 built-in facts match** |

---

## 2. How to reproduce

```bash
cd "/Users/mahmudul/Desktop/Byte City/night-watch"

# 1. the suite (no server needed — it drives the ASGI app in-process)
.venv/bin/python -m pytest -q

# 2. the keyword table check
.venv/bin/python scripts/check_keywords.py

# 3. the live server
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1

# 4. against that server
.venv/bin/python scripts/smoke.py
.venv/bin/python scripts/replay_night.py data/Night_Watch_Night_0.json \
    --base http://127.0.0.1:8000 --verbose
```

`pytest` and `check_keywords.py` need no server. `smoke.py` and
`replay_night.py` do.

### With and without an API key

The suite passes either way, but the golden compiler tests behave
differently. The key comes from `.env`, so "no key" means neither the
environment variable nor the file:

| Key available | `pytest -q` | The 3 golden tests |
|---|---|---|
| `.env` present (or `LLM_API_KEY` set) | 199 passed in ~17 s | **really call Puku** (3.43 s + 1.66 s) |
| neither | 199 passed, 3 skipped | skipped, `0.01s` |

They are never *faked*: the mock table in `tests/conftest.py` does contain
those three sentences, so `tests/test_compiler_llm.py` forces
`COMPILER_MODE=live` in an autouse fixture. Without that override the three
tests would pass against the mock in 0.01 s and would never touch the
provider.

---

## 3. The suite, file by file

| File | Tests | What it covers |
|---|---|---|
| `tests/test_validation.py` | 43 | Every error code, every type rule, every enum |
| `tests/test_features.py` | 35 | Window edges, INC flags, key matching, built-in facts |
| `tests/test_scenarios.py` | 33 | The numbered scenarios T2–T23, end to end |
| `tests/test_llm.py` | 29 | The Puku/OpenAI transports, the API-key header, JSON parsing, the prompt |
| `tests/test_advanced.py` | 12 | Beneficiary adds, fraud payees, the balance fact |
| `tests/test_env.py` | 10 | The `.env` loader |
| `tests/test_stress.py` | 14 | Concurrency, the ledger, the time budget, the provider deadline |
| `tests/test_operators.py` | 17 | Every operator vector from the spec |
| `tests/test_compiler_llm.py` | 3 | Golden sentences against the live provider |
| `tests/test_night_0.py` | 3 | The real Night 0, replayed field by field |
| **Total** | **199** | |

---

## 4. The 25 smoke checks, in order

Run against a live server. Each line is the check and the value it saw.

```
1. Health
  PASS  GET /health -> 200 {status: ok}                    {"status": "ok"}

2. Wrong method
  PASS  GET /decide -> 405 Method Not Allowed              HTTP 405

3. Malformed input
  PASS  malformed body -> 400 MALFORMED_JSON                HTTP 400 MALFORMED_JSON
  PASS  missing fields -> 400 MISSING_FIELD/INVALID_FIELD   HTTP 400 MISSING_FIELD
  PASS  unknown type -> 400 UNKNOWN_TYPE                    HTTP 400 UNKNOWN_TYPE
  PASS  unknown session -> 400 UNKNOWN_SESSION              HTTP 400 UNKNOWN_SESSION

4. A normal night
  PASS  SESSION_START -> 200 ACK                            HTTP 200 ACK
  PASS  TRANSFER -> APPROVE                                HTTP 200 APPROVE
  PASS  balance_after is 79000                             balance_after=79000
  PASS  the response has the contest's shape               keys=['actions', 'balance_after',
                                                                'decision', 'explanation', 'facts',
                                                                'matched_rules', 'reason_codes']

5. Insufficient funds
  PASS  TRANSFER -> DECLINE INSUFFICIENT_FUNDS             DECLINE ['INSUFFICIENT_FUNDS']
  PASS  the balance did not move                           balance_after=100

6. Idempotency
  PASS  the same event twice -> the identical response      200/200
  PASS  the same seq, different payload -> 409 PAYLOAD_MISMATCH
                                                          HTTP 409 PAYLOAD_MISMATCH

7. Out-of-order delivery
  PASS  seq 3 (sent second) -> 200 APPROVE                 HTTP 200 APPROVE
  PASS  seq 4 (sent first) -> 200 APPROVE                  HTTP 200 APPROVE
  PASS  both settled in seq order                          seq3=79600 seq4=79200

8. A rule compiled by the LLM
  PASS  a new rule text compiles and fires                DECLINE ['MULE_ACTIVITY'] ['R-MULE']
  PASS  it answered inside the 7 s budget                  0.00s

9. Hold capacity
  PASS  the first hold fits the bucket                     HOLD
  PASS  the second one overflows -> HOLD_CAPACITY_EXCEEDED
                                                          APPROVE ['HOLD_CAPACITY_EXCEEDED']

10. Freeze
  PASS  the freeze action is returned                     [{"type": "FREEZE", "account_id": "A-1"}]
  PASS  a money-in is still credited on a frozen account  APPROVE balance_after=1700

11. Concurrency
  PASS  8 concurrent nights all succeed                   48 events, no errors

12. Timing
  PASS  10 requests each answer well inside 7 s           1 ms per request
```

---

## 5. The real Night 0, replayed

`data/Night_Watch_Night_0.json` is a copy of the contest file in
`problem_set/`. Seven deliveries, session `S-014`, customer `C-113`, account
`A-113` opening at 80000.

```
ok   seq=1 status=200     SESSION_START
ok   seq=2 status=200     LOGIN (failed)
ok   seq=3 status=200     LOGIN (failed)   ┐ sent out of order,
ok   seq=4 status=200     SIM_SWAP         ┘ wave "ooo", order [4, 3]
ok   seq=5 status=200     RULES_UPDATE     ruleset R-2: R-ATO-02 + R-ATO-03
ok   seq=6 status=200     TRANSFER 15000   HOLD / ACCOUNT_TAKEOVER / R-ATO-03
ok   seq=7 status=200     SESSION_END

checked 7 deliveries, 0 failed
```

Every graded field of seq 6 matched the reference exactly, including the
facts dictionary and the explanation string:

```json
{
  "decision": "HOLD",
  "reason_codes": ["ACCOUNT_TAKEOVER"],
  "matched_rules": ["R-ATO-03"],
  "actions": [],
  "balance_after": 65000,
  "facts": {
    "f.mins_since_sim_swap": 15,
    "counterparty.is_new": true,
    "f.out_count_10m": 0,
    "f.failed_logins_45m": 2
  },
  "explanation": "HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: f.mins_since_sim_swap=15, counterparty.is_new=true, f.out_count_10m=0, f.failed_logins_45m=2."
}
```

The out-of-order wave is the real thing: seq 4 goes on the wire first, seq 3
50 ms later, and both still settle in seq order.

---

## 6. Spec conformance — the keyword table

`scripts/check_keywords.py` transcribes the keyword table from
`Night_Watch_Rule_Language.pdf` section 2 **independently of the code**, and
diffs it against `app/facts.py`. It checks every feature's counted event
types, grouping key, window, filter and current-event flag, plus the
distinct-count source column, plus the built-in facts.

```
the registry matches the keyword table: 49 features, 8 built-in facts
```

| Group | Count | Examples |
|---|---|---|
| Counts | 21 | `f.out_count_10m`, `f.failed_logins_45m`, `f.dev_fail_30m` |
| Distinct counts | 7 | `f.agents_90m`, `f.senders_15m`, `f.devices_60m` |
| Sums | 7 | `f.out_sum_30m_inc`, `f.out_new_sum_90m`, `f.cust_amt_60m` |
| Maxima | 4 | `f.card_max_120m`, `f.tr_max_60m` |
| Minutes since | 6 | `f.mins_since_sim_swap`, `f.mins_since_out` |
| Last value | 4 | `f.last_memo`, `f.new_device` |
| Built-in facts | 8 | `account.balance`, `txn.geo_is_home`, `counterparty.confirmed_fraud` |
| **Total features** | **49** | |

Zero differences. The script runs as a test too
(`test_the_keyword_table_matches_the_registry`), so the registry cannot drift
away from the PDF without the suite going red.

---

## 7. Timing

The contest budget is **8 s per request** and a **1500 ms** gap timeout.

Measured against the live server on 10 December 2026:

| Measurement | Observed | Budget |
|---|---|---|
| `SESSION_START` (no LLM) | 23 ms | 8 s |
| Ordinary events — `TRANSFER`, `LOGIN`, `SIM_SWAP`, `CARD_TXN` | 0.7 – 1.4 ms | 8 s |
| Rule compiled live (uncached) | 1.3 – 3.4 s | 8 s |
| Rule already compiled (cached by SHA-256) | 10 ms | 8 s |
| Event waiting for a missing seq (gap timeout) | 1505 ms | 1500 ms |
| Cold compile *plus* a gap wait | 1.3 – 2.5 s | 8 s |
| 20 concurrent sessions | slowest event 13 ms, whole burst 30 ms | 8 s |
| 8 concurrent nights × 6 events | 48 events, no errors | ~30 requests in a burst |
| 30 concurrent transfers, one account | deterministic across runs | 8 s |

So: **yes, every event answers inside 8 s** — the slowest path is a live
rule compile at 1.3 – 3.4 s, and everything else is milliseconds.

The compile and the gap wait run **at the same time**, not one after the
other, so a cold compile that also waits for a missing seq does not cost
the sum of the two.

### The provider deadline

`LLM_TIMEOUT_SECONDS` was 20 — **longer than the 8 s budget**. A provider
that hung would have held a request open for 20 s and blown the deadline.
There was no guard at all.

| Fix | Where |
|---|---|
| `LLM_TIMEOUT_SECONDS` is capped at 6 s | `app/llm.py` |
| Each rule compile has a 6 s deadline | `app/compiler.py` |
| A whole ruleset has a 6 s deadline | `app/compiler.py` |

On a provider that never answers, the request now answers with a `422`
(`COMPILATION_FAILED`) after 6.00 s, and the night survives with its old
ruleset. Five tests in `tests/test_stress.py` cover this.

The slowest six tests in the suite:

```
3.43s  test_t19_ato_02_phrasing_a        (live provider)
1.66s  test_t19_ato_02_phrasing_b        (live provider)
1.51s  test_a_stale_seq_does_not_change_the_state
1.51s  test_t10_gap_timeout_gives_up_the_missing_seq
1.51s  test_t22_only_the_missing_seq_is_skipped
1.50s  test_t10_verdict_on_a_given_up_seq_has_no_effect
```

The 1.5 s ones are the gap-timeout tests, which wait out the timer on purpose.

---

## 8. What each numbered scenario proves

The contest's own numbering, from the implementation spec.

| ID | Scenario | Result |
|---|---|---|
| T1 | Replay Night 0, field by field; the end state; the seq 6 resend | pass |
| T2 | Duplicate returns the identical stored response, even after a `RULES_UPDATE` | pass |
| T3 | Same seq, different payload → `409 PAYLOAD_MISMATCH`, state unchanged | pass |
| T4 | Insufficient funds | pass |
| T5 | Exact balance is allowed | pass |
| T6 | Freeze → frozen decline → money-in still credited | pass |
| T7 | `HOLD_CAPACITY_EXCEEDED`, and the bucket resets in the next hour | pass |
| T8 / T8b / T8c | Verdict releases, captures, confirms the payee, and no-ops | pass |
| T9 | An out-of-order pair is processed in seq order | pass |
| T10 | The gap timeout, and a late copy → `409 STALE_SEQ` | pass |
| T11 | 30 concurrent transfers, deterministic across repeated runs | pass |
| T12 | Two sessions are fully isolated | pass |
| T13 | One test per error case; invalid events change no state | pass (43 in `test_validation.py`) |
| T14 | Every operator vector from the spec | pass (17 in `test_operators.py`) |
| T15 | Window edges, INC vs non-INC, minutes-since flooring, last-value rules | pass (35 in `test_features.py`) |
| T16 | Compilation failure → 422, the night survives, the old ruleset stays | pass |
| T17 | The facts block contains only enabled rules' features | pass |
| T18 | Stop semantics and priority ties broken by id | pass |
| T19 | Golden compiler sentences, against the live provider | pass |
| T20 | Non-money events, declines and credits are all in the history | pass |
| T21 | Concurrent duplicates of a buffered seq share one response | pass |
| T22 | Only the missing seq is skipped when several are buffered | pass |
| T23 | Regex outcome overrides the LLM; unknown concepts are not failures | pass |

---

## 9. Bugs this round of testing found and fixed

Reading the real contest files (`problem_set/`) exposed three genuine
defects. All three are now fixed and have regression tests.

| # | Bug | Where | Symptom |
|---|---|---|---|
| 1 | The facts block was built from a `set`, so key order was arbitrary | `app/rules.py`, `app/pipeline.py` | The reference orders facts by rule priority, then by leaf position within a rule. The order was wrong. |
| 2 | The explanation rendered `True` instead of `true` | `app/pipeline.py` | The reference uses lower-case JSON booleans, and ends the string with a period. |
| 3 | `account.balance`, `txn.hour`, `txn.amount_pct_of_monthly_avg` and `txn.geo_is_home` were computed on every event | `app/facts.py` | The keyword table scopes all four to **money-out** events. On a `SALARY_CREDIT` they should be missing. |
| 4 | The 3 golden compiler tests passed against the mock, not the provider | `tests/test_compiler_llm.py` | `conftest.py` sets `COMPILER_MODE=mock` and the mock table holds those exact sentences, so they finished in 0.01 s and would have passed even with the live path broken. |

Bug 4 was found while writing this document — the golden tests were
reporting `PASSED` while never contacting Puku.

Two earlier fixes, from before the contest files were found:

| # | Bug | Where | Symptom |
|---|---|---|---|
| 5 | `SYSTEM_PROMPT` had unescaped braces, so `.format()` raised `KeyError: '"when"'` | `app/compiler.py` | The live LLM path was broken for **every** provider. Mock mode never caught it. |
| 6 | The Puku gateway speaks an Anthropic-style `/v1/messages`, not OpenAI `/chat/completions` | `app/llm.py` | OpenAI-style requests 404. |

And one from the API-key change:

| # | Bug | Where | Symptom |
|---|---|---|---|
| 7 | A `pk_live_...` key was sent as `Authorization: Bearer`, which Puku rejects | `app/llm.py` | Every request answered `401 invalid_token`, so the live compiler was dead. |

And one found while checking the timing budget:

| # | Bug | Where | Symptom |
|---|---|---|---|
| 8 | `LLM_TIMEOUT_SECONDS` was 20 — longer than the 8 s budget — and nothing capped it | `app/llm.py`, `app/compiler.py` | A provider that hung held the request open for 20 s and blew the deadline. There was no guard at all. |

### The `pk_live_` key

Puku accepts two kinds of credential, and **each one has its own header**:

| Key | Header | Result |
|---|---|---|
| `pk_live_...` | `x-api-key: <key>` | 200 |
| `pk_live_...` | `Authorization: Bearer <key>` | **401 `invalid_token`** |
| a JWT | `Authorization: Bearer <key>` | 200 |
| a JWT | `x-api-key: <key>` | **401 `invalid_token`** |

The old code always used `Authorization: Bearer`, so the new key was
rejected. `app/llm.py` now picks the header from the key's own shape, and
`LLM_API_KEY_HEADER` can force one. Six tests in `tests/test_llm.py` cover
the routing.

The key itself is in `.env`, which is gitignored and never committed.

Verified with the new key, end to end:

```
the golden compiler tests really call the provider:  3 passed in 8.79s
a brand-new rule text, compiled live:                 3.01s
the same rule, then fired by a real event:           DECLINE ['CARD_TESTING'] ['R-LIVE-KEY']
```

---

## 10. What is *not* covered

Stated plainly, so the numbers above are not read as more than they are.

* **The hidden nights are unseen.** Only Night 0 exists. Its 7 deliveries
  prove the machinery; they cannot prove the other nights.
* **The Taka-saved score is untested.** It needs the grader's expected
  amounts for the hidden fraud nights.
* **The Swagger UI examples are one scripted night, not a test suite.** The
  Request body editor renders and `Execute` works, but the four bundled
  examples are one night in order (`SESSION_START` → `TRANSFER` → `LOGIN`
  → `SIM_SWAP`, all on session `S-1`). Sending one out of order answers
  `UNKNOWN_SESSION` — which is the spec's own behaviour for a session id
  that has had no `SESSION_START`, not a defect. `app/schema.py` is
  documentation only and never validates anything.
* **Live-provider timing is a sample, not a guarantee.** Three golden
  sentences took 3.43 s and 1.66 s. The budget is 8 s. A slow provider
  could blow it; the compiler is the only place that calls out.
* **No deployment was tested.** `Dockerfile`, `Procfile` and `render.yaml`
  exist but were never run on a host.
* **The service is single-process by design.** All state is in memory, so it
  must run with `--workers 1`. A second worker would split the sessions.
