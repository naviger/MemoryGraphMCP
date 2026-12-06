FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

RUN python -m pip install --no-cache-dir uv==0.11.19

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --group build --no-install-project --no-cache

COPY app ./app
COPY tests ./tests
COPY docs/pilot/benchmark.json ./docs/pilot/benchmark.json

RUN uv sync --locked --no-dev --group build --no-editable --no-build-isolation-package memorygraphmcp --no-cache

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
