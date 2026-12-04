# An agent's image, for any framework: its Python, its framework's requirements (adapters/<framework>/requirements.txt,
# which takes common/'s), then the server (common/), its framework's adapter and the agent's folder. Built from the
# repository's root by container/build.sh <agent>, which reads the agent's framework and Python from its agent.env.
#
#   base   the Python and the requirements: also the tests' image (agent-server/tests/run.sh), the folder mounted
#   agent  the base, the code copied in, run as a user of its own: `python -m main` on AGENTS__PORT
ARG PYTHON=python:3.11-slim-trixie@sha256:673719e071ecf27434fd2635bbd8d00f49f4fdd81f243143438a42ced8bedf60

FROM ${PYTHON} AS base
ARG FRAMEWORK
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore
COPY agent-server/common/requirements.txt /requirements/common/requirements.txt
COPY agent-server/adapters/${FRAMEWORK:?}/requirements.txt /requirements/adapters/${FRAMEWORK}/requirements.txt
RUN pip install -r /requirements/adapters/${FRAMEWORK}/requirements.txt

FROM base AS agent
ARG FRAMEWORK
ARG AGENT
COPY agent-server/common/ /app/common/
COPY agent-server/adapters/${FRAMEWORK}/ /app/adapter/
COPY agents/${AGENT:?}/ /app/agents/${AGENT}/
# The agent's user: a home of its own, where a framework keeps its files (OpenHands, ~/.openhands); /app, its code,
# read-only to it.
RUN useradd --system --uid 10001 --create-home --home-dir /home/agent agent
USER agent
WORKDIR /app
ENV PYTHONPATH=/app/common:/app/adapter:/app/agents/${AGENT} AGENT__FOLDER=/app/agents/${AGENT}
CMD ["sh", "-c", "exec python -m main --host 0.0.0.0 --port \"${AGENTS__PORT:?the platform's AGENTS__PORT}\""]
