from pathlib import Path
from unittest import TestCase

from pypdf import PdfReader

from api.tariffs import (
    document_map,
    extraction_ranges,
    preserve_base_peak_periods,
    preserve_phase_charges,
    validate_schedule,
)
from poc.poc_extract import Schedule

SAMPLE = (
    Path(__file__).resolve().parents[1] / "data/documents/LGE-Electric-Rates-010126.pdf"
)


class TariffTests(TestCase):
    @classmethod
    def setUpClass(cls):
        with SAMPLE.open("rb") as file:
            reader = PdfReader(file)
            cls.pages = [page.extract_text() for page in reader.pages[:23]]

    def test_lge_map_keeps_continuations_and_accounts_for_all_pages(self):
        mapping = document_map(self.pages)
        self.assertEqual(
            [
                (item["page_start"], item["page_end"])
                for item in mapping
                if item["code"] == "GTOD-Demand"
            ],
            [(19, 20)],
        )
        self.assertEqual(
            [
                page
                for item in mapping
                for page in range(item["page_start"], item["page_end"] + 1)
            ],
            list(range(1, 24)),
        )
        self.assertEqual(mapping[1]["kind"], "non_schedule")
        self.assertIn((18, 19), list(extraction_ranges(self.pages, mapping)))
        self.assertTrue(
            next(item for item in mapping if item["code"] == "GTOD-Demand")[
                "index_start"
            ]
        )

    def test_unmarked_pages_are_still_submitted_for_extraction(self):
        pages = [
            "unfamiliar cover",
            "General Index",
            "Standard Rate   RS",
            "first continuation",
        ]
        self.assertEqual(
            list(extraction_ranges(pages, document_map(pages))),
            [(0, 0), (2, 2), (3, 3)],
        )

    def test_gtod_demand_recovers_phases_and_three_peak_windows(self):
        schedule = Schedule(
            schedule_name="GTOD-Demand",
            eligibility={"summary": ""},
            charges=[],
            citations=[],
        )
        preserve_phase_charges(schedule, self.pages, 18, 19)
        preserve_base_peak_periods(schedule, self.pages, 18, 19)
        self.assertEqual(
            [
                (charge.value, charge.applicability.phase)
                for charge in schedule.charges
                if charge.type == "customer"
            ],
            [(1.16, 1), (1.85, 3)],
        )
        self.assertEqual(
            [
                (charge.value, charge.applicability.periods)
                for charge in schedule.charges
                if charge.type == "demand"
            ],
            [(5.37, ["Base"]), (11.75, ["Peak"])],
        )
        peak = next(period for period in schedule.periods if period.name == "Peak")
        self.assertEqual(
            [(window.start, window.end) for window in peak.windows],
            [("13:00", "17:00"), ("06:00", "10:00"), ("18:00", "22:00")],
        )
        self.assertTrue(all(window.source.page == 20 for window in peak.windows))
        self.assertEqual(
            validate_schedule(schedule.model_dump(), self.pages, 18, 19)["status"],
            "passed",
        )
        schedule.citations[0].snippet = "This quote was fabricated."
        self.assertEqual(
            validate_schedule(schedule.model_dump(), self.pages, 18, 19)["status"],
            "issues",
        )

    def test_map_bridges_unheaded_continuation_and_flags_shared_page(self):
        pages = [
            "Standard Rate   RS",
            "Conditions on a page without a heading",
            "Standard Rate   RS",
            "Standard Rate   RS\nStandard Rate   GS",
        ]
        mapping = document_map(pages)
        self.assertEqual(
            mapping[0],
            {"kind": "schedule", "code": "RS", "page_start": 1, "page_end": 3},
        )
        self.assertEqual(mapping[1]["headings"], ["RS", "GS"])
        self.assertEqual(mapping[1]["kind"], "unresolved")

    def test_index_uses_printed_sheet_not_pdf_page_number(self):
        pages = [
            "Table of Contents\nEV Electric Vehicle Service    40\nGS General Service    41",
            "utility\nOriginal Sheet No. 40\nElectric Vehicle pricing",
            "Revised Sheet No. 41\nRate Schedule PS\nPower Service pricing",
        ]
        mapping = document_map(pages)
        self.assertEqual(mapping[1]["code"], "EV")
        self.assertTrue(mapping[1]["index_start"])
        self.assertEqual(mapping[2]["kind"], "unresolved")
        self.assertEqual(
            mapping[2]["boundary_note"], "Index and page heading disagree."
        )

    def test_schedule_assembly_keeps_continuation_windows_and_remaps_citations(self):
        from api.tariffs import assemble_schedules

        fragments = [
            {
                "schedule_name": "EV Service",
                "schedule_code": "EV",
                "eligibility": {"summary": "Available to EV customers."},
                "charges": [{"type": "energy", "value": 0.12, "unit": "$/kWh"}],
                "citations": [
                    {"field": "charges[0].value", "page": 1, "snippet": "$0.12"}
                ],
            },
            {
                "schedule_name": "EV continuation",
                "eligibility": {"summary": ""},
                "charges": [
                    {
                        "type": "demand",
                        "value": 4,
                        "unit": "$/kW",
                        "applicability": {"periods": ["Peak"]},
                    }
                ],
                "periods": [
                    {
                        "name": "Peak",
                        "windows": [
                            {
                                "start": "17:00",
                                "end": "20:00",
                                "source": {
                                    "field": "periods",
                                    "page": 2,
                                    "snippet": "17:00–20:00",
                                },
                            }
                        ],
                    }
                ],
                "citations": [
                    {"field": "charges[0].value", "page": 2, "snippet": "$4"}
                ],
            },
        ]
        pages = ["Energy $0.12", "Peak $4 from 17:00–20:00"]
        section = {"kind": "schedule", "code": "EV", "page_start": 1, "page_end": 2}
        result = assemble_schedules(fragments, section, pages)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["citations"][-1]["field"], "charges[1].value")
        self.assertEqual(validate_schedule(result[0], pages, 0, 1)["status"], "passed")

    def test_reconciliation_reports_missing_phase_and_peak_window(self):
        schedule = Schedule(
            schedule_name="GTOD-Demand",
            eligibility={"summary": ""},
            charges=[],
            citations=[],
        )
        preserve_phase_charges(schedule, self.pages, 18, 19)
        preserve_base_peak_periods(schedule, self.pages, 18, 19)
        schedule.charges[0].applicability.phase = 3
        schedule.charges.pop(1)
        schedule.periods[-1].windows.pop()
        issues = validate_schedule(schedule.model_dump(), self.pages, 18, 19)["issues"]
        self.assertTrue(any("3-phase" in issue for issue in issues))
        self.assertTrue(any("specifies 1-phase" in issue for issue in issues))
        self.assertTrue(any("18:00–22:00" in issue for issue in issues))
