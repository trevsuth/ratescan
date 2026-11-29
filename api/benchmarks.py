"""Compare installed models using the same PDF and extraction pipeline."""

import asyncio
import hashlib
import logging
import re
from typing import Annotated
from uuid import uuid4

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from api.workbench import ACTIVE, read_upload, upload_filename
from poc.poc_extract import now_iso

router = APIRouter(prefix="/v1")
log = logging.getLogger(__name__)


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


def metrics_for(scan):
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
    return {
        "model": scan["model"],
        "status": scan["status"],
        "elapsed_seconds": scan.get("elapsed_seconds"),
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


async def run_benchmark(workbench, benchmark_id, models, pdf):
    db = workbench.db
    status = "completed"
    try:
        await db.benchmarks.update_one(
            {"_id": benchmark_id}, {"$set": {"status": "running"}}
        )
        for model in models:
            scan_id = uuid4().hex
            await db.scans.insert_one(
                {
                    "_id": scan_id,
                    "benchmark_id": benchmark_id,
                    "model": model,
                    "filename": "Comparison input",
                    "status": "queued",
                    "total": 0,
                    "completed": 0,
                    "results": [],
                }
            )
            await workbench.scan(scan_id, pdf, model=model)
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
    request: Request, model: Annotated[list[str], Query(min_length=2, max_length=4)]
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
        pdf = await read_upload(request)
        benchmark_id = uuid4().hex
        await workbench.db.benchmarks.insert_one(
            {
                "_id": benchmark_id,
                "filename": upload_filename(request),
                "document_sha256": hashlib.sha256(pdf).hexdigest(),
                "models": model,
                "status": "queued",
                "created_at": now_iso(),
            }
        )
        workbench.launch(
            benchmark_id,
            run_benchmark(workbench, benchmark_id, model, pdf),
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
    cursor = workbench.db.benchmarks.find().sort("created_at", -1)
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
    record["runs"] = [metrics_for(scan) for scan in scans]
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
