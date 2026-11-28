# Repository Instructions for AI Coding Agents

## Project Overview

AI-Platform-Lab is a local AI platform engineering project for building and operating AI services with repeatable development and deployment practices. Its current application stack uses Python 3.11+, FastAPI, LiteLLM, Ollama, Qdrant, Prometheus, and Grafana, with Open WebUI as a browser interface for local models. Docker Compose runs the application and supporting services together.

Application code lives in `src/ai_platform/`; tests are under `tests/`; Compose, service configuration, dashboards, scripts, and project documentation are maintained in their existing directories. Consult the current implementation and documentation before relying on any architectural description.

## Architecture

- **FastAPI application:** `src/main.py` constructs the API app, registers the routes and observability middleware, and exposes `/metrics`.
- **API and dependency injection:** `src/ai_platform/api/routes.py` implements `/`, `/health`, `/ready`, `/chat`, and `/rag`. Pydantic request and response models are under `src/ai_platform/api/models/`. `api/dependencies.py` provides cached service dependencies to the routes.
- **LLM abstraction:** Application code calls `LLMService` in `src/ai_platform/llm.py`. It uses the OpenAI-compatible API exposed by LiteLLM for chat completions.
- **Ollama local inference:** LiteLLM is configured in `config/litellm.yaml` to route the `chat` and `embedding` model aliases to Ollama models. Ollama runs as a local inference service in Compose.
- **Embedding service:** `EmbeddingClient` in `src/ai_platform/embeddings/` calls the LiteLLM embedding endpoint and returns embedding vectors.
- **Qdrant vector store:** `VectorStore` in `src/ai_platform/vector_store.py` wraps Qdrant collection and point operations, including upsert and similarity search.
- **Document ingestion and indexing:** `loader.py` loads supported Markdown and text files; `chunking.py` splits text into overlapping chunks; `indexing/service.py` embeds chunks and writes them to Qdrant. `indexer.py` and the examples provide indexing entry points.
- **Retrieval:** `retrieval/service.py` embeds a query and asks the vector store for its most relevant chunks.
- **RAG pipeline:** `rag/service.py` coordinates retrieval, prompt construction through `rag/context.py`, and generation through `LLMService`.
- **Observability:** `observability/` contains HTTP middleware, structured logging, and Prometheus response support. `src/ai_platform/metrics.py` defines LLM, embedding, and retrieval metrics; HTTP request metrics are defined in `observability/metrics.py`. Prometheus scrapes the API `/metrics` endpoint using `docker/prometheus/prometheus.yml`.
- **Grafana:** Grafana runs through Docker Compose. Prometheus datasource provisioning and dashboard provisioning configuration are under `docker/grafana/provisioning/`. The existing dashboard JSON is at the repository root in `dashboards/ai-platform.json`; Docker Compose does not currently mount the root `dashboards/` directory into the Grafana container, so this JSON is not automatically provisioned.
- **Docker Compose services:** `docker-compose.yml` defines the FastAPI API, LiteLLM, Ollama, Qdrant, Open WebUI, Prometheus, and Grafana, along with their network and persistent volumes.

## Engineering Principles

- Follow the existing project architecture and conventions.
- Avoid unnecessary abstraction and dependencies.
- Prefer small, focused changes.
- Avoid unrelated refactoring.
- Do not duplicate existing functionality.
- Do not introduce secrets into source control.

## Git Workflow

- Every task must have a GitHub issue before implementation.
- Each issue must have its own dedicated branch.
- Never work directly on `main`.
- Never switch branches without explicit authorization.
- Never discard, overwrite, reset, stash, or clean existing work without explicit authorization.
- Use meaningful conventional commit messages.
- Submit changes through a pull request.
- The repository owner merges pull requests and closes issues.

## Implementation Workflow

- Inspect the current implementation before editing.
- Understand existing callers and dependencies.
- Identify the files that need changes before implementation.
- Implement only the requested scope.
- Do not invent missing architecture; follow what the repository establishes and ask when it is unclear.
- Ask for clarification if requirements are ambiguous or potentially destructive.
- Do not make additional improvements outside the issue scope.

## Python Standards

- Follow existing project Python conventions.
- Use type hints where consistent with the project.
- Keep functions focused and readable.
- Handle errors appropriately and consistently with nearby code.
- Use the existing configuration mechanisms in `src/ai_platform/config/` and the repository's environment configuration.
- Avoid adding hardcoded secrets, credentials, service URLs, or environment-specific configuration; use configuration mechanisms instead.

## Testing and Validation

- Identify appropriate tests before modifying code.
- Run relevant tests and validation commands for the change.
- Do not claim tests passed if they were not run; report validation results honestly.
- Identify tests that require external services. In particular, successful chat and RAG API tests call configured model and vector services; health endpoint tests do not require those service calls.
- Do not start, stop, recreate, or modify Docker services unless explicitly required and authorized.

## Documentation

- Update documentation when functionality or architecture changes require it.
- Avoid unrelated documentation rewrites.

## Completion Report

At the end of every task, report:

- Summary of implementation.
- Files created or modified.
- Tests and validation executed.
- Results.
- Limitations or outstanding concerns.
- Suggested commit message.
