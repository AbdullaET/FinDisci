#!/bin/bash
# Start FinDisci locally on http://127.0.0.1:5001
set -e
cd "$(dirname "$0")"

if [ -d "venv" ]; then
    source venv/bin/activate
fi

export FLASK_APP=findisci
export FLASK_DEBUG=1

flask setup   # creates or upgrades the database; safe to run every time
flask run --host=127.0.0.1 --port=5001
