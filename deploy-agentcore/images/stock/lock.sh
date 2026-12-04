#!/bin/sh
# Locks requirements.in into requirements.txt (hashed, universal: Linux on amd64 and arm64, Python 3.11), by uv in a
# container: nothing is installed here. Run it after changing a pin, then build a new tag (STOCK_TAG).
set -eu
cd "$(dirname "$0")"
docker run --rm -v "$PWD:/work" -w /work \
  python:3.11-slim-trixie@sha256:673719e071ecf27434fd2635bbd8d00f49f4fdd81f243143438a42ced8bedf60 sh -eu -c '
pip install --quiet --root-user-action=ignore --disable-pip-version-check uv==0.13.6
uv pip compile --quiet --universal --python-version 3.11 --generate-hashes \
  --output-file requirements.txt requirements.in'
