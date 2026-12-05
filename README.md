# Platform Foundation

> Foundation repository for building production-grade AI Platform Engineering projects.

---

## Vision

This repository establishes the engineering standards, project structure, documentation practices, automation, and development environment used across all AI Platform Engineering projects in this portfolio.

Rather than building isolated demos, the objective is to build a cohesive platform that demonstrates real-world engineering practices used to deploy, operate, and maintain AI systems.

---

## Goals

- Build production-quality AI Platform projects
- Follow Platform Engineering best practices
- Emphasize reproducibility and automation
- Document architecture and design decisions
- Maintain consistent project standards

---

## Repository Structure

```text
docs/                  Documentation, architecture notes, and ADRs
scripts/               Bootstrap, doctor, and shared shell helpers
.github/workflows/     Continuous integration checks
Makefile               Primary developer command interface
CONTRIBUTING.md        Contribution standards and review expectations
```

---

## Quick Start

Use the `Makefile` as the primary interface for local development.

### Bootstrap developer tools

```bash
make bootstrap
```

The bootstrap command installs common CLI tools with Homebrew. It is designed to be safe to run repeatedly and reports tools that are already installed.

### Run platform doctor

```bash
make doctor
```

Doctor validates required command-line tools, local services, and expected local model availability.


### Configure and run the local platform

Compose requires three local credentials: `API_AUTH_KEY` for clients calling
the FastAPI application, `LITELLM_API_KEY` shared by the application and
LiteLLM, and `GRAFANA_ADMIN_PASSWORD` for Grafana. `API_AUTH_KEY` and
`LITELLM_API_KEY` serve different purposes: the former authenticates incoming
requests to `/`, `/chat`, and `/rag`; the latter authenticates the application's
outgoing requests to LiteLLM. Do not commit `.env` or put real credentials in
`.env.example`. The following command creates a private `.env` from the
template, generates all three values without printing them, and refuses to
overwrite an existing file:

```bash
python3 - <<'PY'
import os
from pathlib import Path
import secrets

os.umask(0o077)
env_file = Path(".env")
if env_file.exists():
    raise SystemExit(".env already exists; leaving it unchanged")

contents = Path(".env.example").read_text()
for name in ("API_AUTH_KEY", "LITELLM_API_KEY", "GRAFANA_ADMIN_PASSWORD"):
    contents = contents.replace(f"{name}=\n", f"{name}={secrets.token_urlsafe(32)}\n")
with env_file.open("x") as local_config:
    local_config.write(contents)
PY
```

If `.env` already exists, this setup leaves it unchanged. Set the required
variables with a local editor or password manager rather than putting their
values in a shell command.

Compose reads `.env` automatically. Host-run Python examples load it through
the application's `python-dotenv` settings integration. The file is parsed as
dotenv data and is never executed as shell code; environment variables already
set in the process take precedence.

Validate the Compose configuration without starting services:

```bash
docker compose config --quiet
```

Start the local platform with Docker Compose v2:

```bash
docker compose up -d
```

Published host ports are bound to `127.0.0.1` and are intended for use from
this machine:

| Service | Local URL |
|----------|-----------|
| FastAPI | http://127.0.0.1:8000 |
| LiteLLM | http://127.0.0.1:4000 |
| Ollama | http://127.0.0.1:11434 |
| Qdrant REST API | http://127.0.0.1:6333 |
| Open WebUI | http://127.0.0.1:3000 |
| Prometheus | http://127.0.0.1:9090 |
| Grafana | http://127.0.0.1:3001 |

The API requires `Authorization: Bearer <API_AUTH_KEY>` for `/`, `/chat`, and
`/rag`. For interactive local curl requests, enter the key without echoing it
or adding it to shell history, then use it in the request header:

```bash
printf 'API_AUTH_KEY: '
read -rs API_AUTH_KEY
printf '\n'
curl --config - <<EOF
url = "http://127.0.0.1:8000/chat"
header = "Authorization: Bearer ${API_AUTH_KEY}"
header = "Content-Type: application/json"
data = "{\"prompt\":\"Say hello.\"}"
EOF

curl --config - <<EOF
url = "http://127.0.0.1:8000/rag"
header = "Authorization: Bearer ${API_AUTH_KEY}"
header = "Content-Type: application/json"
data = "{\"question\":\"What is Kubernetes?\"}"
EOF
unset API_AUTH_KEY
```

`/health`, `/ready`, and `/metrics` remain unauthenticated for health checks,
readiness checks, and Prometheus scraping. `/docs`, `/redoc`, and
`/openapi.json` are available for local development; protect them with network
controls or disable them when exposing the API in a production environment.

The API bounds AI workload admission for `/chat` and `/rag`. Configure
`MAX_CONCURRENT_INFERENCE_REQUESTS` (default `2`),
`MAX_WAITING_INFERENCE_REQUESTS` (default `4`), and
`INFERENCE_ADMISSION_TIMEOUT_SECONDS` (default `1.0`) in `.env`. Both routes
share the same limits within each API worker. Requests beyond the waiting queue
are rejected immediately; queued requests that do not acquire capacity before
the admission timeout are also rejected. Both cases return HTTP 503 with a
`Retry-After` header and a standardized error body. Authentication and request
validation failures do not acquire an inference permit.

The admission timeout only bounds waiting to start work. It is separate from
inference execution time; this change does not impose a total timeout on an
already admitted chat or RAG request. Limits are per worker process and are
not coordinated across replicas.

API error responses use a consistent `error` object and include a request ID
in both the response body and the `X-Request-ID` header. For example, an
unexpected server error returns:

```json
{
  "error": {
    "code": "internal_error",
    "message": "An unexpected error occurred.",
    "request_id": "<request-id>"
  }
}
```

Validation errors use code `validation_error` and report safe field locations
and error codes without echoing submitted values. Include the request ID when
reporting an API failure; do not include the Bearer key in reports.

If an unexpected failure occurs after a response stream has started, its
status and headers can no longer be replaced. The API logs the correlated
failure using safe metadata and terminates the incomplete stream; clients may
receive a partial response. The current API routes do not expose streaming
responses.

Qdrant gRPC is available to containers on the Compose network but is not
published to the host. Inside Compose, the API reaches LiteLLM and Qdrant by
service name; LiteLLM and Open WebUI reach Ollama, Prometheus scrapes the API,
and Grafana queries Prometheus over the same private network.

Grafana stores its user database in the persistent `grafana-data` volume.
Changing `GRAFANA_ADMIN_PASSWORD` may not reset an existing Grafana user's
password when that volume already exists. Follow Grafana's password recovery
process if necessary; do not delete or reset the volume to rotate credentials.

Stop and remove the Compose-managed containers and network with:

```bash
docker compose down
```

## AI Model Management

AI Platform Lab provides a thin wrapper around the Ollama CLI for common model management tasks.

### List installed models

```bash
make model-list
```

### Download a model

```bash
make model-pull MODEL=qwen3:8b
```

### Remove a model

```bash
make model-remove MODEL=qwen3:8b
```

The Makefile delegates model management to `scripts/model-manager.sh`, keeping the Makefile focused on orchestration while the script contains the implementation logic.

Named volumes are retained by default so local model, Web UI, and vector database data are not removed accidentally.

### Run lint checks

```bash
make lint
```

Lint runs ShellCheck against repository shell scripts.

### Install pre-commit

Install pre-commit in your preferred Python environment:

```bash
python3 -m pip install pre-commit
```

### Enable git hooks

After installing pre-commit, enable the repository hooks:

```bash
pre-commit install
```

Run all hooks manually with:

```bash
pre-commit run --all-files
```

The configured hooks check shell scripts, trailing whitespace, final newlines, YAML syntax, and merge conflict markers.

---

## Python Development

Create a virtual environment:

```bash
python3 -m venv .venv
```

Activate it:

macOS/Linux

```bash
source .venv/bin/activate
```

Install dependencies:

```bash
pip install -r requirements.txt
```

Run:

```bash
python -m src.main
```

## Document Indexing

Start the platform

```bash
docker compose up -d
```

Run the indexer

```bash
uv run python examples/index_documents.py
```
## Semantic Search

Index documents:

```bash
uv run python examples/index_documents.py
```

Search indexed documents:

```bash
uv run python examples/search.py
```

Example:

```
Search Query:
What is Kubernetes?
```

Example Output:

```
Top Matches

Score : 0.94
Source: documents/sample.md

Kubernetes is an open-source container orchestration platform...
```


## Documentation

Start with:

- [Documentation index](docs/README.md)
- [Architecture overview](docs/architecture.md)
- [Development workflow](docs/development.md)
- [Contributing guide](CONTRIBUTING.md)

---

## Roadmap

This repository serves as the foundation for upcoming projects including:

- AI Gateway
- AI Kubernetes Operations
- AI Terraform Engineer
- AI RAG Platform
- AIOps Platform
- AI Observability Platform

---

## Engineering Principles

- Architecture before implementation
- Documentation before optimization
- Automation over manual work
- Simplicity over unnecessary complexity
- Reproducibility by default
