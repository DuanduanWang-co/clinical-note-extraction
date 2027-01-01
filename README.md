# Clinical Note Extraction with Evidence Checks

A service that extracts diagnoses, medications, allergies and abnormal findings from English clinical notes with a
large language model, verifies each item against the source text, suggests ICD-10-CM codes, and supports human review.

![Review page: the note on the left with extracted terms highlighted, the structured list on the right, with a suggested ICD-10-CM code for hypertension](docs/review-page.png)

*The fictional note in `data/sample_note.txt`, extracted with DeepSeek. Each item carries a
status: suspected, past, family history, absent or present. Hypertension is open, showing its evidence and a suggested
ICD-10-CM code that a person has not confirmed yet.*

> For learning and demonstration only, not for clinical decisions. Notes are sent to the external API of the chosen
> model and stored unencrypted. Do not submit real patient data.

## Overview

Language models can fabricate or reword details, which is difficult to detect in clinical text. This project separates
extraction from verification: the model proposes items, and deterministic checks confirm that the quoted evidence exists
in the note.

```mermaid
flowchart LR
    A[Note] --> B[Model extracts items]
    B --> C{Is the quote<br/>in the note?}
    C -- yes --> E[Rule marks<br/>suspected diagnoses]
    C -- no --> D[Model revises<br/>up to 2 rounds]
    D --> E
    E --> G[Model chooses ICD-10-CM codes<br/>from search results]
    G --> F[Person reviews<br/>and signs off]
```

- **Evidence verification:** each item must include a verbatim quote from the note. Items that still fail after revision
  are flagged for review.
- **Clinical status:** items are classified as present, suspected, past, family history or absent.
- **Code suggestions:** diagnoses get a suggested [ICD-10-CM code](#icd-10-cm-codes) from the official list, which a
  person can confirm, change or remove.
- **Question answering:** questions about one note are answered with quotes; extracted items can be searched and counted
  across notes.
- **Service features:** REST API, review pages, role-based access, daily limits, backups, monitoring, Docker deployment and
  more than 200 automated tests.
- **Model support:** DeepSeek by default. Another 13 providers are configured but have not been tested with a real key.

## Results

Evaluated once on a held-out set of 50 published case reports with human annotations (MACCROBAT), which were not used to
develop the prompts or rules.

| | Precision | Recall | F1 |
|---|---|---|---|
| Diagnoses and abnormal findings* | 83.1% | 83.1% | 83.1% |
| Medications | 85.7% | 86.1% | 85.9% |
| Negation, such as "no fever"† | 93.6% | 97.6% | 95.5% |

\* Leaves out extracted tests and lab items, which the dataset labels separately. Counting them as errors, precision is
68.6% and F1 75.2%. Details are in [Evaluation](#evaluation).

† Among correctly extracted items only.

### Limitations

- Precision is 83% to 86%, so results require human review.
- The suspected-diagnosis rule misses about half of the doubtful diagnoses in hospital notes (it found 48%). A
  diagnosis shown as present may be unconfirmed.
- About one suggested code in five is wrong, and suggestions are not meant for billing.
- Verification confirms that the quoted text exists, not that it was interpreted correctly.
- Extraction was evaluated on published case reports only. On hospital notes only the suspected-diagnosis rule has been
  measured, so extraction there may be worse.

---

## Setup

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
copy .env.example .env   # then fill in DEEPSEEK_API_KEY, unless users bring their own
```

Versions are locked in `constraints.txt`. To run without developing, install `requirements.txt` only.

## Run

```powershell
.venv\Scripts\python main.py data/sample_note.txt
```

## API

Create a user first (the key is shown only once), then start the service:

```powershell
.venv\Scripts\python manage.py add alice --role user
.venv\Scripts\python -m uvicorn app.api.main:create_app --factory
```

Open <http://127.0.0.1:8000/> for the review pages, or <http://127.0.0.1:8000/docs> to try the API: click Authorize
and enter the key. Submitting a note or asking a question calls DeepSeek and costs money.

| Endpoint | Purpose |
|---|---|
| `POST /v1/extractions` | Submit `{"note": "..."}`; returns 202 and an id |
| `GET /v1/extractions` | List notes, newest first; `?unreviewed=true` keeps only results not signed off |
| `GET /v1/extractions/{id}` | Note and status: `queued`, `running`, `succeeded` or `failed`; includes the result when done |
| `POST /v1/extractions/{id}/items/{item_id}/review` | Reviewers: `confirm`, `edit`, `remove` or `reset` one item |
| `POST /v1/extractions/{id}/items` | Reviewers: add an item the model missed |
| `POST /v1/extractions/{id}/items/{item_id}/code` | Reviewers: set the code of a diagnosis with `{"code": "I10"}`, or remove it with `null` |
| `POST /v1/codes/search` | Find ICD-10-CM codes by keyword with `{"query": "..."}`; calls no model |
| `POST /v1/extractions/{id}/complete` | Reviewers: sign off the review |
| `POST /v1/extractions/{id}/questions` | Ask `{"question": "..."}` about one note; answers with quotes |
| `POST /v1/questions` | Ask across every note the caller can see |
| `GET /v1/models` | Models to choose from |
| `GET /v1/me` | Name and role of the key's owner |
| `GET /health` | 200 if the database and background workers work, otherwise 503; does not check the model |
| `GET /metrics` | Numbers for Prometheus; not reachable through the HTTPS proxy |

- Two notes run at a time and up to 20 wait; beyond that the API returns 503. Notes are limited to 20,000 characters.
- **Started this way there is no HTTPS, so use it locally only.** Do not expose it with `--host`: keys and notes would
  travel in plain text. To let others use it, see [Deployment](#deployment).
- Every extraction records the model and prompt versions used.

### Models and API keys

DeepSeek is the default. These providers are also included, in `configs/models.json`:

| Region | Providers |
|---|---|
| International | OpenAI, Anthropic Claude, Google Gemini, xAI Grok, Mistral, Groq, OpenRouter |
| China and international, with separate accounts and keys | Alibaba Qwen, Moonshot Kimi, Zhipu GLM, MiniMax |
| China | ByteDance Doubao, SiliconFlow |

Users enter their own key for these. To share one key with all users, set the `key_env` variable of that provider in
`.env`, for example `SHARED_OPENAI_API_KEY`. The names start with `SHARED_` so that a personal key already set on the
computer is not shared by accident.

Addresses and model names were checked against the providers' documentation in December 2026. **Only DeepSeek has been
run with a real key.** Model names change often: users can enter another one together with their own key, and
administrators can change the default in the file. Any other OpenAI-compatible API can be added; restart afterwards:

```json
{"id": "local", "label": "Local model", "base_url": "http://localhost:11434/v1", "model": "model-name",
 "needs_key": false}
```

| Setting | Meaning |
|---|---|
| `key_env` | Name of the variable in `.env` with a shared key. Without a shared key, users must enter their own |
| `needs_key` | `false` for a local model without keys |
| `json_mode` | `false` if the API does not support `response_format` |
| `temperature` | `null` if the model does not accept a temperature |

- On the pages, "Model" at the top chooses the model for questions and takes the user's own API key. In the API, send
  `X-Model` (an id from `GET /v1/models`), `X-Model-Key` and optionally `X-Model-Name`, also when submitting notes.
- To make everyone use their own DeepSeek key, leave `DEEPSEEK_API_KEY` empty.
- A user's key is kept in the browser tab until it is closed, and in the service's memory while a request or job needs
  it. It is never stored. If the service restarts, waiting jobs with a user's key fail and must be submitted again; they
  never fall back to the shared key.
- Only administrators can set addresses, which must use HTTPS unless the model runs on this computer. Otherwise
  a user could send notes to an unknown server.
- Notes and questions are sent to the chosen provider. Check its data location and retention rules before using real
  patient data, and remove providers that are not allowed from the file.
- **All results in this README were measured with DeepSeek.** Measure another model before relying on it:
  `evaluate.py --agent --model openai`. Its results are kept in `outputs/openai/`. This needs the shared key.

### Authentication

Every `/v1` request needs the header `Authorization: Bearer <key>`; otherwise
the API returns 401.

| Role | Can do |
|---|---|
| `user` (default) | Submit notes and see their own results |
| `reviewer` | Submit notes, see everyone's results and review them |

- Someone else's id and an unknown id return the same 404.
- `manage.py` also has `rotate` (replace the key; also enables a disabled user), `disable` and `list`. They work
  while the service is running and take effect at once. Jobs submitted before a user was disabled still run.
- Only key hashes are stored. A lost key can only be replaced.

### Review pages

Sign in with an access key; it is kept only until the browser tab is closed. The first page lists what was extracted
from each note: diagnoses, medications, allergies and abnormal findings. Opening a note shows every extracted name in
colour in the text, next to a table for each category with detail and status. A dashed line means the note says the
patient does not have it.

- Selecting a name in the note or a row in a table shows its evidence and the review actions.
- A name that does not appear word for word in its evidence is not coloured; it is listed as needing a closer look.
- Every item can be changed, not only those: passing the automatic check does not mean an item is right.
- Reviewers can confirm, edit, remove, undo and add items. Evidence must be a quote from the note.
- A diagnosis shows its ICD-10-CM code, marked "suggested" until a reviewer confirms it. Reviewers can also pick another
  candidate, search the whole classification, or remove the code. Renaming the diagnosis discards its code.
- A review can be signed off with codes still unconfirmed; they stay marked as suggested.
- The model's output is never overwritten. Every action is recorded with the reviewer and the time.
- A review can be signed off once nothing is waiting for a decision. Any later change reopens it.
- Users who are not reviewers see the same pages, read-only. Notes are submitted through the API for now.
- If two reviewers change the same item, the later change applies; both stay in the history.

### Questions

| | About one note | Across notes |
|---|---|---|
| The model gets | The note and the question | The names of all extracted items and the question, not the notes |
| The model does | Answers with quotes from the note | Turns the question into a search |
| A program does | Checks every quote; withholds the answer if one is not in the note | Runs the search and counts |
| Good for | "Why was the drug stopped?" | "Which notes mention hypertension and a blood thinner?", "Most common medications?" |

- A real quote does not prove that the answer follows from it. Compare the two.
- Searching across notes finds only what was extracted, including items nobody has reviewed yet. Missed items are not
  found. The model chooses which names fit and which mean the same thing; the page shows them so you can check.
- Ages, dates, doses and outcomes cannot be searched across notes; ask about one note instead.
- Every question stands alone: there are no follow-up questions. Questions and answers are not stored, only who asked, when, and
  the model and tokens used.
- Up to 4 questions are answered at a time; beyond that the API returns 503. Questions are limited to 500 characters.
- Tried once with DeepSeek on 10 questions about the dev documents, checked by hand against the notes: 5 about one note
  (2 of them unanswerable) and 5 across notes. All were right, after one fix: counting first treated "steroids",
  "corticosteroids" and "glucocorticoid" as different drugs. Ten questions are too few to give an accuracy figure.

### Database

Notes, progress, results and reviews are stored in the SQLite file `data/app.db` (not committed). Set `DATABASE_PATH` in
`.env` to move it.

- Results survive a restart, and waiting jobs continue (this calls DeepSeek).
- Jobs that were running are marked as failed and not rerun, to avoid paying twice. Submit them again if needed.
- Only one service can run at a time; a second one fails to start. Do not use `--workers`.
- Do not copy the file while the service runs; use [backups](#backups).
- **Notes are stored in plain text and never deleted automatically.** To clear everything, including users, stop the
  service and delete `data/app.db`.
- To change the schema, append to `MIGRATIONS` in `app/repositories/store.py`. Databases are upgraded at startup and
  other data is kept.

## Deployment

Needs Docker. Fill in `.env` first, then:

```powershell
docker compose up -d --build
docker compose exec api python manage.py add alice --role reviewer
```

Open <https://localhost/>. The browser warns about the certificate, because no public authority can vouch for
`localhost`. Every `manage.py` command works the same way, after `docker compose exec api`.

| Part | Purpose |
|---|---|
| `proxy` (Caddy) | HTTPS, renews certificates by itself, refuses requests over 1 MB, hides `/metrics`. The only part others can reach |
| `api` | The service. Not root, read-only except for the database |
| `backup` | Backs up the database at start and every 24 hours, keeps 14 |
| `prometheus` (optional) | Metrics and alerts; add `--profile monitoring` after `docker compose` |

By default only this computer can connect. To open it to others, point a domain at the computer, allow ports 80 and 443,
and set in `.env`:

```text
SITE_ADDRESS=notes.example.com
BIND_ADDRESS=0.0.0.0
HSTS_SECONDS=31536000
```

Codes are suggested only if the [ICD-10-CM library](#icd-10-cm-codes) has been made on this computer before starting; the
service reads it from `data/processed`. This mount has not been tried in Docker yet.

The Docker database is separate from `data/app.db`. `docker compose down` keeps it; `down -v` deletes it together with
the backups. A public domain has not been tried yet, only `localhost`.

### Limits

When a shared key pays, each user can submit 10 notes and ask 20 questions per UTC day, then gets a 429. Change this
with `DAILY_NOTES` and `DAILY_QUESTIONS`. Failed notes and questions count too, because they may have cost money. There is
no limit with a user's own key. Set a spending limit at the provider as well: these limits count requests, not money.

`manage.py usage --days 30` lists notes, questions and tokens per user. Failed ones are listed without their tokens.

### Logs and alerts

- `docker compose logs api` shows one JSON object per request and job: time, route, status, duration, user number, model
  and tokens. **Notes, questions, answers and keys are never logged**, and unexpected errors only with type and place.
- Every response has an `X-Request-ID`. Search the log for it to find what happened.
- With the monitoring profile, <http://127.0.0.1:9090/alerts> shows alerts for: service down, database or workers broken,
  internal errors, 3 failed extractions within 30 minutes, long queue. **Nobody is notified yet**; that needs an
  Alertmanager with an email or chat account.
- `docker compose ps` shows `backup` as unhealthy when the last good backup is more than 26 hours old.

### Backups

```powershell
docker compose cp backup:/backups ./backups   # copy them out of Docker
```

Copy backups to another computer regularly: they are on the same disk as the database. They contain notes in plain
text, so protect them equally. To restore one:

```powershell
docker compose stop api
docker compose run --rm --no-deps backup python manage.py restore /backups/app-....db
docker compose up -d
```

- The backup is checked first, and the current database is kept next to the new one as `app.db.before-restore-...`.
- Users and keys return to their state at the time of the backup. **Disable again anyone you disabled since.**
- Jobs that were waiting or running at that time are marked as failed, to avoid paying twice.
- Without Docker, use `manage.py backup` (also while the service runs) and `manage.py restore <file>`.

## Code layout

```text
main.py / evaluate.py    entry points
compare_uncertainty.py   suspected-diagnosis rule against medspaCy, on hospital notes
evaluate_codes.py        how often the right ICD-10-CM code is found and suggested
manage.py                users, keys, usage, backups
compose.yaml, Dockerfile, deploy/   deployment
app/api/                 HTTP API: request and response formats, routes
app/web/                 review pages (plain HTML, CSS and JavaScript, no build step)
app/workflows/           extract -> check evidence -> revise -> human review (recall optional); background jobs;
                         questions
app/repositories/        database access and backups
app/services/            extraction, evidence checks, suspected diagnoses, answers and searches, keys
app/providers/           model calls; the only place that may import openai (enforced by ruff)
app/core/                settings, prompt loading, logs and metrics
configs/models.json      models besides DeepSeek
app/schema.py            data passed between layers
configs/prompts/         prompts, with the version in the file name
pipelines/               evaluation data preparation
```

Never edit an existing prompt version; add a new one. Evaluation caches are keyed by version, so editing an old file
would read stale results.

## Workflow

1. **Extract**: if the output is cut off or malformed, ask again with the reason, up to 2 times.
2. **Check evidence**: the evidence must be a quote from the note, and the name must appear in the evidence.
3. **Revise**: ask again only about failed items, up to two rounds, then recheck. Fixes that lose key words are rejected.
4. **Mark suspected diagnoses**: a diagnosis whose evidence uses words such as "suspected", "possible" or "cannot be
   excluded" gets the status `suspected`. This is a rule, not a model call.
5. **Suggest codes** (API and web page only): see [ICD-10-CM codes](#icd-10-cm-codes).
6. **Human review**: items that still fail are marked `[review]` or `[no evidence]`.

The model may drop an item only if its evidence is made up, and dropped items are listed. If a later step fails, the
results so far are kept with a notice.

**Recall** (asking once more for missed items, after the evidence check) is off by default. Turn it on with
`--recall`; recalled items are marked `[recalled]` and always go to human review. The results below show why it is off.

## Checks

```powershell
.venv\Scripts\python -m ruff check .
.venv\Scripts\python -m pytest
```

Neither needs an API key. CI runs both and builds the image after a push to GitHub.

## Evaluation

Unpack MACCROBAT2020 into `data/external/maccrobat/` (not committed), then run:

```powershell
.venv\Scripts\python -m pipelines.prepare_data
.venv\Scripts\python evaluate.py --split dev --limit 3
```

The first command validates the annotations locally and writes `dev.jsonl`, `test.jsonl` and `report.json` to
`data/processed/`. On errors it lists the reasons and writes nothing.

The second calls DeepSeek and costs money. Results are cached in `outputs/cache/`; `--fresh` ignores the cache and
`--offline` uses only the cache, so it is always free. `--agent` evaluates the full workflow (the default is a single
pass), and `--recall` adds recall to it.
The 20 dev documents are for tuning prompts; the 50 test documents are for final acceptance only.

### Final acceptance (50 test documents, prompt v4, default workflow)

Run once on 2026-12-29 with `deepseek-flash`, after the prompt had been chosen on the dev set. Do not tune against
these documents.

| Metric | Precision | Recall | F1 |
|---|---|---|---|
| Problems (diagnoses and findings) | 68.6% (842/1227) | 83.1% (842/1013) | 75.2% |
| Problems, excluding tests and lab items | 83.1% (842/1013) | 83.1% (842/1013) | 83.1% |
| Medications | 85.7% (216/252) | 86.1% (216/251) | 85.9% |
| Negation, matched items only | 93.6% (160/171) | 97.6% (160/164) | 95.5% |
| Suspected, matched diagnoses only | 37.5% (3/8) | 17.6% (3/17) | 24.0% |

- Among matched items, status accuracy is 94.0% (994/1058). Every item kept had its evidence in the note.
- **Most suspected diagnoses are still missed.** The 64% measured while improving the rule did not carry over, although 17
  cases are few. Do not rely on `suspected` to find unconfirmed diagnoses. The rule has been extended since; see
  [Suspected diagnoses](#suspected-diagnoses).
- Items that passed the checks were right 85.2% of the time, and items sent to review 39.5%.
- All 50 documents finished, in 88 model calls.

### Baseline (20 dev documents, prompt v2)

| Metric | Precision | Recall |
|---|---|---|
| Problems (diagnoses and findings) | 67.5% | 79.5% |
| Problems, excluding tests and lab items | 81.4% | 79.5% |
| Medications | 97.7% | 76.6% |

Among matched items, status accuracy is 95.0%.

"Excluding tests and lab items": the dataset labels these separately, so extracting them counts as neither right nor
wrong. Report both figures, not just the higher one.

### Full workflow (20 dev documents, prompt v2)

| Metric | Single pass | Revision (default) | Revision + recall |
|---|---|---|---|
| Problem recall | 79.5% | 80.0% | 81.9% |
| Problem precision, excluding tests and lab items | 81.4% | 82.3% | 80.4% |
| Medication recall | 76.6% | 76.6% | 76.6% |
| Medication precision | 97.7% | 97.7% | 96.6% |
| Model calls | 20 | 42 | 62 |

- "Revision (default)" is an estimate: recalled items were removed from the "Revision + recall" results, without a
  separate model run.
- Only 38.1% (8/21) of recalled items were right and none was a correct medication, so recall is off by default.
- The columns are close. Twenty documents are not enough to show that the full workflow beats a single pass.

### Suspected diagnoses

Two ways to mark them were tried:

| Approach | Result |
|---|---|
| Prompt v3, where the model sets the status | Overall F1 fell from 82.0% to 79.6% on the dev set, so it is not used |
| Rule on the evidence (used) | Does not change which items are extracted |

- The dataset marks some diagnoses as `UNCERTAIN`. In the 130 documents outside the dev and test sets, the rule finds 36
  of 56 (64%); before it learned phrases such as "suggestive of" and lists of differential diagnoses, it found 17. This is
  optimistic, because the same documents were used to improve it. On the test set it found 3 of 17.
- It also marks 22 that the dataset does not. Nearly all of them are worded as doubtful in the text ("presumed",
  "possible"), and several of the 20 it misses are not, so these marks are only a rough guide.
- It reads only the quoted evidence, so doubt expressed elsewhere in the note is missed. **A diagnosis shown as `present`
  may still be unconfirmed.**
- `evaluate.py` reports suspected diagnoses separately and counts them as `present` in the status accuracy. The dev set
  has only 3, too few to judge.
- Prompt v3 is kept for reference and can be evaluated with `--prompt v3`.

#### Hospital notes

The rule was then compared with [medspaCy](https://github.com/medspacy/medspacy) 1.3.1 (default ConText rules) on
[MIMIC-IV-Ext-EntityCoding](https://physionet.org/content/mimic-iv-ext-entitycoding/1.0.0/), which labels the status of
disorders in discharge summaries. Both read the sentence and the disorder marked by the annotators, so this measures the
rule alone, not extraction. Held-out notes, run once (257 notes, 2186 disorders, 559 labeled possible; 95% intervals
from resampling notes):

| Method | Precision | Recall | F1 |
|---|---|---|---|
| Rule before this comparison | 86.3% | 31.5% (176/559) | 46.1% (40.6 to 51.5) |
| medspaCy | 70.7% | 28.4% (159/559) | 40.6% (34.3 to 46.8) |
| **Rule now** | 84.9% | 48.1% (269/559) | **61.4%** (56.7 to 65.9) |
| Rule now or medspaCy | 76.6% | 54.6% (305/559) | 63.7% (59.4 to 67.8) |

- The rule was extended using counts from 100 other notes, where its F1 rose from 42.1% to 58.3%. It gained "could be",
  "may represent", "r/o", "cannot rule out", "likely due to", "A vs B", "likely A or B" and "?A".
- It wrongly marked 10 of 690 confirmed disorders, up from 3. On the case reports outside the test set it still finds the
  same doubtful diagnoses, with 3 more wrong marks.
- medspaCy was not tuned for these notes, while the rule now has been, so this does not show which is better in general.
- "Consistent with" was left out: it often means doubt in these notes, but usually not in case reports.
- In the 100 notes, more than half of the cases that the first rule and medspaCy both missed had no clear word of doubt
  in the sentence, so more phrases would only help so much.
- The dataset favors rare labels on purpose, so precision in everyday use will differ.

The data needs credentialed PhysioNet access and may not be shared, so it is not in this repository. The script runs
locally, calls no model and prints totals only. With the dataset unzipped in `data/external/mimic/entitycoding/`:

```powershell
py -3.11 -m venv .venv-medspacy
.venv-medspacy\Scripts\python -m pip install "spacy<3.8" PyRuSH==1.0.13 pysbd==0.3.4 jsonschema setuptools click pydantic
.venv-medspacy\Scripts\python -m pip install --no-deps medspacy==1.3.1
.venv-medspacy\Scripts\python compare_uncertainty.py --split dev
```

### ICD-10-CM codes

Suggests a code for each diagnosis with retrieval and a model (RAG). The API does this after each extraction, which adds
two model calls per 10 diagnoses. Diagnoses that are absent or belong to a relative get no code. If this step fails, the
extraction is kept and the page says that codes are missing. Without the library described below, the step is skipped.

1. The model rewrites the names in the wording of the classification, such as "ALS" to "amyotrophic lateral sclerosis".
2. A keyword search finds up to 20 candidates for the original and the rewritten names.
3. The model chooses one candidate, or none. This takes two calls for a list of diagnoses, whatever its length.
4. A program checks that the choice is a candidate, so **a code can never be made up**. It can still be the wrong one.

| Share of 130 diagnoses | train | dev, measured once |
|---|---|---|
| First result of the search alone is right | 50.8% | 54.6% |
| Right code among the 20 candidates, search alone | 76.9% | 77.7% |
| Right code among the 20 candidates, with rewriting | 89.2% | 86.9% |
| **Right code suggested** | 72.3% | **75.4%** |
| Right category suggested (first 3 characters) | 83.1% | 82.3% |
| No code suggested | 7.7% | 4.6% |

About one suggestion in five is wrong, so a person has to confirm each one. Measured with DeepSeek and the first version
of both prompts.

- Some of the errors are debatable: for "radiation proctitis" the model chose K62.7, titled "Radiation proctitis", where
  the dataset has K62.89.
- The coders could read the whole case report, for example to see what an organism caused. Here the model saw
  only the name. In a real note it would also see the sentence.
- "Mass" is a common problem: the model tends to choose a neoplasm code where the dataset has a code for a swelling.

#### The search

`pipelines/prepare_icd10.py` turns the CDC files for 2027 into a local library of 36,449 codes and 154,514 wordings:
titles, inclusion terms, the disease index and the neoplasm table. `app/repositories/codes.py` searches it by keyword
(SQLite full-text search). It also treats common pairs such as "renal" and "kidney" as the same word, and picks the code
for the left or right side when the name gives one. No model is called.

Share of 130 diagnoses whose code is among the first results:

| Sample | First 1 | First 5 | First 10 | First 20 | Same category, first 10 |
|---|---|---|---|---|---|
| train, used to improve the search | 50.8% | 69.2% | 73.8% | 76.9% | 82.3% |
| **dev, measured once** | 54.6% | 71.5% | **74.6%** | 77.7% | 80.0% |

- The diagnoses are a random sample from [CodiEsp](https://zenodo.org/records/3837305) (CC BY 4.0), case reports coded
  by professionals. The names are Spanish; the English in `data/icd10/codiesp_sample.tsv` was translated by an AI
  assistant (Claude) that was not shown the codes. Translation errors count as misses.
- With 130 diagnoses, each figure is uncertain by about 8 points either way.
- Some codes depend on the rest of the note, which the search does not see.
- Most of the misses in train use different words from the classification ("sialorrhea") or abbreviations ("ALS").
- CodiEsp uses older codes. One that has since been divided, such as R51, counts as found if one of its parts is.
- Codes that need a 7th character are returned without it. Suggestions are not meant for billing.

Download `icd10cm-table-and-index-2027.zip` from the
[CDC](https://ftp.cdc.gov/pub/Health_Statistics/NCHS/Publications/ICD10CM/2027/), put its XML files in
`data/external/icd10cm/`, then:

```powershell
.venv\Scripts\python -m pipelines.prepare_icd10
.venv\Scripts\python evaluate_codes.py --split dev
.venv\Scripts\python evaluate_codes.py --split dev --model deepseek
```

The last command calls the model and costs money. It sends only the names in the sample.

### Missed medications

Of the 26 medications missed on the dev set, about half are brand names or abbreviations of a drug that was extracted, or
words such as "the drug". The others are mostly drugs that were stopped or not given, treatments such as chemotherapy,
and anaesthesia. Prompt v4 asks for these and is now the default. Single pass on the 20 dev documents:

| Metric | v2 | v4 |
|---|---|---|
| Medication recall | 76.6% | 87.4% |
| Medication precision | 97.7% | 85.1% |
| Medication F1 | 85.9% | 86.2% |
| Problem F1, excluding tests and lab items | 80.5% | 80.1% |
| Problem F1 | 73.0% | 71.2% |

The rule set before the run was: use v4 if medication recall rises and problem F1 falls by no more than 1 point. It passes
on the figure that excludes tests and lab items, which was also used to reject v3, but not on the other one (-1.8). v4
finds more medications at the cost of more wrong ones, so overall it is a trade, not a clear gain.

## Progress

- [x] Text to JSON
- [x] Evidence checks
- [x] Evaluation script
- [x] Stage 0: locked dependencies, linting, CI
- [x] Stage 1a: evaluation data validation and preparation
- [x] Stage 1b: evaluation baseline
- [x] Stage 2: layered structure
- [x] Stage 3a: revision and human review, optional recall
- [x] Stage 3b: measured on the dev set; recall off by default
- [x] Stage 3c: suspected diagnoses marked by rule
- [x] Stage 4a: API
- [x] Stage 4b: database
- [x] Stage 4c: authentication
- [x] Stage 5: review interface
- [x] Questions about one note and across notes
- [x] Choice of model and own API keys; other providers not yet run with a real key
- [x] Stage 6: deployment, limits, monitoring and backups; tried on localhost only
- [x] ICD-10-CM code suggestions in the API and the review pages
