# L1Check

L1Check compares export documents with the letter of credit they are presented under, and lists what a bank could refuse them for. You give it the credit (an MT700) and the documents: draft, invoice, transport document, insurance, packing list, certificates. It answers with the discrepancies, the UCP 600 article behind each one, and what to change.

An exporter or freight forwarder runs it before going to the bank. A bank can use it for a first pass.

It also helps before and after that moment. When the credit arrives, it says which terms to have amended before anything ships. It drafts your own documents in the credit's words. And when the bank has answered, it remembers what that bank refused and counts how much of it L1Check had found.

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

## Around the examination

### When the credit arrives

"Check the credit" looks at the credit alone. It reports terms you cannot meet or should not accept: a certificate only the buyer can sign, an original bill of lading sent straight to the buyer, payment that waits for the goods to arrive, a credit too small for the goods it describes, dates that leave no time. Tell it when you can ship and it works out the deadlines from there. It lists who has to issue each document, and writes the letter to the buyer asking for the changes.

It knows these traps by their wording, so it can miss one that is put in an unusual way.

### Drafting your documents

You type the shipment details once: invoice number, weights, packages, vessel. L1Check fills in the invoice, packing list, bill of exchange and certificates as Word files, and writes instructions for the carrier, the insurer, the chamber of commerce and the inspector. The drafts are then examined like any other documents, so a quantity that overdraws the credit shows up before you print.

### What the bank said

Paste the bank's refusal into the case. Each reason is matched to the rule that checks it, and you can correct the match. From then on:

- a finding this bank has refused you for before is marked as such in the next examination
- the Banks page shows what each bank refuses for, in its own words
- the same page counts how many of the bank's reasons L1Check had found

A workspace can choose to share which rules a bank refused it for. Others then see how many workspaces were refused for a point, once there are at least three, and nothing about who they were or what the bank wrote. Sharing is off until an owner turns it on.

### Removing the names

"Remove the names" makes a copy of a case with invented names, addresses, numbers and contact details. Faults survive: a misspelt name stays misspelt, a wrong container number stays wrong. The copy is examined next to the original to show that the findings are the same.

If a name is still in the text, there is no download. Words the program does not know are listed for you to look at. Ports, goods, amounts and dates stay because the rules need them, and together they can still point to a company. Have someone read the copy before it leaves your office, and get the owner's permission.

## Measuring accuracy

```sh
l1check accuracy --examples          # the invented cases that come with the program
l1check accuracy cases/              # your own cases
l1check accuracy cases/ --out now.json --compare before.json --min-found 90
```

A case is a folder with the credit, the documents and a `case.json` that says what the bank did. "Remove the names" and `l1check anonymize` both write one.

```json
{
  "title": "Bed linen to Jebel Ali",
  "source": "real",
  "presentation_date": "2026-05-04",
  "credit": "credit.txt",
  "documents": [
    {"file": "invoice.pdf", "doc_type": "invoice", "originals": 3, "copies": 0,
     "truth": {"total_amount": "USD 125,000.00", "date": "2026-04-20"}}
  ],
  "bank": {
    "outcome": "refused",
    "reasons": [{"text": "LATE SHIPMENT", "rules": ["PR-03"]}],
    "also_true": ["XD-01"]
  }
}
```

The report counts the bank's reasons that were found, those shown to a person, and those missed. It counts reported points nobody confirmed, and presentations called clean that the bank refused. `truth` is optional and measures the reading of single values. Every rate comes with the range it could lie in, which is wide when there are few cases.

`--compare` lists what got worse since an earlier report. `--min-found` and `--min-confirmed` make the command fail below a limit, so it can run in CI.

The 45 invented cases score 100 percent. They were written together with the rules, so that says nothing about real documents. Put real cases in `cases/`, which git ignores, and don't quote a figure from fewer than 30 of them.

## Settings

Settings are environment variables, or lines in a `.env` file. Copy `.env.example` to start.

| Variable | Default | |
| --- | --- | --- |
| `L1CHECK_ENV` | `development` | `production` insists on an https address |
| `L1CHECK_BASE_URL` | `http://localhost:8000` | The address people open. With https, session cookies are marked secure |
| `L1CHECK_DATA_DIR` | `data` | Uploaded files, and the SQLite database |
| `L1CHECK_S3_BUCKET` | | Keeps uploaded files in this S3 bucket instead of the data folder |
| `L1CHECK_S3_ENDPOINT` | | For services that work like S3, such as Cloudflare R2 or MinIO |
| `L1CHECK_MONTHLY_CASES` | `0` | Cases a workspace can examine each month. 0 means no limit |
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

### More than one machine

Set `L1CHECK_S3_BUCKET` so that all machines see the same files, point them at one Postgres database, and start as many `web` and `worker` processes as you need. Workers share the queue without taking each other's files. Credentials for S3 come from the usual AWS environment variables or the machine's role. If you already have files in the data folder, copy the contents of its `files` folder into the bucket first. Outside Docker, install the client with `uv sync --extra s3`.

### Selling it as a service

Every company gets its own workspace and sees only its own cases. `L1CHECK_MONTHLY_CASES` sets a limit for everyone, and `l1check set-limit someone@example.com 200` changes it for one workspace. A case counts once a month, however often it is examined, so fixing documents costs nothing extra. `GET /api/v1/usage` returns the count. Taking payments is not part of L1Check.

Forgotten passwords are reset on the server with `l1check reset-password someone@example.com`. The app does not send email.

## Command line

```sh
l1check examine credit.txt invoice.pdf:1+2 bl.pdf:3 insurance.pdf:1+1 \
    --presented 2026-05-04 --out report.html
```

`invoice.pdf:1+2` means one original and two copies. Add `--amendment mt707.txt` for each amendment, `--holiday 2026-05-01` for bank holidays, and `--offline` to keep files away from the API. The exit status is 0 for no discrepancies, 1 for discrepancies, 2 for an error and 3 if only a person can settle what is left, so it fits into a script.

```sh
l1check check-credit credit.txt --ship-on 2026-05-01 --letter letter.txt
l1check draft credit.txt details.json drafts/
l1check anonymize cases/linen cases/linen-shared --remove "Zarghoon"
```

`check-credit` exits with 1 when something has to be amended and 3 when a change is worth asking for. `details.json` for `draft` holds the shipment details:

```json
{"invoice_number": "ITM-2026-0381", "invoice_date": "2026-04-20", "quantity": 5000, "unit_price": 25,
 "packages": "500 CARTONS", "gross_weight": "11,250 KGS", "net_weight": "10,500 KGS", "marks": "GHL 1-500",
 "vessel": "NORTHERN PEARL V. 214W", "containers": "MSKU3054388", "shipped_on": "2026-04-25",
 "documents_date": "2026-04-28", "signatory": "A. Khan, Export Manager"}
```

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
- The sample credit and documents are invented. The rules have not been measured against real bank refusals yet. The accuracy test is there to do that, and until it has been done, have an experienced person check its results before you rely on them.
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
| `src/l1check/intake.py` | The check of the credit alone |
| `src/l1check/drafting.py` | Drafts and instructions |
| `src/l1check/redact.py` | Removing the names |
| `src/l1check/accuracy.py`, `reasons.py` | The accuracy test, and how banks word their refusals |
| `src/l1check/samples/` | The example presentations and the planted faults |

To add a rule, write a function with the `@rule` decorator in the right file and add a fault for it to `src/l1check/samples/faults.py`. The test spoils one thing in the clean sample and expects your rule, and only the related ones, to notice.
