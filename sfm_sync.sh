#!/bin/bash
# Sync SFM's "nodebuf" subscription URL with the newest sing-box link in 长风分享频道.
# Usage: ./sfm_sync.sh
set -euo pipefail

cd "$(dirname "$0")"
exec ./.venv/bin/python ./sfm_sync.py "$@"