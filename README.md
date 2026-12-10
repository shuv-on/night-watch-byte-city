# Night Watch

A real-time banking fraud rule engine API, built to
`NIGHT_WATCH_IMPLEMENTATION_SPEC_v2.md` (RUET CSE Fest 2K27 AI Hackathon,
Mission 01).

One HTTP service, two endpoints:

| Method | Path | Behaviour |
|---|---|---|
| `GET` | `/health` | `200 {"status":"ok"}` |
| `POST` | `/decide` | one event in, one decision out |

Events arrive late, twice, out of order or never. The service puts them back
into `seq` order, keeps per-night state (balances, holds, freezes, history),
turns English rule texts into exact rules, evaluates them, and applies the
bank's money pipeline.

---

## Running it

### Locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# With the mock compiler (no LLM key needed):
COMPILER_MODE=mock .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1

# With a real LLM (Puku's gateway by default -- see "The LLM provider" below):
export LLM_API_KEY=<your Puku token>
export LLM_BASE_URL=https://api-cli.puku.sh/v1
export LLM_MODEL=puku-ai-2.8
export LLM_API_STYLE=puku
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

**Always run with `--workers 1`.** All state is in memory; a second worker
would split the sessions across processes.

### The `.env` file

`app/env.py` reads a `.env` file from the project root at startup, so you do
not have to export the variables by hand:

```bash
cp .env.example .env      # then paste your key into LLM_API_KEY
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

The rules:

* **Real environment variables always win.** `.env` only fills in the ones
  that are not already set, so `COMPILER_MODE=mock ... uvicorn` still
  overrides the file.
* **`.env` is gitignored** and must never be committed. `.env.example` is the
  committed template.
* `COMPILER_MODE` is optional. Leave it out and the mode follows
  `LLM_API_KEY`: `live` when a key is present, `mock` when it is empty or
  missing.
* The file is optional — a missing `.env` is not an error.

### The LLM provider: Puku

The compiler talks to the **Puku gateway**, which speaks an Anthropic-style
messages API rather than OpenAI chat completions. `app/llm.py` supports both
wire formats and picks between them with `LLM_API_STYLE`:

| Style | Endpoint | Reply shape |
|---|---|---|
| `puku` | `POST {base}/messages` with a top-level `system` field | `{"content": [{"type": "text", "text": "..."}]}` |
| `openai` | `POST {base}/chat/completions` with a `messages` array | `{"choices": [{"message": {"content": "..."}}]}` |

The Puku settings that are already in `.env`:

```bash
LLM_API_KEY=<your Puku key>         # a pk_live_... key goes in "x-api-key"
LLM_BASE_URL=https://api-cli.puku.sh/v1
LLM_MODEL=puku-ai-2.8
LLM_API_STYLE=puku
```

Puku accepts two kinds of credential, and each one has its own header:

| Key | Header |
|---|---|
| `pk_live_...` / `pk_test_...` | `x-api-key: <key>` |
| a JWT | `Authorization: Bearer <key>` |

The header is picked from the key's own shape, so no extra setting is needed.
Sending a `pk_live_...` key as a bearer token is a 401, and so is sending a
JWT as `x-api-key`. Set `LLM_API_KEY_HEADER=x-api-key` (or `authorization`) to
force one.

`LLM_API_STYLE` is inferred when it is not set: `puku` for a `puku.sh` base
URL, `openai` otherwise. To use OpenAI instead, point `LLM_BASE_URL` at
`https://api.openai.com/v1`, set `LLM_API_STYLE=openai` and use an OpenAI
model name.

Both transports are configured through the same variables, so nothing else
changes when you switch provider.

### Tests and the replay

```bash
.venv/bin/python -m pytest -q
.venv/bin/python scripts/check_keywords.py
.venv/bin/python scripts/replay_night.py data/Night_Watch_Night_0.json --base http://localhost:8000
```

The replay script exits `0` when every status, decision, reason code, matched
rule, action, balance and fact value matches.

`scripts/check_keywords.py` diffs the feature registry against the keyword
table in the Rule Language PDF. It exits `0` when they agree.

A **smoke test** checks the live server end to end — health, the error codes,
a normal night, insufficient funds, idempotency, out-of-order delivery, a rule
compiled by the LLM, hold capacity, freeze, concurrency and timing:

```bash
.venv/bin/python scripts/smoke.py
# all 25 checks passed
```

It exits `0` when everything passes and `1` on the first failure, so it works
as a pre-demo check. Point it elsewhere with `--base`.

### Trying it by hand

`scripts/send.py` posts a single event and prints the response, so you do not
have to write the JSON out by hand:

```bash
.venv/bin/python scripts/send.py health         # GET  /health
.venv/bin/python scripts/send.py session_start  # POST /decide
.venv/bin/python scripts/send.py transfer
.venv/bin/python scripts/send.py login
```

Each run gets a fresh session id, so the examples can be repeated. To chain
events into one session, pass the same `--session`:

```bash
.venv/bin/python scripts/send.py session_start --session S-1
.venv/bin/python scripts/send.py transfer --session S-1
```

Your own JSON works too:

```bash
.venv/bin/python scripts/send.py --file event.json
cat event.json | .venv/bin/python scripts/send.py --stdin
```

Or use `curl` directly:

```bash
curl -X POST http://127.0.0.1:8000/decide \
  -H "Content-Type: application/json" \
  -d '{"session_id":"S-1","seq":1,"type":"SESSION_START", ...}'
```

`/decide` accepts **POST only** — a `GET` answers `405 Method Not Allowed`. In
the Swagger UI at `/docs`, set the method dropdown to `POST` before executing.

### Deploying

`Dockerfile`, `Procfile` and `render.yaml` are included. Any host with a
public HTTPS URL works. The service must stay up for the whole evaluation
window: a sleeping (free-tier) instance loses the in-memory state of a night
mid-evaluation. Use an always-on plan, or ping `/health` every 5 minutes from
outside.

Secrets (`LLM_API_KEY`) go in environment variables and are never committed.

---

## Layout

```
app/
  main.py        routes, raw-body parse, error mapping, the ordering gate
  validation.py  shape/type checks -> (status, error_code)
  timeutil.py    timestamp parse, Dhaka hour/date helpers
  session.py     session state, ordering buffer, gap timer, payload identity
  pipeline.py    the money pipeline (section 7), analyst verdicts (section 8)
  rules.py       compiled-rule schema, operators, evaluator, combine()
  facts.py       built-in facts + the table-driven f.* feature registry
  compiler.py    English -> compiled rule (LLM), cache, validator, guards
  llm.py         the LLM transports (Puku /messages and OpenAI /chat/completions)
  env.py         loads a local .env file (env vars still win)
  responses.py   ACK / error / money response builders
  mockdata.py    pre-compiled rules for COMPILER_MODE=mock
tests/           unit + scenario tests (T1 - T23)
scripts/
  replay_night.py
  send.py             post one event by hand and print the response
  smoke.py            end-to-end checks against a running server
  check_keywords.py   diff the feature registry against the keyword table
data/
  Night_Watch_Night_0.json
  mock_rules.json        (optional extra mock rule texts)
.env              local secrets (gitignored -- never commit)
.env.example      the committed template
```

---

## Design notes

### The ordering gate (`app/main.py`)

Processing is strictly in `seq` order, one event at a time per session, under
a per-session `asyncio.Lock`. That single rule is what makes the concurrency
and ledger dimensions correct: with 30 simultaneous transfers on one account,
each is evaluated in seq order against the real balance.

A validated event is buffered in `session.pending[seq]` with a single shared
`asyncio.Future`. `pump()` then processes every consecutive ready seq:

* a **duplicate** of a buffered seq waits on that *same* future, so it gets the
  identical answer (never a second, orphaned waiter);
* a **duplicate** of a processed seq returns the stored response verbatim, or
  `409 PAYLOAD_MISMATCH` if the payload differs;
* the **gap timer** is armed for the current `next_seq` when something is
  buffered beyond it. On expiry it gives up *only the missing slots below the
  smallest buffered seq* — never a buffered seq — and then pumps again. The
  expected seq is captured when the timer is armed, not when it fires.

Invalid events (400) never enter the buffer, never consume a seq and never
touch the state. A 422 (compilation failure) *does* take the seq's turn and is
stored, so a duplicate repeats the 422.

### The history rule

Every valid, non-duplicate processed event is appended to `session.history` —
money events and non-money events alike, whatever the decision was. Features
are computed from that history *before* the current event is appended. If
non-money events were left out, `f.failed_logins_*` and `f.mins_since_sim_swap`
would silently be wrong.

### Features (`app/facts.py`)

The feature registry is table-driven: counts, distinct counts, sums, maxima,
minutes-since and last-value, each with its counted event types, grouping key,
window, filter and whether the current event is included (`INC`).

The rules that matter:

* a past event counts only if it has the **same non-null value** as the
  current event at the feature's key; if the current event has no value there,
  the feature is missing;
* windows are `[t - W*60, t]`, **inclusive on both ends**;
* empty results are `0` for counts/sums/distinct counts, missing for maxima,
  minutes-since and last-value;
* a window the table does not define (`f.out_count_45m`) is **missing** — it
  is never computed.

### The rule compiler (`app/compiler.py`)

The LLM is asked mainly for the `when` tree. The outcome (`decision`,
`reason`, `freeze`, `stop`) is extracted deterministically with regexes over
the normalised text, because those parts always use fixed wording. A part with
exactly one regex match wins over the LLM; zero or several matches fall back to
the LLM's value.

The compiled tree is then validated locally (hard guard: structure, operators,
enums, known keywords, nesting depth). A hard failure is retried once and then
becomes a compilation failure; a soft failure is retried once and the second
answer is accepted with a warning.

Compiled rules are cached by the SHA-256 of the exact text, so a `RULES_UPDATE`
that repeats a text compiles instantly and consistently.

`COMPILER_MODE=mock` resolves rule texts from a table instead of calling an
LLM. The test suite never calls a live LLM; only the optional
`@pytest.mark.llm` golden tests do.

### Type discipline

`bool` is a subclass of `int` in Python, so every integer check goes through
`is_int(x) = isinstance(x, int) and not isinstance(x, bool)`. A JSON `5.0` is
not an integer, and `1` never equals `true`.

In the rule evaluator, a missing or null fact is **False** for every operator
except `is_missing` — including `neq` and `not_in`. A surrounding `not` turns
that into `True`, which is intended. `eq`/`neq` compare types strictly; `in`
and `not_in` are type-strict; `contains_any` normalises both sides with NFC
and lower-cases them.

---

## The section 13 defaults

These behaviours are not fully specified by the contest documents. Each one is
kept in **one function** so it is a one-line change if a hidden night
contradicts it.

| # | Question | Default | Where |
|---|---|---|---|
| A1 | Several non-stop rules match — which decision wins? | Most severe wins: `DECLINE > HOLD > APPROVE`. `matched_rules` lists all matched ids in evaluation order. | `app/rules.py: combine()` |
| A2 | `reason_codes` with several matches | Reasons of all matched rules in evaluation order, de-duplicated. `"NONE"` is dropped when a non-`NONE` reason is present; if only `NONE` reasons exist the result is `["NONE"]`. | `app/rules.py: combine_reasons()` |
| A3 | No rule matched | Decision and reason come from the JSON `default`; `reason_codes=[default.reason]`; `matched_rules=[]`. A default `HOLD` still goes through the hold-capacity step. | `app/rules.py: evaluate()` |
| A4 | Freeze with several DECLINE matches | Freeze if the final decision is `DECLINE` and **any** matched DECLINE rule has `freeze: true`. | `app/pipeline.py` (step 6) |
| A5 | Gap timer | Starts when the first out-of-order event beyond the gap is buffered; on expiry it gives up every missing slot below the smallest buffered seq at once. | `app/main.py: _arm_gap_timer()` / `_handle_gap()` |
| A6 | Payload equality for duplicates | Equal after removing `received_at`; compared as canonical JSON with sorted keys. | `app/session.py: payload_key()` |
| A7 | Hold-capacity hour bucket | `(Dhaka date, Dhaka hour)` of the held event's `ts`. | `app/timeutil.py: dhaka_hour_key()` |
| A8 | A duplicate arrives while the original is still buffered | It waits on the same future and gets the same response. | `app/main.py: _submit()` |
| A9 | Compiling disabled rules | Skipped; their facts are not echoed. | `app/compiler.py: compile_ruleset()` |
| A10 | `received_at` missing | `MISSING_FIELD` — it is a required envelope field, though it is never used in any logic. | `app/validation.py` |

---

## Known gaps in this workspace

* **The contest files live in `../problem_set/`, not in `docs/`.** The two
  PDFs (`Night_Watch_Problem_Statement.pdf`, `Night_Watch_Rule_Language.pdf`)
  and the real `Night_Watch_Night_0.json` are there. `data/Night_Watch_Night_0.json`
  is a copy of the real file, and the `T1` test replays it field by field.
  Where the specification and the PDFs disagree, the PDFs win — check them
  before changing anything that the specification leaves ambiguous.
* **The keyword table is checked by a script, not by hand.**
  `scripts/check_keywords.py` transcribes the Rule Language PDF's keyword
  table (section 2) independently of `app/facts.py` and diffs it against the
  implementation — every feature's counted event types, grouping key, window,
  filter and current-event flag, plus the built-in facts. Run it after any
  change to the feature registry.
* **The LLM path is now exercised against a live provider.** The compiler's
  structure, guards, caching and mock mode are covered by the test suite, and
  the three golden sentences in `tests/test_compiler_llm.py` are compiled by
  the real Puku API and match the expected JSON exactly. Set `LLM_API_KEY` and
  run `pytest -m llm` to re-check them. Without a key those three tests skip.
* **The compiler calls the LLM synchronously inside a rule's evaluation
  path.** A rule that is not already cached costs one provider round trip
  (about 1-2 s against Puku). The cache is keyed by the SHA-256 of the rule
  text, so a rule text is only ever compiled once per session.

---

## What is not in version control

`.gitignore` keeps the repository to the source and its configuration. Excluded:

| Excluded | Why |
|---|---|
| `.env` | Holds the Puku API token. `.env.example` is the committed template. |
| `NIGHT_WATCH_IMPLEMENTATION_SPEC*.md` | The spec is an input, not source. |
| `docs/`, `*.pdf` | The contest PDFs are inputs, not source. |
| `.puku-cli/`, `.claude/`, `.vscode/`, `.idea/` | Local tool and editor state. |
| `.venv/`, `venv/` | The virtual environment; rebuild it with `requirements.txt`. |
| `__pycache__/`, `*.py[cod]`, `.pytest_cache/` | Build and test artifacts. |
| `.coverage`, `htmlcov/`, `*.log` | Coverage reports and logs. |

Tracked on purpose: `app/`, `tests/`, `scripts/`, `data/`, `Dockerfile`,
`Procfile`, `render.yaml`, `pytest.ini`, `requirements.txt`, `README.md`,
`.env.example` and `.gitignore`.

---

## Test coverage

| ID | What it covers |
|---|---|
| T1 | Replay Night 0, field by field; the end state; the seq 6 resend |
| T2 | Duplicate returns the identical stored response, even after a `RULES_UPDATE` |
| T3 | Same seq, different payload -> `409 PAYLOAD_MISMATCH`, state unchanged |
| T4 | Insufficient funds |
| T5 | Exact balance is allowed |
| T6 | Freeze -> frozen decline -> money-in still credited |
| T7 | `HOLD_CAPACITY_EXCEEDED`, and the bucket resets in the next hour |
| T8 / T8b / T8c | Verdict releases, captures, confirms the payee, and no-ops |
| T9 | An out-of-order pair is processed in seq order |
| T10 | The gap timeout, and a late copy -> `409 STALE_SEQ` |
| T11 | 30 concurrent transfers, deterministic across repeated runs |
| T12 | Two sessions are fully isolated |
| T13 | One test per error case; invalid events change no state |
| T14 | Every operator vector from section 14.4 |
| T15 | Window edges, INC vs non-INC, minutes-since flooring, last-value rules |
| T16 | Compilation failure -> 422, the night survives, the old ruleset stays |
| T17 | The facts block contains only enabled rules' features |
| T18 | Stop semantics and priority ties broken by id |
| T19 | Golden compiler sentences (skipped without an LLM key) |
| T20 | Non-money events, declines and credits are all in the history |
| T21 | Concurrent duplicates of a buffered seq share one response |
| T22 | Only the missing seq is skipped when several are buffered |
| T23 | Regex outcome overrides the LLM; unknown concepts are not failures |
