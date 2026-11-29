# justfile — ratescan
#
# Behavior:
# - Running `just` with no args prints the full recipe list (with descriptions).
# - Each recipe has an annotation comment that appears in `just --list`.
#
# Assumptions:
# - Docker Compose v2: `docker compose ...`
# - docker-compose.yaml is in repo root
# - Services: mongo, ollama, api, frontend

set dotenv-load := true
set shell := ["bash", "-eu", "-o", "pipefail", "-c"]

# -------- Config --------
compose := "docker compose"

# Hosts/ports (override via .env if you want)
API_BASE := env_var_or_default("API_BASE", "http://localhost:8000")
OLLAMA_BASE := env_var_or_default("OLLAMA_BASE", "http://localhost:11434")
MONGO_HOST := env_var_or_default("MONGO_HOST", "localhost")
MONGO_PORT := env_var_or_default("MONGO_PORT", "27017")

# Show all recipes (with annotations) when running `just` alone
default:
  @just --list

# -------------------------
# Lifecycle
# -------------------------

# Pull images, build local services, and start the full stack (recommended first run)
setup:
  @echo "==> Pulling images..."
  {{compose}} pull
  @echo "==> Building local images..."
  {{compose}} build
  @echo "==> Starting stack..."
  {{compose}} up -d
  @echo "==> Done."

# Build and start the stack, then wait for API readiness
up:
  {{compose}} up --build --wait

# Stop and remove containers (preserves volumes)
down:
  {{compose}} down

# Stop and remove containers AND volumes (DELETES Mongo + Ollama data)
nuke:
  {{compose}} down -v

# Restart the stack (down + up)
restart:
  {{compose}} down
  {{compose}} up -d

# Rebuild images (no start)
build:
  {{compose}} build

# Pull latest images (no build)
pull:
  {{compose}} pull

# Show running services and status
ps:
  {{compose}} ps

# -------------------------
# Logs
# -------------------------

# Tail logs for all services (follow)
logs:
  {{compose}} logs -f --tail=200

# Tail logs for a specific service (follow): `just logs-service api`
logs-service service:
  {{compose}} logs -f --tail=200 {{service}}

# Print a log snapshot for a specific service (no follow): `just logs-once api`
logs-once service:
  {{compose}} logs --tail=400 {{service}}

# Tail API logs
logs-api:
  {{compose}} logs -f --tail=200 api

# Tail Mongo logs
logs-mongo:
  {{compose}} logs -f --tail=200 mongo

# Tail Ollama logs
logs-ollama:
  {{compose}} logs -f --tail=200 ollama

# -------------------------
# Connectivity checks
# -------------------------

# Run all connectivity checks (Mongo, Ollama, API)
check: check-mongo check-ollama check-api
  @echo "==> All checks passed."

# Ping MongoDB (uses host mongosh if available, else execs inside mongo container)
check-mongo:
  @echo "==> Checking MongoDB..."
  @if command -v mongosh >/dev/null 2>&1; then \
    mongosh "mongodb://{{MONGO_HOST}}:{{MONGO_PORT}}/admin" --quiet --eval 'db.runCommand({ ping: 1 })' >/dev/null; \
  else \
    {{compose}} exec -T mongo mongosh --quiet --eval 'db.runCommand({ ping: 1 })' >/dev/null; \
  fi
  @echo "MongoDB OK"

# Verify Ollama responds (/api/tags)
check-ollama:
  @echo "==> Checking Ollama..."
  @curl -fsS "{{OLLAMA_BASE}}/api/tags" >/dev/null
  @echo "Ollama OK"

# Verify API liveness and MongoDB readiness
check-api:
  @echo "==> Checking API..."
  @curl -fsS "{{API_BASE}}/healthz" >/dev/null
  @curl -fsS "{{API_BASE}}/readyz" >/dev/null
  @echo "API OK"

# -------------------------
# Debug helpers
# -------------------------

# Open a shell in a running service container: `just sh api`
sh service:
  {{compose}} exec {{service}} bash

# Show recent docker compose events (last 30 minutes)
events:
  {{compose}} events --since 30m

# Print the resolved compose config
config:
  {{compose}} config

# Curl the API (path defaults to "/"): `just curl-api /openapi.json`
curl-api path="/":
  @curl -fsS "{{API_BASE}}{{path}}" | sed -e 's/^/API: /'

# Curl the Ollama endpoint (path defaults to "/api/tags")
curl-ollama path="/api/tags":
  @curl -fsS "{{OLLAMA_BASE}}{{path}}" | sed -e 's/^/OLLAMA: /'

# Wait for core services to come up (polls API readiness and Ollama)
wait:
  @echo "==> Waiting for services..."
  @for i in {1..60}; do \
    if curl -fsS "{{API_BASE}}/readyz" >/dev/null 2>&1 && \
       curl -fsS "{{OLLAMA_BASE}}/api/tags" >/dev/null 2>&1; then \
      echo "Core services are up."; exit 0; \
    fi; \
    sleep 1; \
  done; \
  echo "Timed out waiting for services."; exit 1

# Rebuild and restart everything (down -> build -> up)
reup:
  {{compose}} down
  {{compose}} build
  {{compose}} up -d

# -------------------------
# Ollama model management
# -------------------------

# Pull an Ollama model into the ollama volume (usage: just ollama-pull qwen2.5:7b-instruct)
ollama-pull model:
  @echo "==> Pulling Ollama model: {{model}}"
  {{compose}} exec -T ollama ollama pull {{model}}

# List installed Ollama models (in the ollama volume)
ollama-list:
  @echo "==> Listing Ollama models..."
  {{compose}} exec -T ollama ollama list

# Show details for a single Ollama model (usage: just ollama-show qwen2.5:7b-instruct)
ollama-show model:
  @echo "==> Showing Ollama model: {{model}}"
  {{compose}} exec -T ollama ollama show {{model}}

# Remove an Ollama model from the volume (usage: just ollama-rm qwen2.5:7b-instruct)
ollama-rm model:
  @echo "==> Removing Ollama model: {{model}}"
  {{compose}} exec -T ollama ollama rm {{model}}

# Force-remove an Ollama model (if supported by your ollama version) (usage: just ollama-rm-force qwen2.5:7b-instruct)
ollama-rm-force model:
  @echo "==> Force-removing Ollama model: {{model}}"
  {{compose}} exec -T ollama ollama rm --force {{model}}

# Query the Ollama HTTP API for installed models (requires curl on host)
ollama-tags:
  @echo "==> GET {{OLLAMA_BASE}}/api/tags"
  @curl -fsS "{{OLLAMA_BASE}}/api/tags" | sed -e 's/^/OLLAMA: /'

# -------------------------
# Mongo utilities
# -------------------------

# Open an interactive mongosh inside the mongo container
mongo-shell:
  @echo "==> Opening mongosh (inside container)..."
  {{compose}} exec mongo mongosh

# Quick Mongo ping (container)
mongo-ping:
  @echo "==> Pinging MongoDB..."
  {{compose}} exec -T mongo mongosh --quiet --eval 'db.runCommand({ ping: 1 })' >/dev/null
  @echo "MongoDB OK"

# List databases
mongo-dbs:
  {{compose}} exec -T mongo mongosh --quiet --eval 'db.adminCommand("listDatabases")'

# -------------------------
# Per-container convenience
# -------------------------

# Shell into API container
sh-api:
  {{compose}} exec api sh

# Shell into ollama container
sh-ollama:
  {{compose}} exec ollama bash

# Restart an individual service (usage: just restart-service api)
restart-service service:
  {{compose}} restart {{service}}

# Stop an individual service (usage: just stop-service api)
stop-service service:
  {{compose}} stop {{service}}

# Start an individual service (usage: just start-service api)
start-service service:
  {{compose}} start {{service}}

