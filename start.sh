#!/bin/sh
# Starts the bot's game client.
exec "$(dirname "$0")/run.sh" service.py start "$@"
