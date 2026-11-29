from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import httpx

from api.workbench import MODEL, Workbench, candidate_batches, present_scan


class WorkbenchTests(IsolatedAsyncioTestCase):
    async def test_model_download_and_status(self):
        calls = []

        def ollama(request):
            calls.append((request.method, request.url.path))
            if request.url.path == "/api/pull":
                return httpx.Response(
                    200,
                    text='{"status":"pulling layer","total":4,"completed":2}\n'
                    '{"status":"success"}\n',
                )
            return httpx.Response(200, json={"models": [{"name": MODEL}]})

        async with httpx.AsyncClient(
            base_url="http://ollama", transport=httpx.MockTransport(ollama)
        ) as client:
            workbench = Workbench(None, client)
            await workbench.pull_model()
            self.assertEqual(workbench.pull_state["status"], "idle")
            self.assertTrue(await workbench.model_ready())
        self.assertEqual(calls, [("POST", "/api/pull"), ("GET", "/api/tags")])

    async def test_scan_persists_progress_and_partial_failure(self):
        db = Mock()
        db.scans.update_one = AsyncMock()
        workbench = Workbench(db, None)
        pages = ["Customer charge"] * 4
        schedule = {"schedule_name": "Residential"}
        workbench.extract = AsyncMock(
            side_effect=[[schedule], ValueError("bad output")]
        )

        with (
            patch("api.workbench.read_pdf_pages", return_value=pages),
            self.assertLogs("api.workbench", level="ERROR"),
        ):
            await workbench.scan("example", b"%PDF-")

        changes = [call.args[1] for call in db.scans.update_one.await_args_list]
        self.assertEqual(changes[1]["$set"], {"status": "extracting", "total": 2})
        batches = [change for change in changes if "$push" in change]
        self.assertEqual(batches[0]["$push"]["results"]["schedules"], [schedule])
        self.assertEqual(batches[1]["$set"]["completed"], 2)
        self.assertIn("error", batches[1]["$push"]["results"])
        self.assertEqual(changes[-1]["$set"]["status"], "partial")

    def test_batches_cover_all_candidate_ranges_without_overlap(self):
        pages = [""] * 12
        pages[0] = pages[10] = "Customer charge"
        self.assertEqual(candidate_batches(pages), [(0, 2), (10, 11)])

    def test_result_from_an_interrupted_scan_is_recoverable(self):
        result = present_scan(
            {"_id": "example", "status": "extracting", "results": [1]},
            None,
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["results"], [1])
