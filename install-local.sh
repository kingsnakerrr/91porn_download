#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
command -v docker >/dev/null && docker compose version >/dev/null || { echo 'Install Docker Engine and Docker Compose v2 first.'; exit 1; }
command -v openssl >/dev/null || { echo 'Install openssl first.'; exit 1; }
if [ ! -f .env ]; then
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
BIND_IP=127.0.0.1
WEB_PORT=8091
MEDIA_DIR=$media_root
COOKIE_SECURE=0
ENV
fi
mkdir -p data
chmod 700 data .env
media_root=$(sed -n 's/^MEDIA_DIR=//p' .env | head -n1)
media_root=${media_root:-./media}
mkdir -p -- "$media_root"
printf 'VPS media root: %s\n' "$(realpath -- "$media_root")"
docker compose up -d --build
printf '\nWeb: http://127.0.0.1:%s\n' "$(sed -n 's/^WEB_PORT=//p' .env)"
if [ ! -f data/.credentials_printed ]; then
  printf 'Initial admin: admin / %s\n' "$(sed -n 's/^ADMIN_PASSWORD=//p' .env)"
  printf 'Initial viewer: viewer / %s\n' "$(sed -n 's/^VIEWER_PASSWORD=//p' .env)"
  touch data/.credentials_printed
else
  echo 'Existing installation: passwords preserved. Initial values in .env may no longer be current.'
fi
echo 'Use SSH port forwarding or an HTTPS reverse proxy for remote access.'
