#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
command -v docker >/dev/null && docker compose version >/dev/null || { echo 'Install Docker Engine and Docker Compose v2 first.'; exit 1; }
command -v openssl >/dev/null || { echo 'Install openssl first.'; exit 1; }
mode=${REMI_ACCESS_MODE:-}
case "$mode" in ''|public|local|proxy) ;; *) echo 'REMI_ACCESS_MODE must be public, local or proxy'; exit 1;; esac
if [ ! -f .env ]; then
  mode=${mode:-public}
  media_root=${REMI_MEDIA_ROOT:-"$PWD/media"}
  case "$media_root" in /*) ;; *) echo 'REMI_MEDIA_ROOT must be an absolute path'; exit 1;; esac
  if [[ "$media_root" =~ [[:space:]$] ]] || [[ "$media_root" == *'#'* ]] || [[ "$media_root" == *':'* ]]; then echo 'Use a media root without spaces, $, # or colon'; exit 1; fi
  media_root=$(realpath -m -- "$media_root")
  case "$media_root" in /|/etc|/etc/*|/proc|/proc/*|/sys|/sys/*|/dev|/dev/*|/run|/run/*|/usr|/usr/*|/bin|/sbin) echo 'Choose a dedicated media directory, not a system directory'; exit 1;; esac
  if [[ "$PWD" == "$media_root" || "$PWD" == "$media_root/"* || "$media_root" == "$PWD/data" || "$media_root" == "$PWD/data/"* ]]; then echo 'Media root must not expose project or database files'; exit 1; fi
  mkdir -p -- "$media_root"
  umask 077
  cat > .env <<ENV
SESSION_SECRET=$(openssl rand -hex 32)
ADMIN_PASSWORD=$(openssl rand -hex 12)
VIEWER_PASSWORD=$(openssl rand -hex 12)
BIND_IP=0.0.0.0
WEB_PORT=8091
MEDIA_DIR=$media_root
COOKIE_SECURE=0
ENV
fi
# Existing deployments retain their settings unless a mode is explicitly selected.
case "$mode" in
  public) bind=0.0.0.0; secure=0;;
  local) bind=127.0.0.1; secure=0;;
  proxy) bind=127.0.0.1; secure=1;;
esac
if [[ -n "$mode" ]]; then
  for key in BIND_IP COOKIE_SECURE; do
    if [[ "$key" == BIND_IP ]]; then value=$bind; else value=$secure; fi
    if grep -q "^$key=" .env; then
      sed -i "s/^$key=.*/$key=$value/" .env
    else
      printf '%s=%s\n' "$key" "$value" >> .env
    fi
  done
fi
mkdir -p data local-bot-config
chmod 700 data .env local-bot-config
# Automatic pre-upgrade backup: preserve .env, SQLite database, and media records.
if [ -f data/media.sqlite3 ]; then
  docker compose stop remi-media 2>/dev/null || true
  backup_dir="data/backups/pre-upgrade-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$backup_dir"
  chmod 700 data/backups "$backup_dir"
  cp -a .env "$backup_dir/.env"
  cp -a data/media.sqlite3 "$backup_dir/media.sqlite3"
  [ -f data/media.sqlite3-wal ] && cp -a data/media.sqlite3-wal "$backup_dir/media.sqlite3-wal"
  [ -f data/media.sqlite3-shm ] && cp -a data/media.sqlite3-shm "$backup_dir/media.sqlite3-shm"
  ls -1dt data/backups/pre-upgrade-* 2>/dev/null | tail -n +6 | xargs -r rm -rf --
  echo "Pre-upgrade backup saved to: $backup_dir (existing settings, DB, Telegram sessions & media preserved)"
fi
media_root=$(sed -n 's/^MEDIA_DIR=//p' .env | head -n1)
media_root=${media_root:-./media}
mkdir -p -- "$media_root"
printf 'VPS media root: %s\n' "$(realpath -- "$media_root")"
command -v python3 >/dev/null && command -v findmnt >/dev/null || { echo "Install python3 and util-linux first."; exit 1; }
python3 storage-setup.py
# Prepare only the API data volume, before starting the restricted service.
# Existing bot credentials and database are left unchanged.
docker compose stop telegram-bot-api
docker compose create --no-build telegram-bot-api
cid=$(docker compose ps -aq telegram-bot-api)
[[ -n "$cid" ]] || { echo 'Cannot find Local Bot API container'; exit 1; }
vol=$(docker inspect -f '{{range .Mounts}}{{if and (eq .Destination "/var/lib/telegram-bot-api") (eq .Type "volume")}}{{.Name}}{{end}}{{end}}' "$cid")
image=$(docker inspect -f '{{.Image}}' "$cid")
[[ -n "$vol" && -n "$image" ]] || { echo 'Cannot find Local Bot API data volume or image'; exit 1; }
docker run --rm --network none --user 0:0 \
  --mount "type=volume,src=$vol,dst=/work,volume-nocopy" \
  --entrypoint /bin/sh "$image" \
  -c 'chown -R 0:0 /work && chmod 700 /work && touch /work/.remi-initialized'
docker compose up -d --build
# Validate writes with the actual restricted runtime, not the helper container.
docker compose exec -T telegram-bot-api sh -c 'f=$(mktemp /var/lib/telegram-bot-api/.write-test.XXXXXX) && rm -f "$f"'
echo 'Local Bot API data directory: writable'
port=$(sed -n 's/^WEB_PORT=//p' .env | head -n1)
port=${port:-8091}
bind=$(sed -n 's/^BIND_IP=//p' .env | head -n1)
secure=$(sed -n 's/^COOKIE_SECURE=//p' .env | head -n1)
printf '\nLocal service: http://127.0.0.1:%s\n' "$port"
if [[ "$bind" == 0.0.0.0 ]]; then
  printf 'Remote HTTP: http://YOUR_VPS_PUBLIC_IP:%s\n' "$port"
  echo 'WARNING: HTTP is unencrypted; restrict access and configure HTTPS before signing in over the Internet.'
  echo 'A domain enforcing HTTPS or using an unsupported CDN port may not work with this HTTP URL.'
else
  echo 'Remote access: use an SSH tunnel or an HTTPS reverse proxy.'
fi
if [[ "$secure" == 1 ]]; then echo 'Secure cookies enabled: sign in using the HTTPS reverse proxy.'; fi
if [ ! -f data/.credentials_printed ]; then
  printf 'Initial admin: admin / %s\n' "$(sed -n 's/^ADMIN_PASSWORD=//p' .env)"
  printf 'Initial viewer: viewer / %s\n' "$(sed -n 's/^VIEWER_PASSWORD=//p' .env)"
  touch data/.credentials_printed
else
  echo 'Existing installation: passwords preserved. Initial values in .env may no longer be current.'
fi
docker compose ps
