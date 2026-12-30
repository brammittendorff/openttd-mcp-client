#!/bin/sh
# Runs one of the programs in trainbot/ with the bundled Python when there is one. The other .sh files use it.
# usage: ./run.sh bot.py status
here=$(cd "$(dirname "$0")" && pwd) || exit 1
for py in "$here/python/bin/python3" "$here/.venv/bin/python" python3; do
    [ -x "$py" ] && break
done
unset PYTHONHOME PYTHONPATH
export PYTHONNOUSERSITE=1    # no libraries of another Python on this computer
program=$1; shift
exec "$py" "$here/trainbot/$program" "$@"
