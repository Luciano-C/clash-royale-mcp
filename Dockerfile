FROM ghcr.io/astral-sh/uv:python3.11-bookworm-slim

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

# Dependencies first so they're cached across code changes.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev

# Configure via env (see README): CLASHROYALE_API_KEY, CLASHROYALE_PLAYER_TAG, the OAuth
# variables (GITHUB_CLIENT_ID, ...) or MCP_PATH_SECRET, MCP_ALLOWED_HOSTS, and PORT.
ENV HOST=0.0.0.0 PORT=8000
EXPOSE 8000
CMD ["/app/.venv/bin/clash-royale-mcp", "--http"]
