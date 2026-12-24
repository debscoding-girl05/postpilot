#!/usr/bin/env bash
# Starts PostPilot in a Codespace (or any dev container) on port 8000.
# Runs in the foreground of the "postAttachCommand" terminal, so it keeps running.
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$PATH"
command -v uv >/dev/null || pip install --user -q uv
command -v ffmpeg >/dev/null || (sudo apt-get update -q && sudo apt-get install -y -q ffmpeg)
mkdir -p data/sessions data/media
[ -f data/.secret ] || python3 -c "import secrets; print(secrets.token_urlsafe(32))" > data/.secret
export APP_SECRET="$(cat data/.secret)" DATA_DIR=./data
uv sync -q
echo "PostPilot is starting on port 8000 — open the Ports tab and tap the globe."
exec uv run uvicorn main:app --host 0.0.0.0 --port 8000
