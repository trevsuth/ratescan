# RateScan architecture

RateScan extracts structured utility rates from text-based tariff PDFs. It
keeps page citations, the prompt version, and the selected model with the
results so users can check the extracted values against the source.

## Running services

Docker Compose starts the React workbench, FastAPI, MongoDB, and Ollama. The
workbench sends requests to FastAPI through its frontend service. FastAPI
manages uploads, scanning, review, and comparison runs. Ollama performs model
inference, and MongoDB stores scan data.

The API runs one scan or model comparison at a time in its own process. Scan
progress and saved results remain available after an API restart. An in-flight
scan is marked interrupted, and recovery currently requires starting another
scan.

## Scan workflow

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

The `documents` collection stores upload metadata keyed by content hash.
The `scans` collection stores progress, the document map, results, and review
history. Model comparisons use the same extraction pipeline and validation
settings for each model. The `benchmarks` collection stores comparison
metadata and links the model runs by comparison ID.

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
