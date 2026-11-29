"""HTTP entry point for the RateScan service."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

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
        yield


app = FastAPI(title="RateScan", version="0.1.0", lifespan=lifespan)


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
