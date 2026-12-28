#!/usr/bin/env bash
# Start the web app on Mac or Linux: finds Python, then run.py does the rest.

cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1

for python in python3 python \
    python3.14 python3.13 python3.12 python3.11 python3.10 python3.9 \
    /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    if "$python" -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
        exec "$python" run.py
    fi
done

echo "ERROR: Python 3.9 or newer was not found." >&2
echo "Install it from https://www.python.org/downloads/ and run this again." >&2
exit 1
