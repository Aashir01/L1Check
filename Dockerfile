FROM python:3.13-slim AS build
RUN pip install --no-cache-dir uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra postgres --extra s3 --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --extra postgres --extra s3 --no-editable

FROM python:3.13-slim
RUN useradd --system --uid 10001 --home-dir /data --create-home l1check
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 L1CHECK_DATA_DIR=/data
USER l1check
WORKDIR /data
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
CMD ["l1check", "serve", "--host", "0.0.0.0", "--port", "8000"]
