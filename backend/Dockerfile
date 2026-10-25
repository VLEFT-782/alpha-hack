FROM python:3.12.12-slim-bookworm AS build
WORKDIR /app
RUN pip install --no-cache-dir uv==0.13.4
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

FROM python:3.12.12-slim-bookworm
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=build /app/.venv /app/.venv
COPY src ./src
USER 10001:10001
EXPOSE 8000
CMD ["sh", "-c", "python -m app.storage.migrate && exec uvicorn app.api.application:build_app --factory --host 0.0.0.0 --port 8000 --no-server-header --limit-concurrency 400 --timeout-keep-alive 10 --backlog 2048"]
