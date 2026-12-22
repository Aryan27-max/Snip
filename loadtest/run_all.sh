#!/bin/sh
# The scaling lab's runs (PRD v1.1 section 12), one after another, against the throwaway setup.
#   sh loadtest/run_all.sh postgres     Module 2: Postgres only
#   sh loadtest/run_all.sh redis        Modules 3–4: Redis limiter + link cache, clicks through Kafka (start the worker)
# Start the API first, on the throwaway setup (4 processes × 5 connections = 20, the PRD's pool), keeping its log:
#   .venv/bin/python loadtest/env.py MODE=postgres DB_POOL_SIZE=5 .venv/bin/uvicorn main:app --host 127.0.0.1 \
#       --port 8001 --workers 4 --no-proxy-headers --no-access-log --log-level warning 2> api.log
# For redis mode use MODE=redis and also start the worker:  .venv/bin/python loadtest/env.py MODE=redis .venv/bin/python -m worker
# Takes about 11 minutes. Then:  .venv/bin/python loadtest/limiter_log.py <mode> api.log
# Results: loadtest/results/<mode>/*.json

set -e
MODE=${1:-postgres}
cd "$(dirname "$0")/.."
load() { .venv/bin/python loadtest/env.py MODE="$MODE" .venv/bin/python loadtest/load.py "$@"; }

load --label run1-10-users       --users 10   --seconds 60  --links many --ips many
load --label run2-hot-row        --users 100  --seconds 60  --links one  --ips one
load --label level-100-users     --users 100  --seconds 60  --links many --ips many
load --label run3-500-users      --users 500  --seconds 60  --links many --ips many --processes 6
load --label run4-1000-users     --users 1000 --seconds 300 --links many --ips many --processes 6
load --label run5-burst          --burst
