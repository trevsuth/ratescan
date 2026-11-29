"""Local model setup and tariff scans for the browser workbench."""

import asyncio
import hashlib
import json
import logging
import os
from io import BytesIO
from pathlib import PurePath
from uuid import uuid4

import httpx
from fastapi import APIRouter, HTTPException, Request
from pypdf.errors import PdfReadError

from poc.poc_extract import (
    PROMPT_VERSION,
    ExtractionPayload,
    build_prompt,
    cluster_ranges,
    collapse_ws,
    expand_ranges,
    now_iso,
    read_pdf_pages,
    score_pages,
)

router = APIRouter(prefix="/v1")
log = logging.getLogger(__name__)
MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b-instruct")
if ":" not in MODEL.rsplit("/", 1)[-1]:
    MODEL += ":latest"
MAX_UPLOAD = 30 * 1024 * 1024
MAX_PAGES = 500
PAGES_PER_BATCH = 3
ACTIVE = {"queued", "reading", "extracting"}


class Workbench:
    def __init__(self, db, ollama: httpx.AsyncClient):
        self.db = db
        self.ollama = ollama
        self.pull_task = None
        self.scan_task = None
        self.pull_state = {"status": "idle"}
        self.start_lock = asyncio.Lock()
        self.scan_id = None

    @property
    def running_scan(self):
        if self.scan_task and not self.scan_task.done():
            return self.scan_id
        return None

    async def close(self):
        tasks = [task for task in (self.pull_task, self.scan_task) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def model_ready(self):
        response = await self.ollama.get("/api/tags", timeout=5)
        response.raise_for_status()
        return any(MODEL == row.get("name") for row in response.json()["models"])

    async def pull_model(self):
        try:
            async with self.ollama.stream(
                "POST", "/api/pull", json={"model": MODEL, "stream": True}, timeout=120
            ) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    update = json.loads(line)
                    if update.get("error"):
                        raise ValueError(update["error"])
                    self.pull_state = {
                        "status": "pulling",
                        "message": update.get("status", "Downloading model"),
                        "completed": update.get("completed"),
                        "total": update.get("total"),
                    }
                    if update.get("status") == "success":
                        self.pull_state = {"status": "idle"}
                        return
            raise ValueError("Ollama ended the download before reporting success")
        except (httpx.HTTPError, ValueError):
            log.exception("Ollama model pull failed")
            self.pull_state = {
                "status": "failed",
                "message": "Model download failed. Check Ollama and try again.",
            }

    async def update_scan(self, scan_id, **fields):
        await self.db.scans.update_one({"_id": scan_id}, {"$set": fields})

    async def scan(self, scan_id, pdf):
        try:
            await self.update_scan(scan_id, status="reading")
            pages = await asyncio.to_thread(
                read_pdf_pages, BytesIO(pdf), max_pages=MAX_PAGES
            )
            del pdf
            if not any(page.strip() for page in pages):
                raise ValueError(
                    "The PDF has no readable text. Upload a text-based PDF."
                )
            batches = candidate_batches(pages)
            if not batches:
                raise ValueError("No candidate rate schedules were found in this PDF.")
            await self.update_scan(scan_id, status="extracting", total=len(batches))
            failures = 0
            for index, (start, end) in enumerate(batches, 1):
                progress = {"page_start": start + 1, "page_end": end + 1}
                await self.update_scan(scan_id, **progress)
                try:
                    schedules = await self.extract(pages, start, end)
                    progress["schedules"] = schedules
                except (httpx.HTTPError, ValueError, KeyError):
                    log.exception(
                        "Extraction failed for scan %s, pages %d–%d",
                        scan_id,
                        start + 1,
                        end + 1,
                    )
                    progress["error"] = "Ollama could not extract this page range."
                    failures += 1
                await self.db.scans.update_one(
                    {"_id": scan_id},
                    {"$set": {"completed": index}, "$push": {"results": progress}},
                )
            if failures == len(batches):
                raise ValueError(
                    "Every extraction batch failed. Check Ollama and try again."
                )
            await self.update_scan(
                scan_id,
                status="partial" if failures else "completed",
                finished_at=now_iso(),
            )
        except (PdfReadError, ValueError) as exc:
            await self.update_scan(
                scan_id, status="failed", error=str(exc), finished_at=now_iso()
            )
        except asyncio.CancelledError:
            await self.update_scan(
                scan_id,
                status="failed",
                error="Scan interrupted by API shutdown.",
                finished_at=now_iso(),
            )
            raise
        except Exception:
            log.exception("Scan %s failed", scan_id)
            await self.update_scan(
                scan_id,
                status="failed",
                error="Scan failed. Check the API logs.",
                finished_at=now_iso(),
            )

    async def extract(self, pages, start, end):
        excerpt = collapse_ws(
            "\n".join(
                f"--- PAGE {i + 1} ---\n{pages[i]}" for i in range(start, end + 1)
            )
        )
        response = await self.ollama.post(
            "/api/generate",
            json={
                "model": MODEL,
                "prompt": build_prompt(excerpt, allow_empty=True),
                "format": ExtractionPayload.model_json_schema(),
                "stream": False,
                "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 2400},
            },
            timeout=600,
        )
        response.raise_for_status()
        body = response.json()
        if body.get("done_reason") == "length":
            raise ValueError("Model output reached the token limit")
        payload = ExtractionPayload.model_validate_json(body["response"])
        return [item.model_dump() for item in payload.schedules]


def candidate_batches(pages):
    ranges = expand_ranges(cluster_ranges(score_pages(pages)), len(pages))
    batches = []
    next_page = 0
    for start, end in ranges:
        for offset in range(max(start, next_page), end + 1, PAGES_PER_BATCH):
            batches.append((offset, min(offset + PAGES_PER_BATCH - 1, end)))
        next_page = end + 1
    return batches


@router.get("/model")
async def get_model(request: Request):
    workbench = request.app.state.workbench
    if workbench.pull_task and not workbench.pull_task.done():
        return {"model": MODEL, **workbench.pull_state}
    try:
        if await workbench.model_ready():
            return {"model": MODEL, "status": "ready"}
    except (httpx.HTTPError, ValueError, KeyError):
        return {
            "model": MODEL,
            "status": "unavailable",
            "message": "Could not connect to Ollama.",
        }
    state = workbench.pull_state
    if state["status"] != "failed":
        state = {"status": "missing"}
    return {"model": MODEL, **state}


@router.post("/model/pull", status_code=202)
async def start_pull(request: Request):
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "Expected a JSON request.")
    workbench = request.app.state.workbench
    if not workbench.pull_task or workbench.pull_task.done():
        workbench.pull_state = {"status": "pulling", "message": "Starting download"}
        workbench.pull_task = asyncio.create_task(workbench.pull_model())
    return {"model": MODEL, **workbench.pull_state}


@router.post("/scans", status_code=202)
async def start_scan(request: Request):
    if request.headers.get("content-type", "").split(";")[0] != "application/pdf":
        raise HTTPException(415, "Upload a PDF file.")
    workbench = request.app.state.workbench
    async with workbench.start_lock:
        if workbench.running_scan:
            raise HTTPException(
                409, "A scan is already running. Wait for it to finish."
            )
        try:
            ready = await workbench.model_ready()
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise HTTPException(503, "Could not connect to Ollama.") from exc
        if not ready:
            raise HTTPException(409, "Download the model before starting a scan.")

        pdf = bytearray()
        async for chunk in request.stream():
            if len(pdf) + len(chunk) > MAX_UPLOAD:
                raise HTTPException(413, "PDFs must be 30 MB or smaller.")
            pdf.extend(chunk)
        if b"%PDF-" not in pdf[:1024]:
            raise HTTPException(422, "The uploaded file is not a PDF.")

        doc_id = "sha256:" + hashlib.sha256(pdf).hexdigest()
        scan_id = uuid4().hex
        await workbench.db.documents.update_one(
            {"doc_id": doc_id},
            {"$setOnInsert": {"doc_id": doc_id, "ingested_at": now_iso()}},
            upsert=True,
        )
        await workbench.db.scans.insert_one(
            {
                "_id": scan_id,
                "doc_id": doc_id,
                "filename": PurePath(
                    request.query_params.get("filename", "Tariff.pdf")
                ).name[:255],
                "model": MODEL,
                "prompt_version": f"{PROMPT_VERSION}+workbench_v1",
                "created_at": now_iso(),
                "status": "queued",
                "total": 0,
                "completed": 0,
                "results": [],
            }
        )
        workbench.scan_id = scan_id
        workbench.scan_task = asyncio.create_task(workbench.scan(scan_id, pdf))
        return {"scan_id": scan_id}


def present_scan(scan, running_scan):
    scan["scan_id"] = scan.pop("_id")
    if scan["scan_id"] != running_scan and scan["status"] in ACTIVE:
        scan["status"] = "failed"
        scan["error"] = "Scan was interrupted. Upload the PDF again to retry."
    return scan


@router.get("/scans/{scan_id}")
async def get_scan(scan_id: str, request: Request):
    running_scan = request.app.state.workbench.running_scan
    scan = await request.app.state.db.scans.find_one({"_id": scan_id})
    if scan is None:
        raise HTTPException(404, "Scan not found.")
    return present_scan(scan, running_scan)


@router.get("/scans")
async def list_scans(request: Request):
    running_scan = request.app.state.workbench.running_scan
    cursor = request.app.state.db.scans.find({}, {"results": 0}).sort("created_at", -1)
    scans = await cursor.to_list(30)
    return [present_scan(scan, running_scan) for scan in scans]
