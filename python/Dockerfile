# 款款欸展示版：Python（FastAPI）版 API
# 建置：docker build -t kuankuaneh-python .
# 啟動：docker run --rm -p 127.0.0.1:8000:8000 -e DEV_LOGIN=1 kuankuaneh-python

FROM ghcr.io/astral-sh/uv:0.9-python3.14-bookworm-slim AS build
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev
COPY app ./app

FROM python:3.14-slim-bookworm
RUN useradd --create-home --uid 10001 app && mkdir /data && chown app /data
WORKDIR /app
COPY --from=build /app /app
USER app
ENV PATH=/app/.venv/bin:$PATH ADDR=:8000 DB_PATH=/data/showcase.db PYTHONUNBUFFERED=1
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
ENTRYPOINT ["python", "-m", "app.main"]
