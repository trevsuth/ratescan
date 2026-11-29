"""Local model setup and tariff scans for the browser workbench."""

import asyncio
import hashlib
import json
import logging
import os
import re
from copy import deepcopy
from io import BytesIO
from pathlib import PurePath
from typing import Literal
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from gridfs import AsyncGridFSBucket, NoFile
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat
from pymongo.errors import PyMongoError
from pypdf.errors import PdfReadError

from poc.poc_extract import (
    PROMPT_VERSION,
    ExtractionPayload,
    build_prompt,
    collapse_ws,
    now_iso,
    read_pdf_pages,
)

from api.tariffs import (
    document_map,
    extraction_ranges,
    assemble_schedules,
    code_key,
    validate_schedule,
)

router = APIRouter(prefix="/v1")
log = logging.getLogger(__name__)
MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b-instruct")
if ":" not in MODEL.rsplit("/", 1)[-1]:
    MODEL += ":latest"
MAX_UPLOAD = 30 * 1024 * 1024
MAX_PAGES = 500
ACTIVE = {"queued", "reading", "mapping", "extracting"}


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

    async def scan(self, scan_id, pdf, validate=True, target=None):
        try:
            await self.update_scan(scan_id, status="reading")
            pages = await asyncio.to_thread(
                read_pdf_pages,
                BytesIO(pdf),
                max_pages=MAX_PAGES,
                page_range=(target["page_start"], target["page_end"])
                if target
                else None,
            )
            del pdf
            if not any(page.strip() for page in pages):
                raise ValueError(
                    "The PDF has no readable text. Upload a text-based PDF."
                )
            await self.update_scan(scan_id, status="mapping")
            mapping = [target] if target else document_map(pages)
            batches = list(extraction_ranges(pages, mapping))
            await self.update_scan(
                scan_id,
                status="extracting",
                total=len(batches),
                document_map=mapping,
                page_count=len(pages),
            )
            if validate:
                unresolved = [
                    f"Pages {section['page_start']}–{section['page_end']}: "
                    + section.get("boundary_note", "No confirmed schedule boundaries.")
                    for section in mapping
                    if section["kind"] == "unresolved"
                ]
                await self.update_scan(
                    scan_id,
                    coverage_validation={
                        "status": "issues" if unresolved else "passed",
                        "issues": unresolved,
                    },
                )
            if not batches:
                await self.update_scan(
                    scan_id, status="completed", finished_at=now_iso()
                )
                return
            failures = 0
            completed = 0
            usable_sections = 0
            for section in mapping:
                fragments = []
                errors = []
                for start, end in extraction_ranges(pages, [section]):
                    await self.update_scan(
                        scan_id, page_start=start + 1, page_end=end + 1
                    )
                    try:
                        fragments.extend(
                            await self.extract(
                                pages,
                                start,
                                end,
                                code=section["code"]
                                if section["kind"] == "schedule"
                                else None,
                            )
                        )
                    except (httpx.HTTPError, ValueError, KeyError):
                        log.exception(
                            "Extraction failed for scan %s, pages %d–%d",
                            scan_id,
                            start + 1,
                            end + 1,
                        )
                        errors.append(
                            f"Ollama could not extract pages {start + 1}–{end + 1}."
                        )
                        failures += 1
                    completed += 1
                    await self.update_scan(scan_id, completed=completed)
                if section["kind"] == "non_schedule":
                    continue
                start, end = section["page_start"] - 1, section["page_end"] - 1
                schedules = assemble_schedules(fragments, section, pages)
                if not schedules and section["kind"] == "schedule" and not errors:
                    errors.append("No schedule was returned for this mapped range.")
                    failures += 1
                if schedules or not errors:
                    usable_sections += 1
                result = {
                    "page_start": start + 1,
                    "page_end": end + 1,
                    "schedules": [],
                }
                for schedule in schedules:
                    checks = (
                        validate_schedule(
                            schedule,
                            pages,
                            start,
                            end,
                            reconcile_rows=len(schedules) == 1
                            or (
                                section["kind"] == "schedule"
                                and code_key(schedule.get("schedule_code"))
                                == code_key(section["code"])
                            ),
                        )
                        if validate
                        else {
                            "status": "skipped",
                            "issues": [],
                        }
                    )
                    if validate:
                        checks["issues"].extend(errors)
                        if (
                            section["kind"] == "schedule"
                            and schedule.get("schedule_code")
                            and code_key(schedule["schedule_code"])
                            != code_key(section["code"])
                        ):
                            checks["issues"].append(
                                "Extracted schedule code differs from the map."
                            )
                        if checks["issues"]:
                            checks["status"] = "issues"
                    result["schedules"].append(
                        {
                            **schedule,
                            "revision_id": uuid4().hex,
                            "validation": checks,
                        }
                    )
                if errors:
                    result["error"] = " ".join(errors)
                await self.db.scans.update_one(
                    {"_id": scan_id}, {"$push": {"results": result}}
                )
            if failures and not usable_sections:
                raise ValueError("Every extraction excerpt failed.")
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

    async def extract(self, pages, start, end, *, code=None):
        excerpt = collapse_ws(
            "\n".join(
                f"--- PAGE {i + 1} ---\n{pages[i]}" for i in range(start, end + 1)
            )
        )
        prompt = build_prompt(excerpt, allow_empty=True)
        if code:
            prompt = (
                f"The document map expects schedule {code} on these pages. "
                "If a page continues that schedule, return its charges or period definitions "
                "even when the heading and prices appear on different pages. Use the expected "
                "schedule code for its fragments. Do not attribute a distinct schedule to it.\n"
                + prompt
            )
        response = await self.ollama.post(
            "/api/generate",
            json={
                "model": MODEL,
                "prompt": prompt,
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


async def save_pdf(db, scan_id, pdf):
    await AsyncGridFSBucket(db).upload_from_stream_with_id(scan_id, "tariff.pdf", pdf)


async def open_pdf(db, source_id):
    try:
        return await AsyncGridFSBucket(db).open_download_stream(source_id)
    except NoFile as exc:
        raise HTTPException(404, "Original PDF is unavailable for this scan.") from exc


async def load_pdf(db, source_id):
    stream = await open_pdf(db, source_id)
    async with stream:
        return await stream.read()


async def scan_record(db, scan_id):
    record = await db.scans.find_one({"_id": scan_id})
    if record is None:
        raise HTTPException(404, "Scan not found.")
    return record


def launch_scan(workbench, scan_id, pdf, validate, target=None):
    workbench.scan_id = scan_id
    workbench.scan_task = asyncio.create_task(
        workbench.scan(scan_id, pdf, validate, target)
    )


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
async def start_scan(request: Request, validate: bool = True):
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
        await save_pdf(workbench.db, scan_id, bytes(pdf))
        await workbench.db.scans.insert_one(
            {
                "_id": scan_id,
                "doc_id": doc_id,
                "filename": PurePath(
                    request.query_params.get("filename", "Tariff.pdf")
                ).name[:255],
                "model": MODEL,
                "prompt_version": f"{PROMPT_VERSION}+workbench_v3",
                "source_id": scan_id,
                "validation_enabled": validate,
                "created_at": now_iso(),
                "status": "queued",
                "total": 0,
                "completed": 0,
                "results": [],
            }
        )
        launch_scan(workbench, scan_id, pdf, validate)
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
    scan = await scan_record(request.app.state.db, scan_id)
    for path, schedule in scan_schedules(scan):
        schedule.setdefault("revision_id", revision_key(scan_id, path, schedule))
    return present_scan(scan, running_scan)


@router.delete("/scans/{scan_id}", status_code=204)
async def delete_scan(scan_id: str, request: Request):
    workbench = request.app.state.workbench
    db = workbench.db
    async with workbench.start_lock:
        if workbench.running_scan == scan_id:
            raise HTTPException(409, "Wait for the scan to finish before deleting it.")
        scan = await scan_record(db, scan_id)
        await db.scans.delete_one({"_id": scan_id})
        source_id = scan.get("source_id")
        if source_id:
            try:
                if not await db.scans.find_one({"source_id": source_id}, {"_id": 1}):
                    await AsyncGridFSBucket(db).delete(source_id)
            except NoFile:
                pass
            except PyMongoError:
                log.exception("Could not clean up PDF for deleted scan %s", scan_id)


@router.get("/scans")
async def list_scans(request: Request):
    running_scan = request.app.state.workbench.running_scan
    cursor = request.app.state.db.scans.find(
        {},
        {"results": 0, "document_map": 0, "revision_history": 0, "review_history": 0},
    ).sort("created_at", -1)
    scans = await cursor.to_list(30)
    return [present_scan(scan, running_scan) for scan in scans]


def pdf_range(value, size):
    if value is None:
        return 0, size - 1
    match = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", value)
    if match and any(match.groups()):
        first, last = match.groups()
        start = int(first) if first else max(0, size - int(last))
        end = min(int(last), size - 1) if first and last else size - 1
        if start <= end:
            return start, end
    raise HTTPException(
        416,
        "PDF byte range is not satisfiable.",
        headers={
            "Content-Range": f"bytes */{size}",
        },
    )


async def pdf_chunks(stream, start, end):
    async with stream:
        await stream.seek(start)
        remaining = end - start + 1
        while remaining:
            chunk = await stream.read(min(remaining, 256 * 1024))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


@router.get("/scans/{scan_id}/pdf")
async def get_pdf(scan_id: str, request: Request):
    db = request.app.state.db
    record = await scan_record(db, scan_id)
    stream = await open_pdf(db, record.get("source_id", scan_id))
    byte_range = request.headers.get("range")
    size = stream.length
    try:
        start, end = pdf_range(byte_range, size)
    except HTTPException:
        await stream.close()
        raise
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": 'inline; filename="tariff.pdf"',
        "Content-Length": str(end - start + 1),
        "X-Content-Type-Options": "nosniff",
    }
    if byte_range:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(
        pdf_chunks(stream, start, end),
        media_type="application/pdf",
        status_code=206 if byte_range else 200,
        headers=headers,
    )


@router.post("/scans/{scan_id}/retry", status_code=202)
async def retry_schedule(
    scan_id: str, page_start: int, request: Request, validate: bool = True
):
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "Expected a JSON request.")
    workbench = request.app.state.workbench
    async with workbench.start_lock:
        if workbench.running_scan:
            raise HTTPException(409, "A scan is already running.")
        original = await scan_record(workbench.db, scan_id)
        target = next(
            (
                item
                for item in original.get("document_map", [])
                if item["page_start"] == page_start and item["kind"] != "non_schedule"
            ),
            None,
        )
        if target is None:
            raise HTTPException(404, "Mapped range not found.")
        try:
            ready = await workbench.model_ready()
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise HTTPException(503, "Could not connect to Ollama.") from exc
        if not ready:
            raise HTTPException(409, "Download the model before starting a scan.")
        source_id = original.get("source_id", scan_id)
        pdf = await load_pdf(workbench.db, source_id)
        retry_id = uuid4().hex
        await workbench.db.scans.insert_one(
            {
                "_id": retry_id,
                "parent_scan_id": scan_id,
                "source_id": source_id,
                "doc_id": original["doc_id"],
                "filename": original["filename"],
                "model": MODEL,
                "prompt_version": f"{PROMPT_VERSION}+workbench_v3",
                "validation_enabled": validate,
                "created_at": now_iso(),
                "status": "queued",
                "total": 0,
                "completed": 0,
                "results": [],
            }
        )
        launch_scan(workbench, retry_id, pdf, validate, target)
        return {"scan_id": retry_id}


class Review(BaseModel):
    approved: bool


class ChargeCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index: int
    type: str | None = Field(default=None, max_length=100)
    value: FiniteFloat | None = None
    unit: str | None = Field(default=None, max_length=100)
    structure: str | None = Field(default=None, max_length=100)
    phase: Literal[1, 3] | None = None
    periods: list[str] | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=2000)
    reason: str = Field(min_length=1, max_length=500)


def scan_schedules(record):
    for batch_index, batch in enumerate(record.get("results", [])):
        for index, schedule in enumerate(batch.get("schedules", [])):
            yield f"results.{batch_index}.schedules.{index}", schedule


def revision_key(scan_id, path, schedule):
    return (
        schedule.get("revision_id")
        or uuid5(NAMESPACE_URL, f"ratescan:{scan_id}:{path}").hex
    )


def find_revision(record, revision_id):
    for path, schedule in scan_schedules(record):
        if revision_key(record["_id"], path, schedule) == revision_id:
            return path, schedule
    raise HTTPException(404, "Schedule revision not found.")


def change_charge(revised, change):
    charge = revised["charges"][change.index]
    updates = change.model_dump(exclude_unset=True, exclude={"index", "reason"})
    if "type" in updates and not (updates["type"] or "").strip():
        raise HTTPException(422, "Enter a charge type.")
    applicability = charge.get("applicability") or {}
    changed = []
    for field, value in updates.items():
        target = charge
        path = field
        if field in {"phase", "periods"}:
            target = applicability
            path = f"applicability.{field}"
        if field == "periods":
            value = list(dict.fromkeys(value or []))
            names = {period["name"] for period in revised.get("periods", [])}
            if set(value) - names:
                raise HTTPException(422, "Select periods from this schedule.")
        if target.get(field, [] if field == "periods" else None) != value:
            target[field] = value
            changed.append(path)
    if not changed:
        raise HTTPException(422, "Change at least one charge field.")
    if applicability:
        charge["applicability"] = applicability
    roots = {f"charges[{change.index}].{field}" for field in changed}
    revised["citations"] = [
        cite
        for cite in revised.get("citations", [])
        if cite["field"] != f"charges[{change.index}]"
        and not any(
            cite["field"] == root or cite["field"].startswith((root + ".", root + "["))
            for root in roots
        )
    ]
    return changed


@router.put("/scans/{scan_id}/revisions/{revision_id}/review")
async def review_schedule(
    scan_id: str, revision_id: str, review: Review, request: Request
):
    db = request.app.state.db
    path, original = find_revision(await scan_record(db, scan_id), revision_id)
    event = {"revision_id": revision_id, "approved": review.approved, "at": now_iso()}
    result = await db.scans.update_one(
        {"_id": scan_id, f"{path}.revision_id": original.get("revision_id")},
        {
            "$set": {f"{path}.review": event, f"{path}.revision_id": revision_id},
            "$push": {"review_history": event},
        },
    )
    if not result.matched_count:
        raise HTTPException(409, "Schedule changed. Reload the scan.")
    return event


@router.post("/scans/{scan_id}/revisions/{revision_id}/correct")
async def correct_charge(
    scan_id: str, revision_id: str, change: ChargeCorrection, request: Request
):
    db = request.app.state.db
    path, original = find_revision(await scan_record(db, scan_id), revision_id)
    if not 0 <= change.index < len(original["charges"]) or not change.reason.strip():
        raise HTTPException(422, "Select a charge and supply a correction reason.")
    revised = deepcopy(original)
    revised.pop("review", None)
    revised["revision_id"] = uuid4().hex
    changed = change_charge(revised, change)
    revised["validation"] = {
        "status": "skipped",
        "issues": ["Charge changed during manual review."],
    }
    revised["correction"] = {
        "previous_revision_id": revision_id,
        "reason": change.reason.strip(),
        "charge_index": change.index,
        "fields": changed,
        "at": now_iso(),
    }
    result = await db.scans.update_one(
        {
            "_id": scan_id,
            f"{path}.revision_id": original.get("revision_id"),
            f"{path}.review": original.get("review"),
        },
        {
            "$set": {path: revised},
            "$push": {"revision_history": {**original, "revision_id": revision_id}},
        },
    )
    if not result.matched_count:
        raise HTTPException(409, "Schedule changed. Reload the scan.")
    return revised
