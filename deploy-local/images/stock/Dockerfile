# The stock MCP server: Streamable HTTP on :8001/mcp, checking each call's token where it's given an issuer
# (STOCK_ISSUER, STOCK_JWKS, STOCK_AUDIENCE). Its dependencies locked and hashed (requirements.txt, by lock.sh).
# tini is its init, the server its child, so a SIGTERM reaches the server. Built and pushed by bin/up.sh.
FROM python:3.11-slim-trixie@sha256:673719e071ecf27434fd2635bbd8d00f49f4fdd81f243143438a42ced8bedf60
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore
RUN apt-get update && apt-get install -y --no-install-recommends tini && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --require-hashes --no-deps -r requirements.txt
COPY stock.py .
COPY agent_platform agent_platform
EXPOSE 8001
ENTRYPOINT ["tini", "--"]
CMD ["python", "-m", "stock"]
