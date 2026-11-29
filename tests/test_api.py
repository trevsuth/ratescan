from copy import deepcopy
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from gridfs import NoFile
from httpx import ASGITransport, AsyncClient
from pymongo.errors import ServerSelectionTimeoutError

from api.main import app


class ApiTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        mongo_client = self.enterContext(patch("api.main.AsyncMongoClient"))
        connected_client = mongo_client.return_value.__aenter__.return_value
        connected_client.get_default_database = Mock()
        self.db = connected_client.get_default_database.return_value
        self.db.command = AsyncMock()
        self.db.documents.find_one = AsyncMock(return_value=None)
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.client = await self.enterAsyncContext(
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        )

    async def test_liveness_is_independent_of_mongo(self):
        self.db.command.side_effect = ServerSelectionTimeoutError()
        self.assertEqual((await self.client.get("/healthz")).json(), {"status": "ok"})
        self.db.command.assert_not_awaited()
        self.assertEqual((await self.client.get("/readyz")).status_code, 503)

    async def test_readiness_pings_mongo(self):
        self.assertEqual((await self.client.get("/readyz")).json(), {"status": "ready"})
        self.db.command.assert_awaited_once_with("ping")

    async def test_reads_document_metadata_written_by_poc(self):
        self.db.documents.find_one.return_value = {
            "doc_id": "sha256:example",
            "ingested_at": "2026-02-06T12:00:00+00:00",
            "path": "/local/sample.pdf",
        }
        response = await self.client.get("/v1/documents/sha256:example")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"doc_id": "sha256:example", "ingested_at": "2026-02-06T12:00:00Z"},
        )

    async def test_unknown_document_returns_not_found(self):
        self.assertEqual(
            (await self.client.get("/v1/documents/unknown")).status_code, 404
        )

    async def test_document_lookup_reports_mongo_unavailability(self):
        self.db.documents.find_one.side_effect = ServerSelectionTimeoutError()
        self.assertEqual(
            (await self.client.get("/v1/documents/unknown")).status_code, 503
        )

    async def test_deleting_scan_keeps_pdf_shared_with_retry(self):
        self.db.scans.find_one = AsyncMock(
            side_effect=[
                {"_id": "base", "source_id": "base"},
                {"_id": "retry"},
            ]
        )
        self.db.scans.delete_one = AsyncMock()
        with patch("api.workbench.AsyncGridFSBucket") as bucket:
            response = await self.client.delete("/v1/scans/base")
        self.assertEqual(response.status_code, 204)
        self.db.scans.delete_one.assert_awaited_once_with({"_id": "base"})
        bucket.assert_not_called()

    async def test_deleting_last_scan_cleans_up_pdf(self):
        self.db.scans.find_one = AsyncMock(
            side_effect=[
                {"_id": "retry", "source_id": "base"},
                None,
            ]
        )
        self.db.scans.delete_one = AsyncMock()
        with patch("api.workbench.AsyncGridFSBucket") as bucket:
            bucket.return_value.delete = AsyncMock()
            response = await self.client.delete("/v1/scans/retry")
            bucket.return_value.delete.assert_awaited_once_with("base")
        self.assertEqual(response.status_code, 204)

    async def test_running_scan_cannot_be_deleted(self):
        workbench = app.state.workbench
        workbench.scan_id = "running"
        workbench.scan_task = Mock()
        workbench.scan_task.done.return_value = False
        self.db.scans.delete_one = AsyncMock()
        try:
            response = await self.client.delete("/v1/scans/running")
            self.assertEqual(response.status_code, 409)
            self.db.scans.delete_one.assert_not_awaited()
        finally:
            workbench.scan_task = None

    async def test_line_edit_archives_approved_revision_and_keeps_unaffected_evidence(
        self,
    ):
        schedule = {
            "revision_id": "initial",
            "review": {"approved": True},
            "charges": [
                {
                    "type": "customer",
                    "value": 2,
                    "unit": "$/day",
                    "tiers": [{"limit": 3}],
                }
            ],
            "periods": [{"name": "Peak", "windows": []}],
            "citations": [
                {"field": "charges[0].value", "snippet": "$2", "page": 1},
                {"field": "charges[0].unit", "snippet": "per day", "page": 1},
            ],
        }
        self.db.scans.find_one = AsyncMock(
            return_value={"_id": "scan", "results": [{"schedules": [schedule]}]}
        )
        self.db.scans.update_one = AsyncMock(return_value=Mock(matched_count=1))
        response = await self.client.post(
            "/v1/scans/scan/revisions/initial/correct",
            json={
                "index": 0,
                "value": 3,
                "phase": 3,
                "periods": ["Peak"],
                "notes": "Updated",
                "reason": "Source row",
            },
        )
        self.assertEqual(response.status_code, 200)
        revised = response.json()
        charge = revised["charges"][0]
        self.assertEqual(charge["applicability"], {"phase": 3, "periods": ["Peak"]})
        self.assertEqual(charge["tiers"], [{"limit": 3}])
        self.assertEqual(charge["value"], 3)
        self.assertNotIn("review", revised)
        self.assertEqual(revised["citations"], [schedule["citations"][1]])
        self.assertEqual(
            self.db.scans.update_one.await_args.args[1]["$push"]["revision_history"],
            schedule,
        )

    async def test_legacy_line_is_addressable_without_rewriting_the_scan(self):
        record = {
            "_id": "legacy",
            "status": "completed",
            "results": [{"schedules": [{"charges": [{"type": "energy", "value": 1}]}]}],
        }
        self.db.scans.find_one = AsyncMock(
            side_effect=[deepcopy(record), deepcopy(record)]
        )
        self.db.scans.update_one = AsyncMock(return_value=Mock(matched_count=1))
        response = await self.client.get("/v1/scans/legacy")
        revision = response.json()["results"][0]["schedules"][0]["revision_id"]
        response = await self.client.post(
            f"/v1/scans/legacy/revisions/{revision}/correct",
            json={
                "index": 0,
                "value": None,
                "reason": "The source leaves the value blank.",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["charges"][0]["value"])
        self.assertIsNone(
            self.db.scans.update_one.await_args.args[0][
                "results.0.schedules.0.revision_id"
            ]
        )

    async def test_scan_deletion_handles_legacy_and_missing_pdf(self):
        self.db.scans.delete_one = AsyncMock()
        self.db.scans.find_one = AsyncMock(
            side_effect=[
                {"_id": "legacy"},
                {"_id": "modern", "source_id": "pdf"},
                None,
                None,
            ]
        )
        with patch("api.workbench.AsyncGridFSBucket") as bucket:
            bucket.return_value.delete = AsyncMock(side_effect=NoFile("Already absent"))
            self.assertEqual(
                (await self.client.delete("/v1/scans/legacy")).status_code, 204
            )
            bucket.assert_not_called()
            self.assertEqual(
                (await self.client.delete("/v1/scans/modern")).status_code, 204
            )
            bucket.return_value.delete.assert_awaited_once_with("pdf")
            self.assertEqual(
                (await self.client.delete("/v1/scans/unknown")).status_code, 404
            )

    async def test_pdf_cleanup_error_does_not_restore_deleted_scan(self):
        self.db.scans.find_one = AsyncMock(
            side_effect=[{"_id": "scan", "source_id": "pdf"}, None]
        )
        self.db.scans.delete_one = AsyncMock()
        with (
            patch("api.workbench.AsyncGridFSBucket") as bucket,
            self.assertLogs("api.workbench", level="ERROR") as logs,
        ):
            bucket.return_value.delete = AsyncMock(
                side_effect=ServerSelectionTimeoutError()
            )
            response = await self.client.delete("/v1/scans/scan")
        self.assertEqual(response.status_code, 204)
        self.assertIn("Could not clean up PDF for deleted scan scan", logs.output[0])

    async def test_correction_rejects_invalid_fields_and_stale_updates(self):
        self.db.scans.find_one = AsyncMock(
            return_value={
                "_id": "scan",
                "results": [
                    {
                        "schedules": [
                            {
                                "revision_id": "original",
                                "charges": [{"type": "demand", "value": 2}],
                            }
                        ]
                    }
                ],
            }
        )
        self.db.scans.update_one = AsyncMock(return_value=Mock(matched_count=0))
        route = "/v1/scans/scan/revisions/original/correct"
        for patch_data in (
            {"type": " "},
            {"periods": ["Unknown"]},
            {"value": 2},
            {"index": 10},
        ):
            with self.subTest(patch_data=patch_data):
                response = await self.client.post(
                    route, json={"index": 0, "reason": "Source", **patch_data}
                )
                self.assertEqual(response.status_code, 422)
        self.db.scans.update_one.assert_not_awaited()
        self.assertEqual(
            (
                await self.client.post(
                    route, json={"index": 0, "value": 3, "reason": "Source"}
                )
            ).status_code,
            409,
        )
