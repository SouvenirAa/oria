FROM python:3.13.9-slim-bookworm@sha256:b685a4fa58bb19d1814d78a1ec0f0208f351452724f78b20212c984d6e124a34 AS runtime
WORKDIR /srv/oria
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PROJECT_ENVIRONMENT=/opt/venv PATH=/opt/venv/bin:$PATH ORIA_LOAD_DOTENV=0
RUN pip install --no-cache-dir uv==0.12.5
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra agent --no-install-project
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./
COPY policies ./policies
COPY data/manifests/optimizer-policy-m5-v5.json ./policies/optimizer-policy-m5-v5.json
COPY scripts/m7 ./scripts/m7
COPY scripts/m8 ./scripts/m8
COPY scripts/demo ./scripts/demo
COPY scripts/dataset ./scripts/dataset
RUN useradd --uid 10001 --create-home oria && mkdir -p data/cache data/artifacts && chown -R oria:oria /srv/oria
USER oria
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
