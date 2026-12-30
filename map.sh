#!/bin/sh
# The live map, on http://127.0.0.1:8765 unless .env says otherwise. Ctrl+C stops it.
exec "$(dirname "$0")/run.sh" live_view.py "$@"
