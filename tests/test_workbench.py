import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import HTTPException

from api.workbench import MODEL, Workbench, pdf_range, present_scan


class WorkbenchTests(IsolatedAsyncioTestCase):
    async def test_add_on_pass_exposes_only_add_on_charge_types(self):
        def generate(request):
            body = json.loads(request.content)
            types = body["format"]["$defs"]["Charge"]["properties"]["type"]["enum"]
            self.assertIn("minimum_bill", types)
            self.assertIn("power_cost_adjustment", types)
            self.assertNotIn("customer", types)
            self.assertIn("Extract add-ons only", body["prompt"])
            return httpx.Response(200, json={"response": '{"schedules":[]}'})

        async with httpx.AsyncClient(
            base_url="http://ollama", transport=httpx.MockTransport(generate)
        ) as client:
            self.assertEqual(
                await Workbench(None, client).extract(
                    ["No minimum"], 0, 0, charge_pass="add_on"
                ),
                [],
            )

    async def test_scoped_extraction_keeps_only_the_selected_commodity(self):
        def ollama(request):
            self.assertIn(
                "Extract only electric power", json.loads(request.content)["prompt"]
            )
            return httpx.Response(
                200,
                json={
                    "response": json.dumps(
                        {
                            "schedules": [
                                {
                                    "schedule_name": name,
                                    "commodity": commodity,
                                    "eligibility": {"summary": ""},
                                    "charges": [],
                                    "citations": [],
                                }
                                for name, commodity in [
                                    ("Electric", "power"),
                                    ("Water", "water"),
                                    ("Unknown", None),
                                ]
                            ]
                        }
                    )
                },
            )

        async with httpx.AsyncClient(
            base_url="http://ollama", transport=httpx.MockTransport(ollama)
        ) as client:
            workbench = Workbench(None, client)
            output = await workbench.extract(
                ["Rate schedules"], 0, 0, commodity="power"
            )
        self.assertEqual([item["schedule_name"] for item in output], ["Electric"])

    async def test_numbered_schedules_get_separate_excerpts_on_the_same_pdf_page(self):
        db = Mock()
        db.scans.update_one = AsyncMock()
        workbench = Workbench(db, None)
        page = (
            "## ELECTRIC RATE SCHEDULE\n"
            "## 010, RESIDENTIAL SERVICE\nSummer $0.079\n"
            "## 050, THREE-PHASE COMMERCIAL SERVICE\nEnergy $0.087\n"
            "## 050, THREE-PHASE COMMERCIAL SERVICE, continued\nDiscount 3%\n"
            "City Dividend for Utility Ownership All electric services pay 5%.\n"
        )

        async def extract(pages, start, end, *, code, model, charge_pass):
            self.assertEqual((start, end), (0, 0))
            self.assertIn("All electric services pay 5%", pages[0])
            if code == "010":
                self.assertIn("Summer $0.079", pages[0])
                self.assertNotIn("Discount 3%", pages[0])
            else:
                self.assertIn("Discount 3%", pages[0])
                self.assertNotIn("Summer $0.079", pages[0])
            return [
                {
                    "schedule_name": code,
                    "eligibility": {"summary": ""},
                    "charges": [
                        {
                            "type": "energy"
                            if charge_pass == "base"
                            else "minimum_bill",
                            "value": 1,
                        }
                    ],
                    "citations": [
                        {"field": "charges[0].value", "page": 1, "snippet": "1"}
                    ],
                }
            ]

        with (
            patch("api.workbench.read_pdf_pages", return_value=[page]),
            patch.object(workbench, "extract", side_effect=extract) as extract_mock,
        ):
            await workbench.scan("split", b"%PDF-", validate=False)

        self.assertEqual(
            [
                (call.kwargs["code"], call.kwargs["charge_pass"])
                for call in extract_mock.await_args_list
            ],
            [("010", "base"), ("010", "add_on"), ("050", "base"), ("050", "add_on")],
        )
        results = [
            call.args[1]["$push"]["results"]
            for call in db.scans.update_one.await_args_list
            if "$push" in call.args[1]
        ]
        self.assertEqual(
            [
                (item["page_start"], item["page_end"], item["schedule_code"])
                for item in results
            ],
            [(1, 1, "010"), (1, 1, "050")],
        )
        self.assertEqual(
            [item["schedules"][0]["schedule_code"] for item in results], ["010", "050"]
        )
        self.assertEqual(
            [
                (cite["field"], cite["page"])
                for cite in results[0]["schedules"][0]["citations"]
            ],
            [("charges[0].value", 1), ("charges[1].value", 1), ("schedule_code", 1)],
        )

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
        pages = ["Standard Rate   RS", "Standard Rate   GS"]
        schedule = {
            "schedule_name": "Residential",
            "eligibility": {"summary": ""},
            "charges": [],
            "citations": [],
        }
        workbench.extract = AsyncMock(
            side_effect=[[schedule], [], ValueError("bad output"), []]
        )

        with (
            patch("api.workbench.read_pdf_pages", return_value=pages),
            self.assertLogs("api.workbench", level="ERROR"),
        ):
            await workbench.scan("example", b"%PDF-", validate=False)

        changes = [call.args[1] for call in db.scans.update_one.await_args_list]
        self.assertEqual(changes[1]["$set"], {"status": "mapping"})
        self.assertEqual(changes[2]["$set"]["total"], 2)
        batches = [change for change in changes if "$push" in change]
        first = batches[0]["$push"]["results"]["schedules"][0]
        self.assertEqual(first["schedule_name"], schedule["schedule_name"])
        self.assertEqual(first["validation"]["status"], "skipped")
        self.assertIn({"$set": {"completed": 2}}, changes)
        self.assertIn("error", batches[1]["$push"]["results"])
        self.assertEqual(changes[-1]["$set"]["status"], "partial")

    def test_result_from_an_interrupted_scan_is_recoverable(self):
        result = present_scan(
            {"_id": "example", "status": "extracting", "results": [1]},
            None,
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["results"], [1])

    def test_pdf_ranges_for_browser_viewers(self):
        self.assertEqual(pdf_range(None, 100), (0, 99))
        self.assertEqual(pdf_range("bytes=5-10", 100), (5, 10))
        self.assertEqual(pdf_range("bytes=-10", 100), (90, 99))
        self.assertEqual(pdf_range("bytes=95-", 100), (95, 99))
        with self.assertRaises(HTTPException) as error:
            pdf_range("bytes=100-", 100)
        self.assertEqual(error.exception.status_code, 416)

    async def test_scan_publishes_one_revision_for_a_split_schedule(self):
        db = Mock()
        db.scans.update_one = AsyncMock()
        workbench = Workbench(db, None)
        workbench.extract = AsyncMock(
            side_effect=[
                [
                    {
                        "schedule_name": "Residential",
                        "schedule_code": "RS",
                        "eligibility": {"summary": ""},
                        "charges": [{"type": "energy", "value": 0.12}],
                        "citations": [
                            {"field": "charges[0].value", "page": 1, "snippet": "$0.12"}
                        ],
                    }
                ],
                [],
                [
                    {
                        "schedule_name": "Residential continuation",
                        "schedule_code": "RS",
                        "eligibility": {"summary": ""},
                        "charges": [{"type": "customer", "value": 1}],
                        "citations": [
                            {"field": "charges[0].value", "page": 2, "snippet": "$1"}
                        ],
                    }
                ],
                [],
            ]
        )
        pages = ["Standard Rate   RS\nEnergy $0.12", "Standard Rate   RS\nCustomer $1"]
        with (
            patch("api.workbench.read_pdf_pages", return_value=pages),
            patch("api.tariffs.CHAR_BUDGET", 40),
        ):
            await workbench.scan("example", b"%PDF-")
        changes = [call.args[1] for call in db.scans.update_one.await_args_list]
        results = [
            change["$push"]["results"] for change in changes if "$push" in change
        ]
        self.assertEqual(len(results), 1)
        self.assertEqual(len(results[0]["schedules"]), 1)
        schedule = results[0]["schedules"][0]
        self.assertEqual([item["value"] for item in schedule["charges"]], [0.12, 1])
        self.assertEqual(schedule["validation"]["status"], "passed")
        self.assertEqual(workbench.extract.await_count, 4)

    async def test_extraction_passes_model_and_validates_structured_output(self):
        import json

        def generate(request):
            body = json.loads(request.content)
            self.assertEqual(request.url.path, "/api/generate")
            self.assertEqual(body["model"], "fixture")
            self.assertIn("schedule RS", body["prompt"])
            self.assertIn("--- PAGE 2 ---", body["prompt"])
            return httpx.Response(
                200,
                json={
                    "response": json.dumps(
                        {
                            "schedules": [
                                {
                                    "schedule_name": "Residential",
                                    "eligibility": {"summary": ""},
                                    "charges": [],
                                    "citations": [],
                                }
                            ]
                        }
                    ),
                },
            )

        async with httpx.AsyncClient(
            base_url="http://ollama", transport=httpx.MockTransport(generate)
        ) as client:
            schedules = await Workbench(None, client).extract(
                ["cover", "Customer charge"], 1, 1, code="RS", model="fixture"
            )
        self.assertEqual(schedules[0]["schedule_name"], "Residential")

    async def test_download_failure_is_reported(self):
        transport = httpx.MockTransport(
            lambda _: httpx.Response(200, text='{"error":"unavailable"}\n')
        )
        async with httpx.AsyncClient(
            base_url="http://ollama", transport=transport
        ) as client:
            workbench = Workbench(None, client)
            with self.assertLogs("api.workbench", level="ERROR"):
                await workbench.pull_model()
        self.assertEqual(workbench.pull_state["status"], "failed")
