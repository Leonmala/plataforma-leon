# Broker da plataforma-leon (MCP na 8700 + ingest na 8701). Spec: fase-2-3-mvp-wa.md, seções 3, 4 e 6.
# Build no host (`docker compose build broker`, com internet para o PyPI); o container roda sem internet direta.
# Imagem base e uv fixados por tag + digest (mesma versão do uv do CI). Contexto de build: esta pasta.
ARG PYTHON_IMAGE=python:3.12.16-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

FROM ${PYTHON_IMAGE} AS build
COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON_PREFERENCE=only-system \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
# 1ª camada: só as dependências (cache); 2ª: o código. --locked = falha se uv.lock não bate com o pyproject.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev \
    && python -m compileall -q src

FROM ${PYTHON_IMAGE}
# UID 10001 = o `user:` do compose. O /dados nasce com esse dono (volumes novos herdam; os antigos o deploy corrige).
RUN groupadd --gid 10001 broker \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin broker \
    && mkdir /dados \
    && chown 10001:10001 /dados
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONPATH=/app/src \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DADOS_DIR=/dados \
    MCP_PORT=8700 \
    INGEST_PORT=8701
WORKDIR /app
# código e venv ficam de root, somente leitura para o 10001 (e a raiz do container é read_only no compose)
COPY --from=build /app /app
# o COPY herda o modo dos arquivos do clone do host (umask 077 -> 0600, ilegível pelo 10001): normaliza aqui
RUN chmod -R a+rX,go-w /app
USER 10001:10001
CMD ["python", "-m", "plataforma_broker", "serve"]
