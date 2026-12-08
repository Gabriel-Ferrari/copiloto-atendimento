# API do copiloto em contêiner: Python 3.12 com as dependências travadas no uv.lock, sem as de desenvolvimento.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.4 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_NO_DEV=1 PYTHONUNBUFFERED=1
WORKDIR /app

# dependências numa camada própria: mudar o código não reinstala tudo
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-install-project
COPY src ./src
RUN uv sync --frozen

RUN useradd --create-home --uid 10001 copiloto
USER copiloto
ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000
CMD ["uvicorn", "copiloto.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
