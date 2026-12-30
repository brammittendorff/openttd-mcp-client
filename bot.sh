#!/bin/sh
# ./bot.sh status / towns / add / run / play / watch
exec "$(dirname "$0")/run.sh" bot.py "$@"
