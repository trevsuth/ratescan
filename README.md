# RateScan

RateScan extracts utility rate schedules and charges from text-based tariff
PDFs using locally hosted Ollama models. Use the browser workbench to trace
extracted values to the source, correct charge rows, and compare models on
the same rate book.

![RateScan workbench with a completed scan of an LG&E residential tariff excerpt](docs/images/scan-workbench.jpg)

## Quick start

The browser workbench requires Docker with Compose v2. Compose starts the
React frontend, FastAPI, MongoDB, and CPU-only Ollama.

1. Start the stack from the repository root.

   ```bash
   docker compose up --build --wait
   ```

2. Open [RateScan](http://localhost:3000). In **Model Administration**, enter
   an Ollama model tag and download it. The Compose default is
   `qwen2.5:7b-instruct`. Set `OLLAMA_MODEL` in the repository's `.env` to
   change that default.
3. Open **Scans**, select an installed model, choose a text-based PDF, and
   select **Run scan**. Try the [included LG&E rate book](data/documents/LGE-Electric-Rates-010126.pdf).
   Uploads can contain up to 500 pages and 30 MB.

With `just` installed, `just up` runs the same startup command. Use
`just check` to check MongoDB, Ollama, and the API, `just ollama-list` to list
installed models, and `just logs-ollama` to follow inference logs. Run
`just` to list all recipes.

## Review a scan

Follow the [first-scan walkthrough](docs/first-scan.md) to verify charges
and investigate a validation finding on a one-page LG&E tariff excerpt.

RateScan maps the PDF using index entries, printed sheet numbers, and page
headings. It flags unresolved ranges and still attempts extraction on those
pages. Automated validation is enabled by default. It checks cited amounts
and compares recognized charge rows and time windows with the assembled
schedule.

- Open a result to review the source PDF beside the extracted schedule.
  Select a citation or enter a PDF page number to navigate the source.
- Use **Edit** on a charge row to correct its type, amount, unit, structure,
  phase, applicable periods, or notes. Saving creates a new revision. An
  approval applies to the revision you reviewed.
- Retry a mapped range from the document map. The retry uses the original
  scan's model.
- Use **Stop scan** to keep saved results and mark an active scan **Stopped**.
  Use **Delete scan** to permanently remove a finished scan and its review
  history. A source shared with another run is retained while it is referenced.

MongoDB retains source PDFs and review history for new scans. Older results
may lack a stored PDF. If the API restarts during a scan, saved results
remain available and you can upload the PDF again to retry.

## Compare extraction models

The [model comparison guide](docs/model-comparison.md) includes a verified
golden record and examples of how to interpret the scores.

In **Model Administration**, choose two to four installed models under
**Model comparison**, upload a PDF, and start the comparison. RateScan runs
the models sequentially with the same input, prompt settings, and validation.

Scans and model comparisons offer the same **PDF parser** options.
See the [PDF parsing guide](docs/pdf-parsing.md) for how RateScan reads pages,
maps schedules, validates extracted rates, and scores comparisons.
Select **Commodity** on either form to limit extraction to Power, Natural gas,
Sewer, or Water. The default is **All commodities**.
**Docling** is the default and reconstructs the layout and tables of text-based
PDFs. It downloads its layout and table models on first use. **MarkItDown**
converts each page to Markdown, and **pypdf** extracts plain text.
RateScan preserves the original PDF page numbers for citations with all three.
Use `docker compose logs -f api` to see parser timing, readable page counts,
empty pages, and parse failures by job ID. Uvicorn's `--log-level debug`
adds per-page character counts.
When several clearly numbered schedules share a page, RateScan extracts them
separately and keeps their original PDF page numbers. The document map lets
you retry each of those schedules individually.

Comparison history reports elapsed time, excerpts attempted and planned,
extraction errors, validation findings, unresolved ranges, schedule and charge
counts, and amount citation counts. Timing includes model loading when needed
and can vary with the Ollama cache.

Upload an optional verified golden-record JSON file up to 1 MB to score
extracted schedules and charges. Download the
[example reference](frontend/public/golden-record.example.json) from the
comparison form. A subset reference scores its listed schedules and counts
every reported charge within those schedules. Set `complete_document` to
`true` when the reference covers the entire PDF so the counts also include
extra schedules and charges elsewhere in the document.

Use `limit`, `basis`, and `value` for each tier. A `bounded` tier has a cumulative
`upper_bound`. An `open_ended` tier omits the bound. The basis is the quantity measured,
such as `kWh`, and the charge unit is its billing basis, such as `per kWh`.
The comparison reports numeric rate, tier boundary, and charge period matches
independently alongside exact charge matches.

When reviewing more tariffs, note recurring ambiguities and save representative
examples. Add schema constraints when the source gives a clear answer and the
constraint addresses a repeated or billing-significant error. Check each change
against tariffs that express the same rule differently, such as billing months,
calendar dates, and time-of-use windows.

Open a finished comparison, choose **Model A** and **Model B** with completed
or partial results, and select **Show differences**. A golden record adds
match, mismatch, and omission labels where applicable. An installed **Judge
model** can evaluate an individual difference using excerpts from the saved
PDF. Confirm the selection if the judge participated in the comparison.
Judge verdicts are advisory. Older comparisons without a saved PDF can
display differences and need a rerun to enable judging.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| No installed model appears under **Scans** | Download a model in **Model Administration** and wait for it to finish. Run `just ollama-list` or `docker compose exec -T ollama ollama list` to check what is installed. |
| The PDF has no selectable text | Try selecting and copying a charge from the PDF. If the page is an image, use a text-based source or run OCR before uploading it. |
| The scan was interrupted after an API restart | Check that [API readiness](http://localhost:8000/readyz) succeeds, then upload the PDF again. Open the earlier scan in history to review any saved results. |

## API and development

Open [Swagger UI](http://localhost:8000/docs) or download the
[OpenAPI schema](http://localhost:8000/openapi.json) with the stack running.

| Endpoint | Purpose |
| --- | --- |
| `GET /healthz` | Check API liveness. |
| `GET /readyz` | Check MongoDB connectivity. Returns HTTP 503 when MongoDB is unavailable. |
| `GET /v1/documents/{doc_id}` | Look up upload metadata using the scan's document ID, including its `sha256:` prefix. |

For host development, use Python 3.13 or newer with `uv` and Node.js 22
with npm. Run the API with `uv run --locked uvicorn api.main:app` and set
`MONGO_URI`, `OLLAMA_URL`, or `OLLAMA_MODEL` to override local defaults.

```bash
uv run --locked coverage run -m unittest discover -s tests
uv run --locked coverage report
npm --prefix frontend ci --ignore-scripts
npm --prefix frontend run build
npm --prefix frontend test
```

CI enforces 80% Python coverage with branch measurement enabled and 80%
frontend coverage for lines, statements, functions, and branches. It also
checks Python lint and formatting, validates Compose, and reports high and
critical Trivy findings for the application images. Eligible runs upload
coverage to SonarQube Cloud when `SONAR_ORGANIZATION`, `SONAR_PROJECT_KEY`,
and the `SONAR_TOKEN` secret are configured.

See the [architecture overview](docs/architecture.md) for storage, model
comparison, and the restart recovery design.

## License

TBD.
