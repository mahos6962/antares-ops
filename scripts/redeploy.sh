#!/usr/bin/env bash
# Rebuild the image and (re)launch the container if anything changed.
# Used by the Claude Code Stop hook; safe to run by hand too.
set -u
cd "$(dirname "$0")/.."

NAME=memberdashboard
PORT=${PORT:-8000}

# Local settings (SECRET_KEY, SMTP_*). Created with a random key on first run.
if [ ! -f .env ]; then
  echo "SECRET_KEY=$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')" > .env
fi

msg() { printf '{"systemMessage": "%s"}\n' "$1"; }

envhash=$(sha256sum .env | cut -c1-16)
before=$(docker image inspect -f '{{.Id}}' "$NAME" 2>/dev/null || true)
if ! out=$(docker build -q -t "$NAME" . 2>&1); then
  msg "MemberDashboard: docker build FAILED - run scripts/redeploy.sh to see why"
  exit 0
fi
after=$(docker image inspect -f '{{.Id}}' "$NAME")
running=$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null || echo false)
runhash=$(docker inspect -f '{{index .Config.Labels "envhash"}}' "$NAME" 2>/dev/null || true)

if [ "$before" = "$after" ] && [ "$running" = "true" ] && [ "$envhash" = "$runhash" ]; then
  exit 0   # nothing changed (code or .env), leave it alone
fi

docker rm -f "$NAME" >/dev/null 2>&1
if docker run -d --name "$NAME" -p "$PORT:8000" -v memberdashboard-data:/data \
     --env-file .env --label envhash="$envhash" --restart unless-stopped "$NAME" >/dev/null 2>&1; then
  msg "MemberDashboard rebuilt and running at http://localhost:$PORT"
else
  msg "MemberDashboard: container failed to start - check docker logs $NAME"
fi
