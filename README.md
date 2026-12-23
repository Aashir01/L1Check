# L1Check

L1Check compares export documents with the letter of credit they are presented under, and lists what a bank could refuse them for. You give it the credit (an MT700) and the documents: draft, invoice, transport document, insurance, packing list, certificates. It answers with the discrepancies, the UCP 600 article behind each one, and what to change.

An exporter or freight forwarder runs it before going to the bank. A bank can use it for a first pass.

![An examination with discrepancies](docs/examination.png)

## Try it

You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```sh
git clone https://github.com/Aashir01/L1Check.git
cd L1Check
uv sync
uv run l1check demo            # examine a sample set with 15 planted faults
uv run l1check serve           # the web app, on http://localhost:8000
```

Create an account in the web app and open one of the two examples. Nothing is sent anywhere until you set an API key.

## How it works

Reading and judging are kept apart.

1. A reader copies values out of each file: the invoice total, the on board date, the notify party. It does not decide anything.
2. 67 rules written in plain Python compare those values with the credit and with each other. The same input always gives the same result, and `l1check rules` lists every rule with its source.
3. A person settles what the rules could not.

Every point ends in one of four states:

| State | Meaning |
| --- | --- |
| Discrepancy | The documents do not comply. A bank can refuse them. |
| Needs a person | A value could not be read, or the question takes judgement. |
| Caution | Allowed, but likely to raise questions. |
| In order | Checked, and it complies. |

A value that could not be read never counts as in order. If a rule crashes, its point goes to a person too.

You can clear a finding or confirm one, with a note. The note and your name go into the report. When you run the examination again, your decision stays only as long as the facts behind that finding are the same.

### The two readers

The offline reader handles files with real text in them: PDFs exported from an ERP or a carrier's website, Word files, plain text. It looks for captions and table columns. It is free and nothing leaves the machine, but it cannot read scans or photos, and an unusual layout can leave gaps for you to fill in on the review screen.

With a Claude API key, files go to the Claude API and scans, photos and free layouts can be read as well. For files with a text layer, every value Claude returns is looked up in that text. If it is not there, the review screen marks it and the examination asks a person. For scans there is no text to compare with, so check the values against the picture.

An MT700 or MT707 in SWIFT format is always parsed directly and never goes to the model.

## Settings

Settings are environment variables, or lines in a `.env` file. Copy `.env.example` to start.

| Variable | Default | |
| --- | --- | --- |
| `L1CHECK_ENV` | `development` | `production` insists on an https address |
| `L1CHECK_BASE_URL` | `http://localhost:8000` | The address people open. With https, session cookies are marked secure |
| `L1CHECK_DATA_DIR` | `data` | Uploaded files, and the SQLite database |
| `L1CHECK_DATABASE_URL` | SQLite in the data folder | For Postgres: `postgresql+psycopg://user:password@host/name` |
| `L1CHECK_ANTHROPIC_API_KEY` | | Turns on the Claude reader. Needs `L1CHECK_LLM_MODEL` |
| `L1CHECK_LLM_MODEL` | | The model id, from the [model list](https://platform.claude.com/docs/en/about-claude/models/overview) |
| `L1CHECK_LLM_EFFORT` | `medium` | `low` to `max` |
| `L1CHECK_LLM_MAX_TOKENS` | `32000` | Raise it if long documents are cut off |
| `L1CHECK_LLM_TIMEOUT_SECONDS` | `300` | Limit for one request to the API |
| `L1CHECK_LLM_FALLBACKS` | `true` | Lets the API pass a declined request to another Claude model. Turn off if your model does not support it |
| `L1CHECK_ALLOW_REGISTRATION` | `true` | Whether strangers can create accounts |
| `L1CHECK_SESSION_DAYS` | `14` | How long a login lasts |
| `L1CHECK_LOGIN_ATTEMPTS` | `8` | Wrong passwords allowed per address in the window below |
| `L1CHECK_LOGIN_WINDOW_MINUTES` | `15` | |
| `L1CHECK_TRUSTED_PROXIES` | `0` | How many reverse proxies stand in front of the app |
| `L1CHECK_MAX_UPLOAD_MB` | `20` | Per file |
| `L1CHECK_MAX_PAGES` | `100` | Per PDF |
| `L1CHECK_MAX_FILES_PER_CASE` | `60` | |
| `L1CHECK_WORKER` | `inline` | `external` when `l1check worker` runs as its own process |
| `L1CHECK_WORKER_THREADS` | `2` | Files read at the same time |
| `L1CHECK_WORKER_POLL_SECONDS` | `1` | How often the queue is checked |
| `L1CHECK_JOB_TIMEOUT_SECONDS` | `900` | After this, a file whose reader died is picked up again |
| `L1CHECK_JOB_MAX_ATTEMPTS` | `3` | |
| `L1CHECK_LOG_LEVEL` | `INFO` | |

## Running it for real

```sh
cp .env.example .env     # set POSTGRES_PASSWORD, L1CHECK_ENV=production and L1CHECK_BASE_URL
docker compose up -d --build
docker compose exec web l1check create-user you@example.com --workspace "Your company"
```

This starts the web app, a separate reader process and Postgres. The app listens on `127.0.0.1:8000`. Put a reverse proxy with a certificate in front of it (Caddy, nginx or a cloud load balancer) and set `L1CHECK_TRUSTED_PROXIES=1`, or the login limit will count all visitors as one address. Once your account exists, set `L1CHECK_ALLOW_REGISTRATION=false` unless the service is meant to be public.

The database is created and updated when the app starts. `/healthz` says the process is alive and `/readyz` says it can reach the database.

Back up both the database and the `files` volume. A case refers to its uploads, so one without the other is incomplete.

Forgotten passwords are reset on the server with `l1check reset-password someone@example.com`. The app does not send email.

## Command line

```sh
l1check examine credit.txt invoice.pdf:1+2 bl.pdf:3 insurance.pdf:1+1 \
    --presented 2026-05-04 --out report.html
```

`invoice.pdf:1+2` means one original and two copies. Add `--amendment mt707.txt` for each amendment, `--holiday 2026-05-01` for bank holidays, and `--offline` to keep files away from the API. The exit status is 0 for no discrepancies, 1 for discrepancies, 2 for an error and 3 if only a person can settle what is left, so it fits into a script.

`l1check credit credit.txt` prints how a credit is understood, which is the first thing to look at when a result surprises you.

## API

Make a key under Settings, then:

```sh
curl https://your-address/api/v1/cases -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"title": "Shipment 381", "presentation_date": "2026-05-04"}'
```

The API page in the app walks through a full examination, and the OpenAPI schema is at `/api/openapi.json`.

## Limits

L1Check compares data. It does not detect forged documents and it does not screen for sanctions. It is not legal advice, and the bank has the last word.

- The rules are for UCP 600. A standby credit under ISP98 is flagged and not examined properly.
- ISBP 745 is covered in part. The rule list shows which paragraphs are used.
- A condition in field 47A that no rule recognises is handed to a person, word for word.
- The sample credit and documents are invented. The rules have not been measured against a set of real bank refusals, so have an experienced person check its results before you rely on them.
- UCP 600 and ISBP 745 are ICC publications. This repository cites article numbers and describes them in its own words. For the text itself, buy the publications from the ICC.

## Working on the code

```sh
uv sync --extra dev
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

Set `L1CHECK_TEST_DATABASE_URL` to an empty Postgres database to run the same tests there. The tests wipe it.

| Path | What is in it |
| --- | --- |
| `src/l1check/rules/` | The rules, one file per document group |
| `src/l1check/parsing/` | MT700 and MT707, dates, amounts, the clauses of 46A and 47A |
| `src/l1check/extraction/` | The two readers |
| `src/l1check/services.py` | Cases, files, the queue, decisions |
| `src/l1check/web/` | Pages and API |
| `src/l1check/samples/` | The two example presentations |

To add a rule, write a function with the `@rule` decorator in the right file and add a fault for it to `tests/test_rules.py`. The test spoils one thing in the clean sample and expects your rule, and only the related ones, to notice.
