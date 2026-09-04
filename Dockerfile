FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml requirements.lock README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . -c requirements.lock \
    && useradd --create-home --uid 10001 app \
    && mkdir -p /app/var \
    && chown app:app /app/var
COPY data ./data
COPY evals ./evals
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"
CMD ["uvicorn", "evidence_first.api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
