#!/bin/sh
# Only reads the dedicated credentials file. No Docker socket or host paths.
set -eu
cfg=/config/credentials
pid=''
last=''
stop() {
  if [ -n "$pid" ]; then
    kill -TERM "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
    pid=''
  fi
}
trap 'stop; exit 0' TERM INT
mkdir -p /var/lib/telegram-bot-api /tmp/remi-telegram-bot-api
for dir in /var/lib/telegram-bot-api /tmp/remi-telegram-bot-api; do
  if ! probe=$(mktemp "$dir/.write-test.XXXXXX"); then
    echo "Local Bot API: directory not writable: $dir. Run the updated installer." >&2
    exit 1
  fi
  rm -f "$probe"
done
while :; do
  digest=''
  if [ -s "$cfg" ]; then digest=$(sha256sum "$cfg" | cut -d ' ' -f 1); fi
  if [ "$digest" != "$last" ]; then
    stop
    last="$digest"
  fi
  if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then wait "$pid" 2>/dev/null || true; pid=''; fi
  if [ -n "$digest" ] && [ -z "$pid" ]; then
    # Read data only, never source or evaluate the credentials file.
    { IFS= read -r TELEGRAM_API_ID; IFS= read -r TELEGRAM_API_HASH; } < "$cfg"
    export TELEGRAM_API_ID TELEGRAM_API_HASH
    /usr/local/bin/telegram-bot-api --local --http-port=8081 --http-ip-address=0.0.0.0 --dir=/var/lib/telegram-bot-api --temp-dir=/tmp/remi-telegram-bot-api --verbosity=0 &
    pid=$!
    unset TELEGRAM_API_ID TELEGRAM_API_HASH
  fi
  sleep 3 & wait $! || true
done
