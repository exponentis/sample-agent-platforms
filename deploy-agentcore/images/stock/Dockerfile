# The stock MCP server on AgentCore Runtime: its MCP contract, Streamable HTTP, stateless, on :8000 at /mcp
# (stock_agentcore.py). AgentCore checks each call's token first; the server checks it again where it's given an
# issuer (STOCK_ISSUER, STOCK_JWKS, STOCK_AUDIENCE). Its dependencies locked and hashed (requirements.txt, by
# lock.sh). tini is its init, the server its child. AgentCore runs arm64: built for it by bin/up.sh.
FROM python:3.11-slim-trixie@sha256:673719e071ecf27434fd2635bbd8d00f49f4fdd81f243143438a42ced8bedf60
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore
RUN apt-get update && apt-get install -y --no-install-recommends tini && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --require-hashes --no-deps -r requirements.txt
COPY stock.py stock_agentcore.py ./
COPY agent_platform agent_platform
EXPOSE 8000
ENTRYPOINT ["tini", "--"]
CMD ["python", "-m", "stock_agentcore"]
