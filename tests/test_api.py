from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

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
