# RateScan architecture

RateScan extracts structured utility rates from text-based tariff PDFs. It
records available page citations, the prompt version, and the selected model
so reviewers can check extracted values against the source. See the
[README](../README.md) for setup and workbench instructions.

## Running services

Docker Compose starts four services.

| Service | Responsibility |
| --- | --- |
| React and Nginx | Serve the workbench on port 3000 and forward `/api/` requests to FastAPI. |
| FastAPI | Accept uploads, coordinate inference, expose progress, and handle comparison and review requests. |
| MongoDB | Store document metadata, scan and comparison records, and source PDFs in GridFS. |
| Ollama | Manage the local model library and run extraction and judge prompts. |

A single API process coordinates one scan or model comparison at a time.
Progress and saved results remain available after restart. An in-flight run
is reported as interrupted when the API stops tracking it. To retry, start
a new run with the PDF.

## Scan workflow

The [PDF parsing guide](pdf-parsing.md) details parser behavior, schedule
boundaries, and evidence checks.

1. The API hashes the uploaded PDF, records the document metadata, and saves the
   source PDF in GridFS.
2. The scanner reads the PDF text and maps schedule boundaries using index
   entries, printed sheet numbers, and page headings. It flags unresolved
   ranges for review and still includes them in extraction.
3. Ollama extracts structured rates from bounded excerpts. The API assembles
   excerpts into schedules, checks the output schema, and runs optional
   evidence validation. Automated validation is on by default.
4. Users review the source PDF and parsed schedules side by side. Corrections
   create new schedule revisions, and approvals apply to a specific revision.

## Storage and review

| Storage | Contents |
| --- | --- |
| `documents` | Scan upload metadata keyed by the PDF's SHA-256 content hash. |
| `scans` | Progress, document maps, extracted schedules, validation findings, and review history. |
| `benchmarks` | Comparison settings, optional golden record, PDF reference for new comparisons, and comparison metadata. Per-model scan records carry the comparison ID. |
| GridFS | Source PDF bytes. Range retries share the original source reference. |

The API serves retained PDFs with byte-range support for the browser viewer.
Some older records predate PDF retention and can still display saved results.
A charge correction creates a new schedule revision, while the earlier
revision and its review history remain available.

## Model comparisons

Comparisons run two to four installed models sequentially against the same
document with shared extraction settings. Diagnostic counts describe what
each run returned and flagged. A golden record provides verified expected
values for scoring.

- Schedules match by normalized code or an unambiguous normalized name
  fallback. Charge matching counts duplicate rows individually and checks
  type, value, unit, effective phase, linked periods and windows, and tiers.
- A subset reference counts reported charges within matched schedules.
  A complete-document reference also counts reported schedules and charges
  outside the reference.
- Pairwise review aligns schedules and groups charges by type, phase, and
  linked periods. It pairs exact rows first and displays ambiguous
  remaining rows separately.
- The judge receives anonymized sides and excerpts from cited PDF pages.
  RateScan checks the returned quotes against those excerpts and marks
  unsupported verdicts uncertain. Judging leaves reference scores and human
  approvals intact.

## Planned restart recovery

Use MongoDB to persist scan jobs and recover them after process restarts:

- Save the job, PDF reference, model, prompt version, validation settings, and
  any selected page range before work begins.
- Claim runnable jobs with an atomic update and a renewable lease. A recovery
  process can claim expired jobs. Include a claim identifier on writes so a
  former owner cannot save results after another process takes over.
- Persist the document map and checkpoint completed excerpts. Store each
  checkpoint with a stable job and excerpt identifier so retrying a write
  cannot duplicate results. Resume from the first incomplete excerpt and
  preserve completed schedule revisions.
- Persist stop requests separately from interruptions. Keep deliberately
  stopped jobs out of automatic recovery.

Start with one executor to match the local inference capacity. It can run in
a separate process when independent API and worker restarts are useful.
