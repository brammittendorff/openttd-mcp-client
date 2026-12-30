#!/bin/sh
# Stops the bot's game client, and the keeper (bot.sh watch).
exec "$(dirname "$0")/run.sh" service.py stop "$@"
