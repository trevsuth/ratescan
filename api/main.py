"""HTTP entry point for the RateScan service."""

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

from api.benchmarks import router as benchmark_router
from api.workbench import Workbench, router

log = logging.getLogger(__name__)
DEFAULT_MONGO_URI = "mongodb://localhost:27017/ratescan"


class DocumentMetadata(BaseModel):
    doc_id: str
    ingested_at: datetime


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with AsyncMongoClient(
        os.getenv("MONGO_URI", DEFAULT_MONGO_URI), timeoutMS=2000
    ) as client:
        app.state.db = client.get_default_database("ratescan")
        async with httpx.AsyncClient(
            base_url=os.getenv("OLLAMA_URL", "http://localhost:11434")
        ) as ollama:
            workbench = Workbench(app.state.db, ollama)
            app.state.workbench = workbench
            try:
                yield
            finally:
                await workbench.close()


app = FastAPI(title="RateScan", version="0.1.0", lifespan=lifespan)
app.include_router(router)
app.include_router(benchmark_router)


@app.exception_handler(PyMongoError)
async def mongo_unavailable(request: Request, exc: PyMongoError) -> JSONResponse:
    log.error("MongoDB operation failed for %s", request.url.path, exc_info=exc)
    return JSONResponse({"detail": "MongoDB unavailable."}, status_code=503)


@app.get("/healthz")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", responses={503: {"description": "MongoDB unavailable"}})
async def readiness(request: Request) -> dict[str, str]:
    try:
        await request.app.state.db.command("ping")
    except PyMongoError as exc:
        raise HTTPException(503, "MongoDB unavailable") from exc
    return {"status": "ready"}


@app.get(
    "/v1/documents/{doc_id}",
    responses={
        404: {"description": "Document not found"},
        503: {"description": "MongoDB unavailable"},
    },
)
async def get_document(doc_id: str, request: Request) -> DocumentMetadata:
    try:
        document = await request.app.state.db.documents.find_one(
            {"doc_id": doc_id}, {"_id": 0, "doc_id": 1, "ingested_at": 1}
        )
    except PyMongoError as exc:
        raise HTTPException(503, "MongoDB unavailable") from exc

    if document is None:
        raise HTTPException(404, "Document not found")
    return DocumentMetadata.model_validate(document)
