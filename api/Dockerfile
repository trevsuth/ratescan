FROM ghcr.io/astral-sh/uv:0.13.8 AS uv
FROM python:3.13-slim
COPY --from=uv /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-build --no-dev --no-install-project
COPY api/ api/
COPY poc/poc_extract.py poc/poc_extract.py

USER 65534:65534
CMD ["/app/.venv/bin/uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
