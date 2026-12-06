"""Compare installed models using the same PDF and extraction pipeline."""

import asyncio
import hashlib
import logging
import re
from io import BytesIO
from typing import Annotated
from uuid import uuid4

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ValidationError
from starlette.datastructures import UploadFile

from api.commodities import CommodityScope
from api.extraction import (
    DEFAULT_PDF_PARSER,
    PdfParser,
    now_iso,
    pdf_log,
    read_pdf_pages,
)
from api.golden import GoldenRecord, match_reference
from api.pairwise import (
    JudgeResult,
    differences,
    evidence_page_numbers,
    judge_prompt,
    verify_judgment,
)
from api.workbench import (
    ACTIVE,
    MAX_PAGES,
    MAX_UPLOAD,
    load_pdf,
    pdf_response,
    read_upload,
    save_pdf,
    upload_filename,
)

router = APIRouter(prefix="/v1")
log = logging.getLogger(__name__)
MAX_REFERENCE_BYTES = 1024 * 1024


async def installed_models(workbench):
    try:
        return await workbench.installed_models()
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise HTTPException(503, "Could not load installed Ollama models.") from exc


@router.get("/models")
async def get_models(request: Request):
    workbench = request.app.state.workbench
    models = sorted(await installed_models(workbench))
    download = {"model": workbench.pull_name, **workbench.pull_state}
    return {"models": models, "download": download}


class ModelDownload(BaseModel):
    model: str


@router.post("/models/pull", status_code=202)
async def download_model(body: ModelDownload, request: Request):
    model = body.model.strip()
    if len(model) > 160 or not re.fullmatch(
        r"(?:[\w-]+/)?[\w-][\w.-]*(?::[\w.-]+)?", model, re.ASCII
    ):
        raise HTTPException(422, "Enter an Ollama model name with an optional tag.")
    workbench = request.app.state.workbench
    async with workbench.start_lock:
        if workbench.running_scan or workbench.pulling:
            raise HTTPException(
                409, "Wait for the current scan, comparison, or download to finish."
            )
        workbench.launch_pull(model)
    return {"model": model, **workbench.pull_state}


@router.delete("/models", status_code=204)
async def remove_model(body: ModelDownload, request: Request):
    workbench = request.app.state.workbench
    async with workbench.start_lock:
        if workbench.running_scan or workbench.pulling:
            raise HTTPException(
                409, "Wait for the current scan, comparison, or download to finish."
            )
        if body.model not in await installed_models(workbench):
            raise HTTPException(404, "The model is no longer installed.")
        try:
            response = await workbench.ollama.request(
                "DELETE", "/api/delete", json={"model": body.model}
            )
            if response.status_code == 404:
                raise HTTPException(404, "The model is no longer installed.")
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(503, "Ollama could not remove the model.") from exc


def metrics_for(scan, golden=None):
    results = scan.get("results", [])
    schedules = [schedule for result in results for schedule in result["schedules"]]
    validation_issues = sum(
        sum(
            issue not in result.get("errors", [])
            for issue in schedule["validation"]["issues"]
        )
        for result in results
        for schedule in result["schedules"]
    )
    elapsed = scan.get("elapsed_seconds")
    attempted = scan["completed"]
    amount_lines = [
        (schedule, index)
        for schedule in schedules
        for index, charge in enumerate(schedule["charges"])
        if charge.get("value") is not None
    ]
    metrics = {
        "model": scan["model"],
        "status": scan["status"],
        "elapsed_seconds": elapsed,
        "seconds_per_excerpt": round(elapsed / attempted, 3)
        if elapsed is not None and attempted
        else None,
        "charge_amounts": len(amount_lines),
        "cited_charge_amounts": sum(
            any(
                cite["field"] == f"charges[{index}].value" and cite["snippet"].strip()
                for cite in schedule.get("citations", [])
            )
            for schedule, index in amount_lines
        ),
        "processed": scan["completed"],
        "planned": scan["total"],
        "extraction_issues": sum(len(result.get("errors", [])) for result in results)
        or int(bool(scan.get("error"))),
        "validation_issues": validation_issues,
        "unresolved_ranges": len(scan.get("coverage_validation", {}).get("issues", [])),
        "schedules": len(schedules),
        "charges": sum(len(schedule["charges"]) for schedule in schedules),
        "findings": [
            {"pages": f"{result['page_start']}–{result['page_end']}", "message": issue}
            for result in results
            for issue in dict.fromkeys(
                result.get("errors", [])
                + [
                    issue
                    for schedule in result["schedules"]
                    for issue in schedule["validation"]["issues"]
                ]
            )
        ],
        "schedules_with_findings": sum(
            schedule["validation"]["status"] == "issues" for schedule in schedules
        ),
        "error": scan.get("error"),
    }

    if golden is not None:
        metrics["reference"] = match_reference(golden, schedules)
    return metrics


async def benchmark_input(request):
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        return await read_upload(request), None, None
    async with request.form(max_files=2, max_fields=0) as form:
        pdf_file = form.get("pdf")
        golden_file = form.get("golden")
        if not isinstance(pdf_file, UploadFile) or not isinstance(
            golden_file, UploadFile
        ):
            raise HTTPException(422, "Supply a PDF and a golden-record JSON file.")
        pdf = await pdf_file.read(MAX_UPLOAD + 1)
        if len(pdf) > MAX_UPLOAD:
            raise HTTPException(413, "PDFs must be 30 MB or smaller.")
        if b"%PDF-" not in pdf[:1024]:
            raise HTTPException(422, "The uploaded file is not a PDF.")
        reference = await golden_file.read(MAX_REFERENCE_BYTES + 1)
        if len(reference) > MAX_REFERENCE_BYTES:
            raise HTTPException(422, "The golden record must be 1 MB or smaller.")
        try:
            golden = GoldenRecord.model_validate_json(reference)
        except ValidationError as exc:
            error = exc.errors(include_input=False)[0]
            location = " → ".join(str(part) for part in error["loc"])
            reason = f"{location}: {error['msg']}" if location else error["msg"]
            raise HTTPException(422, f"Invalid golden record. {reason}") from exc
        return pdf, golden, golden_file.filename or "Golden record"


async def run_benchmark(
    workbench,
    benchmark_id,
    models,
    pdf,
    parser: PdfParser = DEFAULT_PDF_PARSER,
    commodity: CommodityScope = "all",
):
    db = workbench.db
    status = "completed"
    try:
        await db.benchmarks.update_one(
            {"_id": benchmark_id}, {"$set": {"status": "running"}}
        )
        for model in models:
            scan_id = uuid4().hex
            pdf_log.info(
                "Comparison scan queued benchmark=%s job=%s model=%s",
                benchmark_id,
                scan_id,
                model,
            )
            await db.scans.insert_one(
                {
                    "_id": scan_id,
                    "benchmark_id": benchmark_id,
                    "model": model,
                    "parser": parser,
                    "commodity": commodity,
                    "filename": "Comparison input",
                    "status": "queued",
                    "total": 0,
                    "completed": 0,
                    "results": [],
                }
            )
            await workbench.scan(
                scan_id, pdf, model=model, parser=parser, commodity=commodity
            )
    except asyncio.CancelledError:
        status = "stopped" if workbench.stop_requested else "failed"
        raise
    except Exception:
        log.exception("Model comparison %s failed", benchmark_id)
        status = "failed"
    finally:
        await db.benchmarks.update_one(
            {"_id": benchmark_id},
            {"$set": {"status": status, "finished_at": now_iso()}},
        )


@router.post("/benchmarks", status_code=202)
async def start_benchmark(
    request: Request,
    model: Annotated[list[str], Query(min_length=2, max_length=4)],
    parser: PdfParser = DEFAULT_PDF_PARSER,
    commodity: CommodityScope = "all",
):
    if len(set(model)) != len(model):
        raise HTTPException(422, "Choose distinct models.")
    workbench = request.app.state.workbench
    async with workbench.start_lock:
        if workbench.running_scan or workbench.pulling:
            raise HTTPException(
                409, "Wait for the current scan, comparison, or download to finish."
            )
        if set(model) - set(await installed_models(workbench)):
            raise HTTPException(422, "Choose models installed on this Ollama server.")
        pdf, golden, golden_filename = await benchmark_input(request)
        if golden is not None and commodity != "all":
            golden.schedules = [
                schedule
                for schedule in golden.schedules
                if schedule.commodity in {None, commodity}
            ]
            if not golden.schedules:
                raise HTTPException(
                    422,
                    "The golden record contains no schedules for the selected commodity.",
                )
        benchmark_id = uuid4().hex
        await save_pdf(workbench.db, benchmark_id, pdf)
        await workbench.db.benchmarks.insert_one(
            {
                "_id": benchmark_id,
                "source_id": benchmark_id,
                "filename": upload_filename(request),
                "document_sha256": hashlib.sha256(pdf).hexdigest(),
                "models": model,
                "parser": parser,
                "commodity": commodity,
                "status": "queued",
                "created_at": now_iso(),
                **(
                    {
                        "golden_record": golden.model_dump(),
                        "golden_filename": golden_filename[:255],
                    }
                    if golden is not None
                    else {}
                ),
            }
        )
        workbench.launch(
            benchmark_id,
            run_benchmark(workbench, benchmark_id, model, pdf, parser, commodity),
            kind="benchmark",
        )
    return {"benchmark_id": benchmark_id}


def present_benchmark(record, running):
    record["benchmark_id"] = record.pop("_id")
    if record["status"] in {"queued", "running"} and record["benchmark_id"] != running:
        record["status"] = "failed"
        record["error"] = "Comparison interrupted before completion."
    return record


@router.get("/benchmarks")
async def list_benchmarks(request: Request):
    workbench = request.app.state.workbench
    cursor = workbench.db.benchmarks.find({}, {"golden_record": 0}).sort(
        "created_at", -1
    )
    return [
        present_benchmark(record, workbench.running_scan)
        for record in await cursor.to_list(30)
    ]


@router.get("/benchmarks/{benchmark_id}")
async def get_benchmark(benchmark_id: str, request: Request):
    workbench = request.app.state.workbench
    running = workbench.running_scan
    record = await workbench.db.benchmarks.find_one({"_id": benchmark_id})
    if record is None:
        raise HTTPException(404, "Comparison not found.")
    record = present_benchmark(record, running)
    scans = await workbench.db.scans.find({"benchmark_id": benchmark_id}).to_list(4)
    reference = record.pop("golden_record", None)
    golden = GoldenRecord.model_validate(reference) if reference is not None else None
    if golden is not None:
        record["golden_complete_document"] = golden.complete_document
    record["runs"] = [metrics_for(scan, golden) for scan in scans]
    for run in record["runs"]:
        if run["status"] in ACTIVE and running != benchmark_id:
            run["status"] = "stopped" if record["status"] == "stopped" else "failed"
    return record


@router.post("/benchmarks/{benchmark_id}/stop", status_code=204)
async def stop_benchmark(benchmark_id: str, request: Request):
    workbench = request.app.state.workbench
    async with workbench.start_lock:
        if not await workbench.db.benchmarks.find_one({"_id": benchmark_id}):
            raise HTTPException(404, "Comparison not found.")
        if workbench.running_scan == benchmark_id:
            await workbench.stop()
            await workbench.db.benchmarks.update_one(
                {"_id": benchmark_id, "status": {"$in": ["queued", "running"]}},
                {"$set": {"status": "stopped", "finished_at": now_iso()}},
            )


async def comparison_record(db, benchmark_id):
    record = await db.benchmarks.find_one({"_id": benchmark_id})
    if record is None:
        raise HTTPException(404, "Comparison not found.")
    return record


async def pairwise_rows(workbench, record, a, b):
    if a == b or {a, b} - set(record["models"]):
        raise HTTPException(422, "Choose two different models from this comparison.")
    if workbench.running_scan == record["_id"]:
        raise HTTPException(409, "Wait for the comparison to finish.")
    runs = await workbench.db.scans.find(
        {
            "benchmark_id": record["_id"],
            "model": {"$in": [a, b]},
        }
    ).to_list(2)
    outputs = {run["model"]: run for run in runs}
    if any(
        name not in outputs or outputs[name]["status"] not in {"completed", "partial"}
        for name in (a, b)
    ):
        raise HTTPException(
            409, "Both models need completed or partial extraction results."
        )
    reference = record.get("golden_record")
    golden = GoldenRecord.model_validate(reference) if reference is not None else None
    return differences(outputs[a]["results"], outputs[b]["results"], golden)


@router.get("/benchmarks/{benchmark_id}/differences")
async def get_differences(benchmark_id: str, a: str, b: str, request: Request):
    workbench = request.app.state.workbench
    record = await comparison_record(workbench.db, benchmark_id)
    rows = await pairwise_rows(workbench, record, a, b)
    return {"rows": rows, "has_pdf": bool(record.get("source_id"))}


@router.get("/benchmarks/{benchmark_id}/pdf")
async def get_comparison_pdf(benchmark_id: str, request: Request):
    db = request.app.state.db
    record = await comparison_record(db, benchmark_id)
    if not record.get("source_id"):
        raise HTTPException(404, "The source PDF was not retained for this comparison.")
    return await pdf_response(db, record["source_id"], request.headers.get("range"))


class JudgeRequest(BaseModel):
    a: str
    b: str
    difference_id: str
    judge_model: str
    acknowledge_participant: bool = False


@router.post("/benchmarks/{benchmark_id}/judge")
async def judge_difference(benchmark_id: str, body: JudgeRequest, request: Request):
    workbench = request.app.state.workbench
    async with workbench.start_lock:
        if workbench.running_scan or workbench.pulling:
            raise HTTPException(
                409, "Wait for the current scan, comparison, or download to finish."
            )
        record = await comparison_record(workbench.db, benchmark_id)
        participant = body.judge_model in record["models"]
        if participant and not body.acknowledge_participant:
            raise HTTPException(
                409, "Confirm that a participating model may repeat its own errors."
            )
        if body.judge_model not in await installed_models(workbench):
            raise HTTPException(422, "Choose an installed judge model.")
        if not record.get("source_id"):
            raise HTTPException(
                409, "The source PDF was not retained for this comparison."
            )
        rows = await pairwise_rows(workbench, record, body.a, body.b)
        row = next((item for item in rows if item["id"] == body.difference_id), None)
        if row is None:
            raise HTTPException(404, "Difference not found.")
        evidence_pages = evidence_page_numbers(row)
        if not evidence_pages:
            raise HTTPException(422, "This difference has no source pages to judge.")
        pdf = await load_pdf(workbench.db, record["source_id"])
        pages = await asyncio.to_thread(
            read_pdf_pages,
            BytesIO(pdf),
            max_pages=MAX_PAGES,
            parser=record.get("parser", "pypdf"),
            job_id=benchmark_id,
        )
        evidence = {
            page: pages[page - 1][:3000]
            for page in evidence_pages
            if page <= len(pages)
        }
        if not any(text.strip() for text in evidence.values()):
            raise HTTPException(422, "The selected PDF pages have no readable text.")
        try:
            response = await workbench.ollama.post(
                "/api/generate",
                json={
                    "model": body.judge_model,
                    "prompt": judge_prompt(row, evidence),
                    "format": JudgeResult.model_json_schema(),
                    "stream": False,
                    "options": {"temperature": 0, "num_ctx": 12288, "num_predict": 650},
                },
                timeout=120,
            )
            response.raise_for_status()
            judgment = JudgeResult.model_validate_json(response.json()["response"])
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise HTTPException(
                502, "The judge did not return a usable verdict."
            ) from exc
        return {
            "judge_model": body.judge_model,
            "participant": participant,
            **verify_judgment(judgment, evidence).model_dump(),
        }
