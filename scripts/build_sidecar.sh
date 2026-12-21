#!/usr/bin/env bash
# Optional PyInstaller --onedir packaging script for the Python 3.12 sidecar.
# Development workflow remains uv-managed (`uv run --project sidecar --python 3.12 python -m sidecar.main`).
#
# Target defaults to macOS Apple Silicon (aarch64-apple-darwin).
# For Intel macOS (x86_64-apple-darwin), run on an x86_64 host/runner or under Rosetta 2:
#   arch -x86_64 ./scripts/build_sidecar.sh x86_64-apple-darwin
# PyInstaller does not support true cross-compilation between macOS CPU architectures.
#
# Optional Tauri bundle hook (add under `bundle` in src-tauri/tauri.conf.json only when shipping standalone):
#   "resources": {
#     "../dist/sidecar/aarch64-apple-darwin/insta-agent-sidecar": "sidecar"
#   }
# At runtime, src-tauri/src/sidecar.rs checks `<resource_dir>/sidecar/insta-agent-sidecar` automatically.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET_TRIPLE="${1:-aarch64-apple-darwin}"

case "${TARGET_TRIPLE}" in
  aarch64-apple-darwin)
    EXPECTED_ARCH="arm64"
    ;;
  x86_64-apple-darwin)
    EXPECTED_ARCH="x86_64"
    ;;
  *)
    echo "Unsupported target triple: ${TARGET_TRIPLE} (expected aarch64-apple-darwin or x86_64-apple-darwin)" >&2
    exit 1
    ;;
esac

HOST_ARCH="$(uname -m)"
if [[ "${HOST_ARCH}" != "${EXPECTED_ARCH}" ]]; then
  echo "Warning: host arch is '${HOST_ARCH}' but target triple expects '${EXPECTED_ARCH}'." >&2
  echo "PyInstaller bundles native wheels for the active Python interpreter arch; run under Rosetta 2 or a matching runner for ${TARGET_TRIPLE}." >&2
fi

DIST_DIR="${REPO_ROOT}/dist/sidecar/${TARGET_TRIPLE}"
WORK_DIR="${REPO_ROOT}/build/pyinstaller/${TARGET_TRIPLE}"
SPEC_DIR="${WORK_DIR}/spec"

rm -rf "${DIST_DIR}" "${WORK_DIR}"
mkdir -p "${DIST_DIR}" "${SPEC_DIR}"

echo "Building optional sidecar bundle for ${TARGET_TRIPLE}..."
uv run --project "${REPO_ROOT}/sidecar" --group build --python 3.12 \
  pyinstaller \
  --noconfirm \
  --clean \
  --onedir \
  --name insta-agent-sidecar \
  --distpath "${DIST_DIR}" \
  --workpath "${WORK_DIR}" \
  --specpath "${SPEC_DIR}" \
  --paths "${REPO_ROOT}" \
  --add-data "${REPO_ROOT}/sidecar/db/schema.sql:sidecar/db" \
  --hidden-import instagrapi \
  --hidden-import mcp \
  --hidden-import mcp.server.lowlevel \
  --hidden-import mcp.server.streamable_http_manager \
  --hidden-import uvicorn \
  --hidden-import uvicorn.logging \
  --hidden-import uvicorn.loops \
  --hidden-import uvicorn.loops.auto \
  --hidden-import uvicorn.protocols \
  --hidden-import uvicorn.protocols.http \
  --hidden-import uvicorn.protocols.http.auto \
  --hidden-import uvicorn.protocols.websockets \
  --hidden-import uvicorn.protocols.websockets.auto \
  --hidden-import uvicorn.lifespan \
  --hidden-import uvicorn.lifespan.on \
  --hidden-import starlette \
  --hidden-import starlette.routing \
  --hidden-import starlette.responses \
  --hidden-import pydantic \
  --hidden-import pyotp \
  --hidden-import PIL \
  --hidden-import PIL.Image \
  --collect-submodules mcp \
  --collect-submodules instagrapi \
  "${REPO_ROOT}/sidecar/main.py"

echo "Built: ${DIST_DIR}/insta-agent-sidecar/insta-agent-sidecar"
