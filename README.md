# RateScan

RateScan extracts **structured utility rate schedules** from **text-based PDF tariff documents** using **self-hosted LLMs (Ollama, CPU-only)**. It is designed for traceable, reproducible extractions where every extracted field is backed by a source snippet.

## Status

The FastAPI service exposes liveness, MongoDB readiness, and document metadata written by the extraction POC. The React workbench runs scans through the API. A separate worker and JetStream job flow are planned in [the architecture overview](docs/architecture.md).

## What’s Here

- `frontend/`: React workbench for model setup, scans, and results.
- `api/`: FastAPI service and local scan execution.
- `poc/poc_extract.py`: End-to-end proof of concept that ingests a PDF, detects likely schedule pages, calls Ollama, validates output, and writes artifacts to MongoDB.
- `scripts/ollama_generate.py`: Small CLI helper for calling Ollama’s `/api/generate` endpoint.
- `docs/architecture.md`: The intended production architecture and data flow.
- `data/documents/`: Sample PDF(s) for development.
- `justfile`: Operational recipes for local infra and POC runs.

## Requirements

- Python `>= 3.13`
- Docker + Docker Compose v2
- Ollama (via Docker) for local CPU inference
- MongoDB (via Docker)
- Optional but recommended: `uv` and `just`

## Browser workbench

Run `just up` and open [RateScan](http://localhost:3000). Download the default
Ollama model from the workbench, choose a text-based tariff PDF, then select
**Run scan**. RateScan first maps the PDF, then extracts rates from mapped
schedules and unresolved pages. The map matches index entries to printed sheet
numbers when possible and records disagreements with page headings. It accounts
for every page and highlights
ranges without confirmed boundaries. Automated validation is on by default and
can be disabled for a scan. It checks cited amounts and compares recognized rate
rows and time windows with the assembled schedule.

Review the saved PDF and extracted schedule side by side. Select a citation to
jump to its source page, or enter a PDF page number. Approving a schedule records the approval on that exact
revision. Use **Edit** on a charge row to change its type, amount, unit,
structure, phase, applicable periods, or notes. Saving a correction keeps the
earlier revision and requires a new approval. You can retry an individual mapped
range from the document map. Use **Delete scan** on a finished scan to permanently
remove its results and review history. A source PDF shared with another scan is
retained until its last scan is deleted.
MongoDB retains the source PDF, results, validation findings, and review history
for new scans. Older scans remain readable and may lack a stored PDF.

The local stack runs one scan at a time. Uploads are limited to 30 MB and 500
pages. Schedule boundaries are heuristic. Long mapped schedules may be extracted in
multiple excerpts, then assembled into a schedule for validation and review. Ollama runs locally in its own container. Set `OLLAMA_MODEL` in
`.env` to change the configured model before running `just up`. Review extracted
values against the PDF. If the API restarts during a scan, upload the PDF again
to retry. The repository includes a sample rate book at
`data/documents/LGE-Electric-Rates-010126.pdf`.

### Stop a scan

Select **Stop scan** on an active scan. RateScan stops submitting work and keeps
the schedule results it has already saved. The scan remains in history as
**Stopped**.

### Compare models

Open **Model comparison**, select two to four installed Ollama models, and
upload one text-based tariff PDF. Download additional models by name or tag
from the same tab. RateScan runs the models sequentially with the same PDF,
prompt settings, and automated validation.

Comparison history shows each model's elapsed time, excerpts attempted and
planned, extraction errors, validation findings, unresolved ranges, and schedule
and charge counts. The elapsed time includes model loading when required.
Cached models can affect timings. Counts and validation findings are useful
for comparison, but accuracy still needs a review against the source tariff.

## Quick Start (POC)

1. Start POC infrastructure (Mongo, NATS, Ollama):

```bash
just poc-up
```

2. Pull an Ollama model (example):

```bash
just ollama-pull qwen2.5:7b-instruct
```

3. Run the POC against the sample PDF:

```bash
just poc
```

This writes documents to MongoDB and logs extraction details to stdout.

## POC Environment Variables

- `MONGO_URI` (default `mongodb://localhost:27017/ratescan`)
- `OLLAMA_URL` (default `http://localhost:11434`)
- `OLLAMA_MODEL` (default `qwen2.5:7b-instruct`)
- `UTILITY_NAME` (default `unknown_utility`)
- `LOG_LEVEL` (default `INFO`)

## Useful Recipes

- `just poc` – Run the POC on the sample PDF
- `just poc-file <path>` – Run the POC on a custom PDF
- `just ollama-list` – List installed Ollama models
- `just logs-ollama` – Tail Ollama logs

Run `just` with no args to see the full recipe list.

## Local API

```bash
docker compose up --build -d api
just check-api
```

Open [Swagger UI](http://localhost:8000/docs) and
[the OpenAPI schema](http://localhost:8000/openapi.json).

| Route | Behavior |
| --- | --- |
| `GET /healthz` | Reports API liveness regardless of MongoDB availability. |
| `GET /readyz` | Pings MongoDB and returns HTTP 503 if the ping fails. |
| `GET /v1/documents/{doc_id}` | Returns the document ID and ingestion timestamp. Returns HTTP 404 for an unknown ID. |

To look up the sample document after running the POC, use the ID logged by the
script, including its `sha256:` prefix. To run the API on the host against a
running MongoDB instance, use `uv run --locked uvicorn api.main:app`. Set
`MONGO_URI` to override the default `mongodb://localhost:27017/ratescan`.

## Continuous integration

CI requires at least 80% coverage for the Python application and CLI scripts
measured with branch coverage enabled. React separately requires at least 80%
line, statement, function, and branch coverage across `frontend/src`.

Run the same checks locally:

```bash
uv run --locked coverage run -m unittest discover -s tests
uv run --locked coverage report
npm --prefix frontend ci --ignore-scripts
npm --prefix frontend test
```

GitHub Actions runs Python lint, formatting, and tests with coverage, builds and tests the
React frontend, validates Compose configuration, and reports high and critical
Trivy findings for both application images. SonarQube Cloud analysis runs when
`SONAR_ORGANIZATION` and `SONAR_PROJECT_KEY` are configured as repository
variables and `SONAR_TOKEN` is configured as a repository secret. For eligible
runs, the workflow sends Python and React coverage to SonarQube Cloud.

## Documentation

See `docs/architecture.md` for the detailed system design, data flow, and queue model.

## License

TBD.
