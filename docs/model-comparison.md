# Compare models with a golden record

Use the [LG&E residential tariff excerpt](examples/lge-residential-excerpt.pdf)
and its [verified golden record](examples/lge-residential-golden.json).
The reference covers the single schedule on the excerpt, with two flat
charges and single-phase service. The [scan walkthrough](first-scan.md)
shows where to verify those values in the source. Use the one-page PDF
with this reference because it sets `complete_document` to `true`.

1. In **Model Administration**, download at least two models.
2. Under **Model comparison**, select two to four installed models, upload
   the excerpt as **Comparison PDF**, and attach the JSON as **Golden record
   (optional)**.
3. Start the comparison and open the finished run under **Comparison history**.

## Read the reference scores

| Count | What it measures |
| --- | --- |
| Matched / expected schedules | How many reference schedules the model found. |
| Matched / reported schedules | How many schedules the model reported that match the reference. This ratio appears for complete-document references. |
| Matched / expected charges | How many reference charges the model reproduced. |
| Matched / reported charges | How many counted output charges match the reference. |

For example, a model that reports the correct schedule with one matching
charge, one incorrect charge, and one extra charge scores **1/2** against
expected charges and **1/3** against reported charges. A charge match checks
the amount, normalized unit text, effective phase, linked time periods
and windows, and tiers. For this example, a missing phase can prevent a
charge match even when the amount is correct.

With a complete-document reference, extra schedules and their charges
count in the reported totals. For a reference covering a subset of a larger
rate book, set `complete_document` to `false`. Reported charge counts then
include every output charge within the matched schedules, including extra
rows in those schedules.

## Review a disagreement

Choose **Model A** and **Model B** with completed or partial results and
select **Show differences**. Open a citation to check the disputed value in
the PDF. For a difference with source evidence, select an installed **Judge
model**, then choose **Judge difference** on the row. RateScan asks for
confirmation if the judge also produced one of the comparison outputs.

Read the verdict alongside its cited excerpts. RateScan marks verdicts
uncertain when it cannot verify their supporting quotes. The verdict is
advisory. Use the source PDF to decide whether a value needs correction.
Reference scores and manual approvals remain independent of the verdict.
