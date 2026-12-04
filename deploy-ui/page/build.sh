#!/bin/sh
# deploy-ui's page built into dist/, in a container (node:22-alpine): its packages as package-lock.json pins them
# (installed there, Linux's), then Vite's build. Run again after a change; the server serves dist/ as it is.
set -e
here=$(cd "$(dirname "$0")" && pwd)
exec docker run --rm -v "$here":/page -w /page node:22-alpine \
  sh -c "npm ci --no-audit --no-fund && npm run build"
