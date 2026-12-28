FROM python:3.12-slim

LABEL io.modelcontextprotocol.server.name="io.github.R7lab/quant-signal-mcp" \
      org.opencontainers.image.title="quant-signal-mcp" \
      org.opencontainers.image.description="Zero-API-key open-source Equities & Crypto Multi-Factor Quant Signal, Walk-Forward Backtest & Risk Sizing MCP server" \
      org.opencontainers.image.url="https://github.com/R7lab/quant-signal-mcp" \
      org.opencontainers.image.source="https://github.com/R7lab/quant-signal-mcp" \
      org.opencontainers.image.licenses="MIT"

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY LICENSE pyproject.toml README.md /app/
COPY quant_signal_mcp/ /app/quant_signal_mcp/

RUN useradd --system --no-create-home --uid 10001 appuser

USER 10001:10001

ENTRYPOINT ["python3", "-m", "quant_signal_mcp", "--stdio"]
CMD []
