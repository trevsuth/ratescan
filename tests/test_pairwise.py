from unittest import TestCase

from api.golden import GoldenRecord
from api.pairwise import (
    JudgeResult,
    differences,
    evidence_page_numbers,
    judge_prompt,
    verify_judgment,
)


def batch(code="RS", values=(1,), phase=1):
    return [
        {
            "page_start": 3,
            "page_end": 4,
            "schedules": [
                {
                    "schedule_name": "Residential",
                    "schedule_code": code,
                    "eligibility": {"summary": ""},
                    "charges": [
                        {
                            "type": "customer",
                            "value": value,
                            "unit": "$/day",
                            "applicability": {"phase": phase},
                        }
                        for value in values
                    ],
                    "citations": [
                        {
                            "field": "charges[0].value",
                            "page": 3,
                            "snippet": "$1 per day",
                        }
                    ],
                }
            ],
        }
    ]


class PairwiseTests(TestCase):
    def test_flags_aligned_charge_and_uses_reference_to_label_each_side(self):
        reference = GoldenRecord.model_validate({"schedules": batch()[0]["schedules"]})
        [row] = differences(batch(), batch(values=(2,)), reference)
        self.assertEqual(row["kind"], "charge")
        self.assertEqual(
            [row["a"]["value"], row["b"]["value"], row["reference"]["value"]], [1, 2, 1]
        )
        self.assertEqual(row["reference_status"], ["matches", "differs"])
        self.assertEqual(evidence_page_numbers(row), [3, 4])
        self.assertEqual(differences(batch(), batch(), reference), [])
        self.assertEqual(
            row["id"], differences(batch(), batch(values=(2,)), reference)[0]["id"]
        )

    def test_keeps_ambiguous_and_differently_phased_rows_separate(self):
        rows = differences(batch(values=(1, 2)), batch(values=(3, 4)))
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(not (row["a"] and row["b"]) for row in rows))
        rows = differences(batch(), batch(phase=3))
        self.assertEqual(len(rows), 2)
        self.assertIsNone(rows[0]["reference_status"])

    def test_aligns_a_missing_code_by_name_and_includes_omissions(self):
        self.assertEqual(differences(batch(), batch(code=None)), [])
        reference = GoldenRecord.model_validate({"schedules": batch()[0]["schedules"]})
        schedule, charge = differences([], [], reference)
        self.assertEqual(schedule["kind"], "schedule")
        self.assertEqual(charge["reference_status"], ["missing", "missing"])
        self.assertEqual(evidence_page_numbers(charge), [])

    def test_full_reference_flags_shared_extras(self):
        reference = GoldenRecord.model_validate(
            {
                "complete_document": True,
                "schedules": batch(code="GS")[0]["schedules"],
            }
        )
        rows = differences(batch(), batch(), reference)
        self.assertEqual(rows[0]["reference_status"], ["extra", "extra"])
        self.assertEqual(rows[1]["reference_status"], ["extra", "extra"])

    def test_judge_prompt_uses_source_and_only_the_two_outputs(self):
        reference = GoldenRecord.model_validate(
            {"schedules": batch(values=(99,))[0]["schedules"]}
        )
        [row] = differences(batch(), batch(values=(2,)), reference)
        prompt = judge_prompt(row, {3: "The charge is $1 per day."})
        self.assertIn("--- PDF PAGE 3 ---", prompt)
        self.assertIn("The charge is $1 per day.", prompt)
        self.assertNotIn('"value": 99', prompt)

    def test_unverified_judge_quote_is_downgraded(self):
        judgment = JudgeResult(
            verdict="a_supported", explanation="Match", page=3, quote="$1 per day"
        )
        self.assertEqual(
            verify_judgment(judgment, {3: "The charge is $1   per day."}), judgment
        )
        self.assertEqual(
            verify_judgment(judgment, {4: "$1 per day"}).verdict, "uncertain"
        )
        uncertainty = JudgeResult(
            verdict="uncertain", explanation="Incomplete", page=None, quote=None
        )
        self.assertEqual(verify_judgment(uncertainty, {}), uncertainty)
