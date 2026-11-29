from unittest import TestCase

from api.benchmarks import metrics_for, present_benchmark


class BenchmarkTests(TestCase):
    def test_metrics_count_extraction_and_validation_separately(self):
        run = metrics_for(
            {
                "model": "example",
                "status": "partial",
                "elapsed_seconds": 4.5,
                "completed": 3,
                "total": 3,
                "coverage_validation": {"issues": ["unresolved"]},
                "results": [
                    {
                        "page_start": 4,
                        "page_end": 5,
                        "errors": ["excerpt failed"],
                        "schedules": [
                            {
                                "charges": [{"type": "demand"}],
                                "validation": {
                                    "status": "issues",
                                    "issues": ["excerpt failed", "missing citation"],
                                },
                            }
                        ],
                    }
                ],
            }
        )
        self.assertEqual(run["elapsed_seconds"], 4.5)
        self.assertEqual(run["extraction_issues"], 1)
        self.assertEqual(run["validation_issues"], 1)
        self.assertEqual(run["unresolved_ranges"], 1)
        self.assertEqual(run["schedules"], 1)
        self.assertEqual(run["charges"], 1)
        self.assertEqual(len(run["findings"]), 2)

    def test_interrupted_run_and_failed_input_are_visible(self):
        result = present_benchmark({"_id": "test", "status": "running"}, None)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["benchmark_id"], "test")
        run = metrics_for(
            {
                "model": "example",
                "status": "failed",
                "completed": 0,
                "total": 0,
                "error": "Unreadable PDF",
            }
        )
        self.assertEqual(run["extraction_issues"], 1)
        self.assertEqual(run["error"], "Unreadable PDF")
