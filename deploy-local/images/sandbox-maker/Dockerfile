# The sandbox maker: the one service holding the Docker daemon's socket. For a session's name it makes (or starts
# again) a container of the one sandbox image it's given, with a volume of its own, on the sandboxes' network; only
# callers with its key are answered, and only containers and volumes labelled its own are touched (sandbox_maker.py).
# Python's standard library alone.
FROM python:3.11-slim-trixie@sha256:673719e071ecf27434fd2635bbd8d00f49f4fdd81f243143438a42ced8bedf60
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends tini && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY sandbox_maker.py .
EXPOSE 8080
ENTRYPOINT ["tini", "--"]
CMD ["python", "-m", "sandbox_maker"]
