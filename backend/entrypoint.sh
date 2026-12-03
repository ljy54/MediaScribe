#!/bin/sh
set -e

if [ "$1" = "worker" ]; then
    exec python -m app.workers.main
fi

python -m app.db.migrations
python /app/utils/fetch_diarization_models.py
exec "$@"
