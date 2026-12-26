#!/usr/bin/env bash
# Rebuild the image and (re)launch the container if anything changed.
# Used by the Claude Code Stop hook; safe to run by hand too.
set -u
cd "$(dirname "$0")/.."

NAME=memberdashboard
PORT=${PORT:-8000}

# Local settings (SECRET_KEY, SMTP_*). If the key is missing or blank, a random one is saved here once and then kept,
# because a new key signs everyone out.
if ! grep -qE '^SECRET_KEY=.*[^[:space:]]' .env 2>/dev/null; then
  touch .env
  key=$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')
  settings=$(awk -v line="SECRET_KEY=$key" '/^SECRET_KEY=/ { if (!done) print line; done = 1; next } { print }
                                            END { if (!done) print line }' .env) && printf '%s\n' "$settings" > .env
fi

msg() { printf '{"systemMessage": "%s"}\n' "$1"; }

# roster.csv is mounted from here, not built into the image. It's read when the app starts, so a change to it restarts too.
mkdir -p data
folder=$(pwd -W 2>/dev/null || pwd)  # Git Bash: a Windows path, for Docker

envhash=$(cat .env data/roster.csv 2>/dev/null | sha256sum | cut -c1-16)
before=$(docker image inspect -f '{{.Id}}' "$NAME" 2>/dev/null || true)
if ! out=$(docker build -q -t "$NAME" . 2>&1); then
  msg "MemberDashboard: docker build FAILED - run scripts/redeploy.sh to see why"
  exit 0
fi
after=$(docker image inspect -f '{{.Id}}' "$NAME")
running=$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null || echo false)
runhash=$(docker inspect -f '{{index .Config.Labels "envhash"}}' "$NAME" 2>/dev/null || true)

if [ "$before" = "$after" ] && [ "$running" = "true" ] && [ "$envhash" = "$runhash" ]; then
  exit 0   # nothing changed (code, .env or roster.csv), leave it alone
fi

docker rm -f "$NAME" >/dev/null 2>&1
# MSYS_NO_PATHCONV stops Git Bash rewriting the paths inside the container.
if MSYS_NO_PATHCONV=1 docker run -d --name "$NAME" -p "$PORT:8000" -v memberdashboard-data:/data \
     -v "$folder/data:/app/data:ro" \
     --env-file .env --label envhash="$envhash" --restart unless-stopped "$NAME" >/dev/null 2>&1; then
  msg "MemberDashboard rebuilt and running at http://localhost:$PORT"
else
  msg "MemberDashboard: container failed to start - check docker logs $NAME"
fi
