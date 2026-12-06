from pathlib import Path
from unittest import TestCase

from pypdf import PdfReader

from api.commodities import commodity_pages
from api.extraction import Schedule
from api.tariffs import (
    assemble_schedules,
    document_map,
    extraction_ranges,
    preserve_base_peak_periods,
    preserve_phase_charges,
    validate_schedule,
)

SAMPLE = (
    Path(__file__).resolve().parents[1] / "data/documents/LGE-Electric-Rates-010126.pdf"
)


class TariffTests(TestCase):
    def test_service_phase_fallback_requires_unambiguous_service_language(self):
        section = {
            "kind": "schedule",
            "code": "010",
            "page_start": 2,
            "page_end": 2,
            "split_by_schedule": True,
        }
        fragment = {
            "schedule_name": "Residential",
            "schedule_code": "010",
            "eligibility": {"summary": ""},
            "charges": [{"type": "customer", "value": 14}],
            "citations": [],
        }
        quote = "Available in single phase"
        pages = [
            "Another schedule offers three-phase service.",
            f"{quote}, through a single meter.",
        ]
        schedule = assemble_schedules([fragment], section, pages)[0]
        self.assertEqual(schedule["service_phase"], 1)
        self.assertEqual(
            schedule["citations"],
            [{"field": "service_phase", "page": 2, "snippet": quote}],
        )
        for text in (
            "Single-phase motors are allowed.",
            "Service is not available in single phase.",
            "Available in three or single phase.",
            f"{quote}. Three-phase service is also available.",
        ):
            with self.subTest(text=text):
                self.assertIsNone(
                    assemble_schedules([fragment], section, ["", text])[0][
                        "service_phase"
                    ]
                )
        pages[1] = (
            "Service shall be supplied at a nominal voltage of 480 Volts, three-phase only."
        )
        self.assertEqual(
            assemble_schedules([fragment], section, pages)[0]["service_phase"], 3
        )
        fragment["service_phase"] = 1
        schedule = assemble_schedules([fragment], section, pages)[0]
        self.assertEqual(schedule["service_phase"], 1)
        self.assertIn(
            "service_phase: the service statement specifies 3-phase service.",
            validate_schedule(schedule, pages, 1, 1)["issues"],
        )

    def test_commodity_filter_preserves_page_numbers_and_skips_other_sections(self):
        pages = [
            "## ELECTRIC RATE SCHEDULE\n010, RESIDENTIAL SERVICE\nPower prices",
            "More power prices\n## WATER RATE SCHEDULE\nWater prices",
            "Water continuation\n## SEWER RATE SCHEDULE\nSewer prices",
        ]
        scoped, trusted, excluded = commodity_pages(pages, "power")
        self.assertEqual(trusted, {1, 2})
        self.assertEqual(excluded, {3})
        self.assertEqual(scoped[1].strip(), "More power prices")
        self.assertEqual(
            document_map(scoped, excluded_pages=excluded)[-1]["page_start"], 3
        )
        self.assertEqual(
            document_map(scoped, excluded_pages=excluded)[-1]["kind"], "non_schedule"
        )

    def test_printed_season_months_require_links_and_include_the_year_wrap(self):
        pages = ["Summer Rate (June–October)\nWinter Rate (November–May)"]
        schedule = {
            "schedule_name": "Residential",
            "eligibility": {"summary": ""},
            "periods": [{"name": "Winter", "windows": [{"months": [11, 12]}]}],
            "charges": [
                {
                    "type": "energy",
                    "tiers": [{"limit": "open_ended", "basis": "kWh", "value": 0.07}],
                }
            ],
            "citations": [],
        }
        self.assertTrue(
            any(
                "no TOU or seasonal period" in issue
                for issue in validate_schedule(schedule, pages, 0, 0)["issues"]
            )
        )
        schedule["charges"][0]["applicability"] = {
            "timing": "periods",
            "periods": ["Winter"],
        }
        self.assertTrue(
            any(
                "months printed in the tariff" in issue
                for issue in validate_schedule(schedule, pages, 0, 0)["issues"]
            )
        )
        schedule["periods"][0]["windows"][0]["months"] = [11, 12, 1, 2, 3, 4, 5]
        issues = validate_schedule(schedule, pages, 0, 0)["issues"]
        self.assertNotIn("Winter: missing start or end time.", issues)
        self.assertFalse(
            any("months printed in the tariff" in issue for issue in issues)
        )
        schedule["charges"][0]["tiers"].append(
            {"limit": "bounded", "upper_bound": 300, "basis": "kWh", "value": 0.099}
        )
        self.assertIn(
            "charges[0].tiers: an open-ended tier must be last.",
            validate_schedule(schedule, pages, 0, 0)["issues"],
        )

    def test_page_split_defers_to_cross_page_continuation(self):
        pages = [
            "010, RESIDENTIAL SERVICE\nRates\n030, COMMERCIAL SERVICE\nRates",
            "030, COMMERCIAL SERVICE, continued\nMore rates",
        ]
        self.assertFalse(
            any(section.get("split_by_schedule") for section in document_map(pages))
        )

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
