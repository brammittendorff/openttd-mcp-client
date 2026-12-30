#!/bin/sh
# Starts the bot at every sign-in. Undo: ./autostart.sh --remove
exec "$(dirname "$0")/run.sh" autostart.py "$@"
