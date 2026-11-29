import hashlib
import io
import json
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

import httpx
from typer.testing import CliRunner

from poc import poc_extract
from scripts import ollama_generate

SAMPLE = (
    Path(__file__).resolve().parents[1] / "data/documents/LGE-Electric-Rates-010126.pdf"
)


class OllamaCliTests(TestCase):
    def test_plain_and_json_output_and_options(self):
        runner = CliRunner()
        with patch.object(
            ollama_generate, "post_json", return_value={"response": "Answer"}
        ) as send:
            result = runner.invoke(
                ollama_generate.app, ["fixture", "Hello"], env={"OLLAMA_BASE": ""}
            )
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertEqual(result.output, "Answer\n")
            send.assert_called_once_with(
                "http://localhost:11434/api/generate",
                {"model": "fixture", "prompt": "Hello", "stream": False},
                300,
            )
            result = runner.invoke(
                ollama_generate.app,
                ["fixture", "Hello", "--json", "--timeout", "5"],
                env={"OLLAMA_BASE": "http://ollama/"},
            )
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertEqual(json.loads(result.output), {"response": "Answer"})
            self.assertEqual(send.call_args.args[0], "http://ollama/api/generate")
            self.assertEqual(send.call_args.args[2], 5)

    def test_cli_surfaces_connection_error(self):
        with patch.object(
            ollama_generate, "post_json", side_effect=RuntimeError("offline")
        ):
            result = CliRunner().invoke(ollama_generate.app, ["fixture", "Hello"])
        self.assertEqual(result.exit_code, 1)
        self.assertIn("offline", result.output)

    def test_posts_json_and_parses_response(self):
        with patch.object(ollama_generate.urllib.request, "urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = (
                b'{"response":"hello"}'
            )
            self.assertEqual(
                ollama_generate.post_json("http://ollama", {"model": "fixture"}, 5),
                {"response": "hello"},
            )
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), {"model": "fixture"})
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 5)

    def test_wraps_http_transport_and_decode_errors(self):
        for error, message in [
            (
                HTTPError(
                    "http://ollama",
                    503,
                    "unavailable",
                    {},
                    io.BytesIO(b"model unavailable"),
                ),
                "HTTP 503.*model unavailable",
            ),
            (URLError("offline"), "Connection error.*offline"),
            (json.JSONDecodeError("bad", "?", 0), "Invalid JSON"),
        ]:
            with (
                self.subTest(message=message),
                patch.object(
                    ollama_generate.urllib.request, "urlopen", side_effect=error
                ),
            ):
                with self.assertRaisesRegex(RuntimeError, message):
                    ollama_generate.post_json("http://ollama", {}, 5)


class PocCliTests(TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(self.temp) / "example.pdf"
        self.path.write_bytes(b"pdf fixture")
        self.db = Mock()

    def test_ingests_candidate_pages_and_stores_validated_extraction(self):
        payload = {
            "schedules": [
                {
                    "schedule_name": "Residential",
                    "eligibility": {"summary": "Local"},
                    "charges": [],
                    "citations": [],
                }
            ]
        }
        with (
            patch.object(poc_extract, "get_db", return_value=self.db),
            patch.object(
                poc_extract,
                "read_pdf_pages",
                return_value=["intro", "Customer charge", "continuation"],
            ),
            patch.object(
                poc_extract,
                "ollama_generate",
                return_value=f"```json\n{json.dumps(payload)}\n```",
            ) as generate,
        ):
            self.assertEqual(poc_extract.main(str(self.path)), 0)
        self.assertIn("--- PAGE 2 ---", generate.await_args.args[0])
        recorded = self.db.rate_extractions.insert_one.call_args.args[0]
        self.assertEqual(recorded["status"], "ok")
        self.assertEqual(
            recorded["payload"]["schedules"][0]["schedule_name"], "Residential"
        )
        digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.assertEqual(recorded["doc_id"], f"sha256:{digest}")
        self.db.rate_schedules.update_one.assert_called_once()

    def test_handles_missing_input_no_candidate_and_invalid_output(self):
        self.assertEqual(poc_extract.main(str(self.path.with_suffix(".missing"))), 1)
        with (
            patch.object(poc_extract, "get_db", return_value=self.db),
            patch.object(
                poc_extract, "read_pdf_pages", return_value=["Cover"]
            ) as pages,
            patch.object(poc_extract, "ollama_generate", return_value="not JSON"),
        ):
            self.assertEqual(poc_extract.main(str(self.path)), 2)
            pages.return_value = ["Demand charge"]
            self.assertEqual(poc_extract.main(str(self.path)), 3)
        self.assertEqual(
            self.db.rate_extractions.insert_one.call_args.args[0]["status"], "failed"
        )

    def test_boundary_clustering_and_json_extraction(self):
        pages = ["Rate schedule", "page", "page", "page", "Energy charge"]
        ranges = poc_extract.cluster_ranges(poc_extract.score_pages(pages))
        self.assertEqual(ranges, [(0, 0), (4, 4)])
        self.assertEqual(
            poc_extract.expand_ranges(ranges, len(pages)), [(0, 2), (4, 4)]
        )
        self.assertEqual(
            json.loads(poc_extract.extract_json_object('prefix {"x": {"y":2}} suffix')),
            {"x": {"y": 2}},
        )
        with self.assertRaisesRegex(ValueError, "Unbalanced"):
            poc_extract.extract_json_object("prefix {")

    def test_pdf_limits_and_target_range_preserve_document_numbering(self):
        with self.assertRaisesRegex(ValueError, "1 pages"):
            poc_extract.read_pdf_pages(str(SAMPLE), max_pages=1)
        with self.assertRaisesRegex(ValueError, "outside"):
            poc_extract.read_pdf_pages(str(SAMPLE), page_range=(0, 1))
        pages = poc_extract.read_pdf_pages(str(SAMPLE), page_range=(5, 5))
        self.assertIn("Basic Service Charge", pages[4])
        self.assertFalse(pages[3])
        self.assertFalse(pages[5])

    def test_selects_database_from_uri_or_fallback(self):
        with patch.object(poc_extract, "MongoClient") as factory:
            client = factory.return_value
            client.get_default_database.return_value = self.db
            self.assertIs(poc_extract.get_db(), self.db)
            client.get_default_database.return_value = None
            self.assertIs(poc_extract.get_db(), client["ratescan"])


class PocInferenceTests(IsolatedAsyncioTestCase):
    async def test_passes_prompt_to_ollama(self):
        def generate(request):
            self.assertEqual(request.url.path, "/api/generate")
            self.assertEqual(json.loads(request.content)["prompt"], "fixture prompt")
            return httpx.Response(200, json={"response": "result"})

        client = httpx.AsyncClient(transport=httpx.MockTransport(generate))
        with patch.object(poc_extract.httpx, "AsyncClient", return_value=client):
            self.assertEqual(
                await poc_extract.ollama_generate("fixture prompt"), "result"
            )
