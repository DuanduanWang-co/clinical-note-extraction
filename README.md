# Clinical Note Extraction with Evidence Checks

Uses DeepSeek to extract diagnoses, medications, allergies and abnormal findings from English clinical
notes, and checks that each item is supported by the text.

> For learning and demonstration only, not for clinical decisions. The sample note is fictional.
> Notes are sent to DeepSeek's external API. Do not submit real patient data.

Only English notes are supported.

## Setup

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
copy .env.example .env   # then fill in DEEPSEEK_API_KEY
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
and enter the key. Submitting a note calls DeepSeek and costs money.

| Endpoint | Purpose |
|---|---|
| `POST /v1/extractions` | Submit `{"note": "..."}`; returns 202 and an id |
| `GET /v1/extractions` | List notes, newest first; `?unreviewed=true` keeps only results not signed off |
| `GET /v1/extractions/{id}` | Note and status: `queued`, `running`, `succeeded` or `failed`; includes the result when done |
| `POST /v1/extractions/{id}/items/{item_id}/review` | Reviewers: `confirm`, `edit`, `remove` or `reset` one item |
| `POST /v1/extractions/{id}/items` | Reviewers: add an item the model missed |
| `POST /v1/extractions/{id}/complete` | Reviewers: sign off the review |
| `GET /v1/me` | Name and role of the key's owner |
| `GET /health` | Whether the service is running |

- Two notes run at a time and up to 20 wait; beyond that the API returns 503. Notes are limited to 20,000 characters.
- **There is no HTTPS yet, so use it locally only.** Do not expose it with `--host`: keys and notes travel in plain text.
- Every result records the model and prompt versions used.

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

Sign in with an access key; it is kept only until the browser tab is closed. The note is on the left and the items are
on the right. Selecting an item highlights its evidence everywhere it appears in the note.

- Items that need a decision come first, but every item can be changed: passing the automatic check does not mean an
  item is right.
- Reviewers can confirm, edit, remove, undo and add items. Evidence must be a quote from the note.
- The model's output is never overwritten. Every action is recorded with the reviewer and the time.
- A review can be signed off once nothing is waiting for a decision. Any later change reopens it.
- Users who are not reviewers see the same pages, read-only. Notes are submitted through the API for now.
- If two reviewers change the same item, the later change applies; both stay in the history.

### Database

Notes, progress, results and reviews are stored in the SQLite file `data/app.db` (not committed). Set `DATABASE_PATH` in
`.env` to move it.

- Results survive a restart, and waiting jobs continue (this calls DeepSeek).
- Jobs that were running are marked as failed and not rerun, to avoid paying twice. Submit them again if needed.
- Only one service can run at a time; a second one fails to start. Do not use `--workers`. Stop the service before
  backing up the file.
- **Notes are stored in plain text and never deleted automatically.** To clear everything, including users, stop the
  service and delete `data/app.db`.
- To change the schema, append to `MIGRATIONS` in `app/repositories/store.py`. Databases are upgraded at startup and
  other data is kept.

## Code layout

```text
main.py / evaluate.py    entry points
manage.py                manage users and access keys
app/api/                 HTTP API: request and response formats, routes
app/web/                 review pages (plain HTML, CSS and JavaScript, no build step)
app/workflows/           extract -> check evidence -> revise -> human review (recall optional); background jobs
app/repositories/        database access
app/services/            extraction, evidence checks, suspected diagnoses, keys
app/providers/           model calls; the only place that may import openai (enforced by ruff)
app/core/                settings and prompt loading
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
5. **Human review**: items that still fail are marked `[review]` or `[no evidence]`.

The model may drop an item only if its evidence is made up, and dropped items are listed. If a later step fails, the
results so far are kept with a notice.

**Recall** (asking once more for missed items, after the evidence check) is off by default. Turn it on with
`--recall`; recalled items are marked `[recalled]` and always go to human review. The results below show why it is off.

## Checks

```powershell
.venv\Scripts\python -m ruff check .
.venv\Scripts\python -m pytest
```

Neither needs an API key. CI runs both after a push to GitHub.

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

### Baseline (20 dev documents, prompt v2)

| Metric | Precision | Recall |
|---|---|---|
| Problems (diagnoses and findings) | 67.5% | 79.5% |
| Problems, excluding tests and lab items | 81.4% | 79.5% |
| Medications | 97.7% | 76.6% |

Among matched items, status accuracy is 94.8%.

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
| Rule on the evidence, with prompt v2 (used) | Does not change which items are extracted |

- The rule was first tried on 710 annotated diagnosis mentions in the 130 documents outside the dev and test sets. It
  marked 22, of which 21 were right on manual reading, and missed about as many. It was then extended with common
  phrases it had missed, and now marks 32. That second figure is optimistic, because the same documents were used to
  improve the rule.
- It reads only the quoted evidence, so doubt expressed elsewhere in the note is missed.
- The dataset does not label suspected diagnoses, so evaluation scores `suspected` as `present`.
- Prompt v3 is kept for reference and can be evaluated with `--prompt v3`.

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
- [ ] Stage 6: deployment and monitoring
