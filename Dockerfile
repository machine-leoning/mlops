# One image for the agent app, the domain service and the test runner.
FROM python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3

COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    HF_HOME=/opt/hf \
    TOKENIZERS_PARALLELISM=false \
    PATH=/app/.venv/bin:$PATH

WORKDIR /app

# Dependencies first (cached layer); versions are fixed by uv.lock.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --group dev

# Embedding model baked into the image at a fixed revision -> no network at runtime.
ARG EMBEDDING_MODEL=intfloat/multilingual-e5-small
ARG EMBEDDING_REVISION=614241f622f53c4eeff9890bdc4f31cfecc418b3
ENV EMBEDDING_REVISION=${EMBEDDING_REVISION}
RUN python -c "from sentence_transformers import SentenceTransformer as S; S('${EMBEDDING_MODEL}', revision='${EMBEDDING_REVISION}', device='cpu')"
ENV HF_HUB_OFFLINE=1

COPY . .
ARG GIT_COMMIT=unknown
ENV GIT_COMMIT=${GIT_COMMIT}

EXPOSE 8000 8001
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
