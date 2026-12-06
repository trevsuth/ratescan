from copy import deepcopy
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import httpx
from gridfs import NoFile
from httpx import ASGITransport, AsyncClient
from pymongo.errors import ServerSelectionTimeoutError

from api.benchmarks import run_benchmark
from api.main import app


class ApiTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        mongo_client = self.enterContext(patch("api.main.AsyncMongoClient"))
        connected_client = mongo_client.return_value.__aenter__.return_value
        connected_client.get_default_database = Mock()
        self.db = connected_client.get_default_database.return_value
        self.db.command = AsyncMock()
        self.db.documents.find_one = AsyncMock(return_value=None)
        self.enterContext(patch("api.benchmarks.save_pdf", new_callable=AsyncMock))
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

    async def test_reads_document_metadata(self):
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

    async def test_stop_cancels_active_scan_and_preserves_results(self):
        import asyncio

        workbench = app.state.workbench
        running = asyncio.Event()
        record = {
            "_id": "stop-me",
            "status": "extracting",
            "results": [{"schedules": []}],
        }
        self.db.scans.find_one = AsyncMock(side_effect=lambda *args: deepcopy(record))

        async def update(_query, operation):
            record.update(operation["$set"])

        self.db.scans.update_one = AsyncMock(side_effect=update)

        async def extraction(*_args, **_kwargs):
            running.set()
            await asyncio.Event().wait()

        with (
            patch("api.workbench.read_pdf_pages", return_value=["Standard Rate   RS"]),
            patch.object(workbench, "extract", side_effect=extraction),
        ):
            workbench.launch("stop-me", workbench.scan("stop-me", b"%PDF-"))
            await asyncio.wait_for(running.wait(), timeout=2)
            response = await self.client.post("/v1/scans/stop-me/stop")
        self.assertEqual(response.status_code, 200)
        stopped = response.json()
        self.assertEqual(stopped["status"], "stopped")
        self.assertEqual(stopped["results"], [{"schedules": []}])
        self.assertGreaterEqual(stopped["elapsed_seconds"], 0)
        self.assertIsNone(workbench.running_scan)

    async def test_stopping_queued_scan_before_handler_still_records_stop(self):
        workbench = app.state.workbench
        self.db.scans.find_one = AsyncMock(
            side_effect=[
                {"_id": "queued", "status": "queued"},
                {"_id": "queued", "status": "stopped"},
            ]
        )
        self.db.scans.update_one = AsyncMock()
        workbench.scan_id = "queued"
        workbench.scan_task = Mock()
        workbench.scan_task.done.return_value = False

        async def finish_stop():
            workbench.scan_task = None

        with patch.object(workbench, "stop", side_effect=finish_stop):
            response = await self.client.post("/v1/scans/queued/stop")
        self.assertEqual(response.json()["status"], "stopped")
        self.assertEqual(
            self.db.scans.update_one.await_args.args[1]["$set"]["status"], "stopped"
        )

    async def test_comparison_rejects_duplicate_unknown_and_too_many_models(self):
        workbench = app.state.workbench
        self.db.benchmarks.insert_one = AsyncMock()
        with patch.object(workbench, "installed_models", return_value=["a", "b"]):
            for models in (
                "model=a&model=a",
                "model=a&model=c",
                "model=a",
                "model=a&model=b&model=c&model=d&model=e",
            ):
                response = await self.client.post(
                    "/v1/benchmarks?" + models,
                    headers={"Content-Type": "application/pdf"},
                    content=b"%PDF-same",
                )
                self.assertEqual(response.status_code, 422, models)
        self.db.benchmarks.insert_one.assert_not_awaited()

    async def test_comparison_runs_two_models_sequentially_with_identical_bytes(self):
        workbench = app.state.workbench
        self.db.benchmarks.insert_one = AsyncMock()
        self.db.benchmarks.update_one = AsyncMock()
        self.db.scans.insert_one = AsyncMock()
        completed = []

        async def scan(_, pdf, *, model, parser, commodity):
            self.assertEqual(pdf, b"%PDF-same")
            self.assertEqual(parser, "markitdown")
            self.assertEqual(commodity, "power")
            self.assertEqual(workbench.job_kind, "benchmark")
            completed.append(model)

        with (
            patch.object(workbench, "installed_models", return_value=["a", "b"]),
            patch.object(workbench, "scan", side_effect=scan),
        ):
            response = await self.client.post(
                "/v1/benchmarks?model=b&model=a&filename=fixture.pdf&parser=markitdown&commodity=power",
                headers={"Content-Type": "application/pdf"},
                content=b"%PDF-same",
            )
            self.assertEqual(response.status_code, 202)
            await workbench.scan_task
        self.assertEqual(completed, ["b", "a"])
        record = self.db.benchmarks.insert_one.await_args.args[0]
        self.assertEqual(record["filename"], "fixture.pdf")
        self.assertEqual(record["parser"], "markitdown")
        self.assertEqual(record["commodity"], "power")
        self.assertEqual(len(record["document_sha256"]), 64)
        self.assertEqual(
            self.db.benchmarks.update_one.await_args.args[1]["$set"]["status"],
            "completed",
        )
        self.assertIsNone(workbench.running_scan)

    async def test_model_download_validates_tag_and_reports_progress(self):
        workbench = app.state.workbench
        with (
            patch.object(workbench, "installed_models", return_value=["z", "a"]),
            patch.object(workbench, "pull_model", new_callable=AsyncMock) as pull,
        ):
            invalid = await self.client.post(
                "/v1/models/pull", json={"model": "http://localhost:80"}
            )
            self.assertEqual(invalid.status_code, 422)
            response = await self.client.post(
                "/v1/models/pull", json={"model": "example:7b"}
            )
            self.assertEqual(response.status_code, 202)
            await workbench.pull_task
            pull.assert_awaited_once_with("example:7b")
            catalog = (await self.client.get("/v1/models")).json()
            self.assertEqual(catalog["models"], ["a", "z"])
            self.assertEqual(catalog["download"]["model"], "example:7b")

    async def test_remove_model_checks_inventory_and_forwards_exact_tag(self):
        workbench = app.state.workbench
        with (
            patch.object(workbench, "installed_models", return_value=["example:7b"]),
            patch.object(
                workbench.ollama,
                "request",
                return_value=httpx.Response(
                    200, request=httpx.Request("DELETE", "http://ollama/api/delete")
                ),
            ) as ollama,
        ):
            missing = await self.client.request(
                "DELETE", "/v1/models", json={"model": "absent"}
            )
            self.assertEqual(missing.status_code, 404)
            with patch.object(type(workbench), "pulling", True):
                busy = await self.client.request(
                    "DELETE", "/v1/models", json={"model": "example:7b"}
                )
                self.assertEqual(busy.status_code, 409)
            deleted = await self.client.request(
                "DELETE", "/v1/models", json={"model": "example:7b"}
            )
            self.assertEqual(deleted.status_code, 204)
            ollama.assert_awaited_once_with(
                "DELETE", "/api/delete", json={"model": "example:7b"}
            )

    async def test_benchmark_history_and_metrics_after_stop(self):
        import asyncio

        workbench = app.state.workbench
        records = [{"_id": "comparison", "status": "running", "models": ["a", "b"]}]
        entered = asyncio.Event()
        scan_record = {
            "model": "a",
            "status": "extracting",
            "completed": 1,
            "total": 2,
            "results": [],
        }
        self.db.benchmarks.find_one = AsyncMock(
            side_effect=lambda *args: deepcopy(records[0])
        )
        self.db.benchmarks.find.return_value.sort.return_value.to_list = AsyncMock(
            side_effect=lambda *args: deepcopy(records)
        )
        self.db.scans.find.return_value.to_list = AsyncMock(return_value=[scan_record])

        async def update(_query, operation):
            records[0].update(operation["$set"])

        self.db.benchmarks.update_one = AsyncMock(side_effect=update)
        self.db.scans.insert_one = AsyncMock()

        async def scan(*_args, **_kwargs):
            entered.set()
            await asyncio.Event().wait()

        with patch.object(workbench, "scan", side_effect=scan):
            workbench.launch(
                "comparison",
                run_benchmark(workbench, "comparison", ["a", "b"], b"%PDF-"),
                kind="benchmark",
            )
            await asyncio.wait_for(entered.wait(), timeout=2)
            ongoing = (await self.client.get("/v1/benchmarks")).json()[0]
            self.assertEqual(ongoing["status"], "running")
            response = await self.client.post("/v1/benchmarks/comparison/stop")
            self.assertEqual(response.status_code, 204)
        result = (await self.client.get("/v1/benchmarks/comparison")).json()
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["runs"][0]["status"], "stopped")
        self.assertEqual(result["runs"][0]["processed"], 1)
        self.db.scans.insert_one.assert_awaited_once()
        self.assertIsNone(workbench.running_scan)

    async def test_benchmark_details_and_stop_return_not_found(self):
        self.db.benchmarks.find_one = AsyncMock(return_value=None)
        self.assertEqual(
            (await self.client.get("/v1/benchmarks/missing")).status_code, 404
        )
        self.assertEqual(
            (await self.client.post("/v1/benchmarks/missing/stop")).status_code, 404
        )

    async def test_model_selection_rejects_unavailable_ollama_and_active_worker(self):
        workbench = app.state.workbench
        with patch.object(
            workbench, "installed_models", side_effect=httpx.ConnectError("offline")
        ):
            self.assertEqual((await self.client.get("/v1/models")).status_code, 503)
        workbench.scan_id = "occupied"
        workbench.scan_task = Mock()
        workbench.scan_task.done.return_value = False
        try:
            response = await self.client.post("/v1/benchmarks?model=a&model=b")
            self.assertEqual(response.status_code, 409)
            response = await self.client.post(
                "/v1/models/pull", json={"model": "qwen2.5:3b"}
            )
            self.assertEqual(response.status_code, 409)
        finally:
            workbench.scan_task = None

    async def test_model_status_and_download(self):
        workbench = app.state.workbench
        with patch.object(workbench, "installed_models", return_value=[]):
            self.assertEqual(
                (await self.client.get("/v1/model")).json()["status"], "missing"
            )
        with patch.object(
            workbench, "installed_models", side_effect=httpx.ConnectError("offline")
        ):
            self.assertEqual(
                (await self.client.get("/v1/model")).json()["status"], "unavailable"
            )
        with patch.object(workbench, "pull_model", new_callable=AsyncMock) as pull:
            self.assertEqual(
                (await self.client.post("/v1/model/pull")).status_code, 415
            )
            response = await self.client.post("/v1/model/pull", json={})
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json()["status"], "pulling")
            await workbench.pull_task
            pull.assert_awaited_once()
        with patch.object(workbench, "model_ready", return_value=True):
            self.assertEqual(
                (await self.client.get("/v1/model")).json()["status"], "ready"
            )

    async def test_scan_upload_saves_document_pdf_and_queue_record(self):
        workbench = app.state.workbench
        self.db.documents.update_one = AsyncMock()
        self.db.scans.insert_one = AsyncMock()
        pdf = b"%PDF-document"
        headers = {"Content-Type": "application/pdf"}
        with (
            patch.object(workbench, "model_ready", return_value=True),
            patch.object(workbench, "installed_models", return_value=["example:7b"]),
            patch.object(workbench, "scan", new_callable=AsyncMock) as scan,
            patch("api.workbench.save_pdf") as save_pdf,
        ):
            bad = await self.client.post("/v1/scans", headers=headers, content=b"wrong")
            self.assertEqual(bad.status_code, 422)
            with patch("api.workbench.MAX_UPLOAD", 10):
                self.assertEqual(
                    (
                        await self.client.post(
                            "/v1/scans", headers=headers, content=pdf
                        )
                    ).status_code,
                    413,
                )
            unavailable = await self.client.post(
                "/v1/scans?model=missing", headers=headers, content=pdf
            )
            self.assertEqual(unavailable.status_code, 409)
            response = await self.client.post(
                "/v1/scans?validate=false&filename=sample.pdf&model=example:7b",
                headers=headers,
                content=pdf,
            )
            self.assertEqual(response.status_code, 202)
            await workbench.scan_task
        scan_id = response.json()["scan_id"]
        scan.assert_awaited_once_with(
            scan_id, pdf, False, model="example:7b", parser="docling", commodity="all"
        )
        save_pdf.assert_awaited_once_with(self.db, scan_id, pdf)
        self.assertEqual(
            self.db.scans.insert_one.await_args.args[0]["filename"], "sample.pdf"
        )
        self.db.documents.update_one.assert_awaited_once()

    async def test_scan_history_filters_benchmark_comparisons(self):
        cursor = self.db.scans.find.return_value.sort.return_value
        cursor.to_list = AsyncMock(return_value=[{"_id": "scan", "status": "queued"}])
        result = (await self.client.get("/v1/scans")).json()
        self.assertEqual(result[0]["scan_id"], "scan")
        self.assertEqual(result[0]["status"], "failed")
        self.assertEqual(
            self.db.scans.find.call_args.args[0], {"benchmark_id": {"$exists": False}}
        )

    async def test_pdf_viewer_streams_only_the_requested_bytes(self):
        self.db.scans.find_one = AsyncMock(
            return_value={"_id": "scan", "source_id": "source"}
        )
        stream = AsyncMock()
        stream.__aenter__.return_value = stream
        stream.length = 8
        stream.read.return_value = b"PDF"
        with patch("api.workbench.AsyncGridFSBucket") as bucket:
            bucket.return_value.open_download_stream = AsyncMock(return_value=stream)
            response = await self.client.get(
                "/v1/scans/scan/pdf", headers={"Range": "bytes=1-3"}
            )
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.headers["content-range"], "bytes 1-3/8")
            self.assertEqual(response.content, b"PDF")
            stream.seek.assert_awaited_once_with(1)
            stream.read.assert_awaited_once_with(3)
            response = await self.client.get(
                "/v1/scans/scan/pdf", headers={"Range": "bytes=10-12"}
            )
            self.assertEqual(response.status_code, 416)
            stream.close.assert_awaited_once()
            bucket.return_value.open_download_stream.side_effect = NoFile("missing")
            self.assertEqual(
                (await self.client.get("/v1/scans/scan/pdf")).status_code, 404
            )

    async def test_retry_uses_source_pdf_and_selected_range(self):
        workbench = app.state.workbench
        section = {"kind": "schedule", "page_start": 2, "page_end": 3}
        self.db.scans.find_one = AsyncMock(
            return_value={
                "_id": "original",
                "source_id": "source",
                "doc_id": "document",
                "filename": "tariff.pdf",
                "model": "example:7b",
                "document_map": [section],
            }
        )
        self.db.scans.insert_one = AsyncMock()
        headers = {"Content-Type": "application/json"}
        with (
            patch.object(workbench, "installed_models", return_value=["example:7b"]),
            patch.object(workbench, "scan", new_callable=AsyncMock) as scan,
            patch("api.workbench.load_pdf", return_value=b"%PDF-") as load,
        ):
            self.assertEqual(
                (
                    await self.client.post("/v1/scans/original/retry?page_start=2")
                ).status_code,
                415,
            )
            bad = await self.client.post(
                "/v1/scans/original/retry?page_start=1", headers=headers
            )
            self.assertEqual(bad.status_code, 404)
            response = await self.client.post(
                "/v1/scans/original/retry?page_start=2&validate=false", headers=headers
            )
            self.assertEqual(response.status_code, 202)
            await workbench.scan_task
        retry_id = response.json()["scan_id"]
        load.assert_awaited_once_with(self.db, "source")
        scan.assert_awaited_once_with(
            retry_id,
            b"%PDF-",
            False,
            section,
            model="example:7b",
            parser="pypdf",
            commodity="all",
        )
        self.assertEqual(
            self.db.scans.insert_one.await_args.args[0]["parent_scan_id"], "original"
        )

    async def test_retry_selects_a_schedule_when_several_share_a_page(self):
        workbench = app.state.workbench
        sections = [
            {
                "kind": "schedule",
                "code": code,
                "page_start": 1,
                "page_end": 1,
                "split_by_schedule": True,
            }
            for code in ("010", "030")
        ]
        self.db.scans.find_one = AsyncMock(
            return_value={
                "_id": "original",
                "doc_id": "document",
                "filename": "tariff.pdf",
                "model": "example:7b",
                "parser": "docling",
                "commodity": "power",
                "document_map": sections,
            }
        )
        self.db.scans.insert_one = AsyncMock()
        headers = {"Content-Type": "application/json"}
        url = "/v1/scans/original/retry?page_start=1"
        with (
            patch.object(workbench, "installed_models", return_value=["example:7b"]),
            patch.object(workbench, "scan", new_callable=AsyncMock) as scan,
            patch("api.workbench.load_pdf", return_value=b"%PDF-"),
        ):
            ambiguous = await self.client.post(url, headers=headers)
            self.assertEqual(ambiguous.status_code, 422)
            response = await self.client.post(
                url + "&schedule_code=030", headers=headers
            )
            self.assertEqual(response.status_code, 202)
            await workbench.scan_task
        scan.assert_awaited_once_with(
            response.json()["scan_id"],
            b"%PDF-",
            True,
            sections[1],
            model="example:7b",
            parser="docling",
            commodity="power",
        )

    async def test_review_records_approval_and_rejects_changed_revision(self):
        schedule = {"revision_id": "original"}
        self.db.scans.find_one = AsyncMock(
            return_value={"_id": "scan", "results": [{"schedules": [schedule]}]}
        )
        self.db.scans.update_one = AsyncMock(
            side_effect=[Mock(matched_count=1), Mock(matched_count=0)]
        )
        route = "/v1/scans/scan/revisions/original/review"
        response = await self.client.put(route, json={"approved": True})
        self.assertTrue(response.json()["approved"])
        event = self.db.scans.update_one.await_args.args[1]["$push"]["review_history"]
        self.assertEqual(event["revision_id"], "original")
        self.assertEqual(
            (await self.client.put(route, json={"approved": False})).status_code, 409
        )

    async def test_comparison_uploads_and_scores_an_optional_reference(self):
        workbench = app.state.workbench
        self.db.benchmarks.insert_one = AsyncMock()
        self.db.benchmarks.update_one = AsyncMock()
        self.db.scans.insert_one = AsyncMock()
        reference = b'{"schedules":[{"schedule_name":"Residential","schedule_code":"RS","charges":[{"type":"customer","value":1}]}]}'
        files = {
            "pdf": ("rate.pdf", b"%PDF-fixture", "application/pdf"),
            "golden": ("expected.json", reference, "application/json"),
        }
        with (
            patch.object(workbench, "installed_models", return_value=["a", "b"]),
            patch.object(workbench, "scan", new_callable=AsyncMock),
        ):
            missing = await self.client.post(
                "/v1/benchmarks?model=a&model=b", files={"pdf": files["pdf"]}
            )
            self.assertEqual(missing.status_code, 422)
            invalid = await self.client.post(
                "/v1/benchmarks?model=a&model=b",
                files={
                    **files,
                    "golden": ("bad.json", b"{}", "application/json"),
                },
            )
            self.assertIn("Invalid golden record", invalid.json()["detail"])
            valid = await self.client.post(
                "/v1/benchmarks?model=a&model=b", files=files
            )
            self.assertEqual(valid.status_code, 202)
            await workbench.scan_task

        record = self.db.benchmarks.insert_one.await_args.args[0]
        self.assertEqual(record["golden_filename"], "expected.json")
        record["status"] = "completed"
        self.db.benchmarks.find_one = AsyncMock(return_value=record)
        self.db.scans.find.return_value.to_list = AsyncMock(
            return_value=[
                {
                    "model": "a",
                    "status": "completed",
                    "completed": 1,
                    "total": 1,
                    "results": [
                        {
                            "schedules": [
                                {
                                    "schedule_name": "Residential",
                                    "schedule_code": "RS",
                                    "eligibility": {"summary": ""},
                                    "charges": [{"type": "customer", "value": 1}],
                                    "citations": [],
                                    "validation": {"status": "passed", "issues": []},
                                }
                            ]
                        }
                    ],
                }
            ]
        )
        comparison = (await self.client.get(f"/v1/benchmarks/{record['_id']}")).json()
        self.assertEqual(comparison["runs"][0]["reference"]["charges_matched"], 1)
        self.assertNotIn("golden_record", comparison)

    async def test_pairwise_endpoint_and_participant_confirmation(self):
        workbench = app.state.workbench
        self.db.benchmarks.find_one = AsyncMock(
            return_value={
                "_id": "comparison",
                "models": ["one", "two", "other-participant"],
                "source_id": "pdf",
                "status": "completed",
            }
        )
        self.db.scans.find.return_value.to_list = AsyncMock(
            return_value=[
                {
                    "model": model,
                    "status": "completed",
                    "results": [
                        {
                            "page_start": 1,
                            "page_end": 1,
                            "schedules": [
                                {
                                    "schedule_name": "Residential",
                                    "schedule_code": "RS",
                                    "eligibility": {"summary": ""},
                                    "charges": [{"type": "customer", "value": amount}],
                                    "citations": [],
                                }
                            ],
                        }
                    ],
                }
                for model, amount in [("one", 1), ("two", 2)]
            ]
        )
        base = "/v1/benchmarks/comparison"
        self.assertEqual(
            (await self.client.get(base + "/differences?a=one&b=one")).status_code,
            422,
        )
        response = await self.client.get(base + "/differences?a=one&b=two")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["has_pdf"])
        [row] = response.json()["rows"]
        self.assertEqual(row["a"]["value"], 1)
        request = {
            "a": "one",
            "b": "two",
            "difference_id": row["id"],
            "judge_model": "other-participant",
        }
        response = await self.client.post(base + "/judge", json=request)
        self.assertEqual(response.status_code, 409)

        reply = httpx.Response(
            200,
            request=httpx.Request("POST", "http://ollama/api/generate"),
            json={
                "response": '{"verdict":"a_supported","explanation":"Amount matches","page":1,"quote":"$1 per day"}'
            },
        )
        with (
            patch.object(
                workbench,
                "installed_models",
                return_value=["other-participant", "independent"],
            ),
            patch("api.benchmarks.load_pdf", return_value=b"%PDF-"),
            patch(
                "api.benchmarks.read_pdf_pages",
                return_value=["Customer charge $1 per day"],
            ),
            patch.object(workbench.ollama, "post", return_value=reply) as post,
        ):
            approved = await self.client.post(
                base + "/judge", json={**request, "acknowledge_participant": True}
            )
            self.assertEqual(approved.json()["verdict"], "a_supported")
            self.assertTrue(approved.json()["participant"])
            independent = await self.client.post(
                base + "/judge", json={**request, "judge_model": "independent"}
            )
            self.assertFalse(independent.json()["participant"])
            self.assertEqual(post.await_args.kwargs["json"]["model"], "independent")
            self.assertNotIn(
                "other-participant", post.await_args.kwargs["json"]["prompt"]
            )
            missing = await self.client.post(
                base + "/judge",
                json={
                    **request,
                    "judge_model": "independent",
                    "difference_id": "missing",
                },
            )
            self.assertEqual(missing.status_code, 404)

    async def test_older_comparison_pdf_is_unavailable(self):
        self.db.benchmarks.find_one = AsyncMock(
            return_value={"_id": "older", "models": ["one", "two"]}
        )
        response = await self.client.get("/v1/benchmarks/older/pdf")
        self.assertEqual(response.status_code, 404)
