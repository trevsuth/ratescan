# PDF parsing and rate extraction

Scans and model comparisons use the same pipeline. A comparison runs each
selected model against the same source PDF, parser selection, extraction
settings, and optional golden record.

## 1. Read each PDF page

The API retains the uploaded PDF so citations and retries can refer back to
it. The **PDF parser** setting controls what text the extraction model sees.

| Parser | Output passed to the next stage |
| --- | --- |
| Docling (default) | Page-by-page Markdown from its layout and table models. It downloads those models on first use. RateScan currently disables OCR. |
| MarkItDown | Markdown from each page converted separately. Multi-column pages can still come back in an interleaved order. |
| pypdf | Plain text from the PDF text layer. Reading order depends on how the PDF was encoded. |

RateScan preserves the original 1-based PDF page numbers, including on
retries that read only a page range. The printed sheet number can differ from
the PDF page number. Parser logs report conversion time and readable page
counts. [PDF reader](../api/extraction.py)

## Commodity scope

Scans and comparisons can scan all commodities or select Power, Natural gas,
Sewer, or Water. Before schedule mapping, RateScan looks for explicit commodity
headings and skips sections assigned to other commodities. The source PDF and
its page numbers remain available for review. For text without a confirmed
commodity heading, Ollama must identify the selected commodity before RateScan
keeps the schedule. Range retries reuse the original selection.

Use a golden record for the selected commodity, or tag schedules in a mixed
record with `commodity`. In a scoped comparison, schedules tagged for other
commodities are excluded from scoring. Untagged schedules are assumed to apply.

## 2. Map schedules and split excerpts

The document map uses schedule headings, printed sheet numbers, and index
entries where available. It groups consecutive pages of the same schedule,
skips recognized index pages, and includes unresolved pages in extraction.
Long page ranges are batched at page boundaries.

When a page has several clear numbered headings, RateScan can split it into
one excerpt per schedule. Adjacent continuation headings stay with the
schedule they continue. A short page preamble and recognized shared provisions,
such as Grand Island's electric city dividend, can appear in each excerpt.
Ambiguous boundaries fall back to page-based batching. In Grand Island, Docling
and pypdf identify five excerpts on page 1. MarkItDown interleaves the headings
and falls back to the whole page. Each excerpt still cites page 1, and mapped
schedules on the same page can be retried separately. [Document mapping](../api/tariffs.py)

## 3. Extract and validate structured rates

RateScan sends each excerpt to Ollama twice with PDF page markers, the expected
schedule code if known, and a schema scoped to the pass:

- **Base rates** covers customer, energy, demand, lighting, and other core prices.
- **Add-ons** covers minimum bills, discounts, riders, and adjustments, including
  shared provisions carried into the excerpt.

RateScan merges the fragments by schedule, deduplicates matching charges, and
updates charge citation indices as it merges. Validation flags conflicting
amounts or tiers that share a charge type, billing unit, and applicability.
A failed pass is recorded separately and the other pass can still contribute
results. The progress count is still the number of excerpts. Where the
document map confirms an in-page heading, RateScan can fill in a missing
schedule code from that heading. For a mapped schedule with an explicit,
unambiguous service-phase statement, it can also fill in the schedule phase
and cite the original page. A conflicting extracted phase stays visible for
review. [Scan workflow](../api/workbench.py)

For seasonal tier tables, use one charge per distinct set of rates. Give each
charge a period link, define its billing months when the tariff lists them,
and write each quantity tier with its own rate. A bounded tier has a cumulative
ceiling. An open-ended tier omits the ceiling and belongs at the end of its
table. The validator reports unresolved period links, billing months that
disagree with recognized source headings, and an open-ended tier followed by
another tier. A window restricted only by billing months needs no clock times.
When a printed month heading and a complete tier table uniquely match a
charge, RateScan can attach that charge to the source period and cite the
heading. For recognized two-column energy tables priced by hours of demand,
RateScan reads both columns directly, sends their layout to the base-rate
pass, and asks that pass to extract the remaining charges. The original
table and month headings support the citations. Add-on checks flag
unsupported percentages, missing billing-basis evidence for the city
dividend and primary-metering discount, and copied base-rate tiers.

For example, Grand Island 010 has two energy charges. Both begin with the
first 300 kWh at $0.099/kWh. Additional usage is $0.079/kWh for June–October
billing and $0.061/kWh for November–May billing. A single charge linking one
combined four-tier table to both seasons loses the association between the
rate and its season. [Grand Island golden record](../data/documents/GrandIslandGoldenRecord.json)

## 4. Interpret the results

Exact charge matches compare the charge type, value, billing unit, effective
phase, linked periods, and ordered tiers. Independent scores measure numeric
rates, tier boundaries, and charge periods against the reference. Charge
periods compare resolved windows. Equivalent windows can match even when
their display labels differ. A whole-month window can also specify all seven
days, all-day clock times, or dates that span those same entire months.
A missing link or an undefined period still receives no period credit.
[Golden-record scoring](../api/golden.py)

| Symptom | Where to look |
| --- | --- |
| Blank pages or scrambled headings | Check the parser output and document map. Try another parser on the same PDF. |
| A dense page remains in one excerpt | Check whether the parser preserved clear schedule headings and continuation boundaries. |
| Output token limit or Ollama HTTP error | Check API and Ollama logs for the affected model and excerpt. |
| Correct rates with low exact scores | Review billing units, tier boundaries, and which periods each charge links to. |

Use `docker compose logs -f api` to follow parser and extraction diagnostics.
Uvicorn's `--log-level debug` adds per-page character counts. See the
[model comparison guide](model-comparison.md) for the workbench workflow.
The [container memory investigation](container-memory.md) records the
runner-load failure baseline and the next memory experiments.

## What to look for in new tariffs

Save a representative excerpt when a tariff exposes a recurring ambiguity or
a billing-significant error. Add a schema constraint when the source clearly
supports it, then check it against tariffs that express the same rule using
different conventions. Keep examples of billing months, date ranges, and
time-of-use windows in that review.
