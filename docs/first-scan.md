# Review your first scan

Start the workbench and install an extraction model using the
[quick start](../README.md#quick-start). Download the
[one-page LG&E residential tariff excerpt](examples/lge-residential-excerpt.pdf).
It contains PDF page 5, printed Sheet No. 5, from the
[included rate book](../data/documents/LGE-Electric-Rates-010126.pdf).

1. Open **Scans**, choose an installed model and the excerpt, and leave
   **Validate extraction** selected. Select **Run scan**.
2. When the run finishes, open it in **Scan history** and select
   **Standard Rate RS** under **Parsed schedule**. The source viewer shows
   page 1 because the uploaded excerpt has one page.
3. Expand **Source citations** and select the page button beside a charge
   citation. Compare the charge amount and unit with the **RATE** section
   on the PDF. Check the **AVAILABILITY** section for the single-phase
   requirement.

| Charge | Amount to verify |
| --- | --- |
| Basic Service Charge | $0.45 per day |
| Total Energy Charge | $0.10838 per kWh |

The energy row lists infrastructure and variable components of $0.07161
and $0.03677 per kWh. Verify the extracted energy charge against the
**Total** column.

## Investigate a validation finding

Expand **Automated validation** when it reports an issue. In the example run,
the energy citation joined the column headings directly to the total and
RateScan could not find that quote on page 1. The PDF places the amounts
on the following line. Open the citation and check the total against the
source even when the quote check fails. Findings and extracted values can
vary across runs.

Use **Edit** beside a charge if its value, unit, or applicability needs
correction. For example, check the phase against the PDF before saving a
phase correction. After reviewing the schedule and any corrections, select
**I reviewed and approve this revision**. A later edit creates a revision
that needs its own approval.

To evaluate how two extraction models handle the same page, follow the
[model comparison guide](model-comparison.md).
