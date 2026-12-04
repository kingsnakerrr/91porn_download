"""Rebuild the standalone GitHub installation script after source changes."""
import base64, hashlib, io, tarfile
from pathlib import Path
root=Path(__file__).resolve().parent
files=['app.py','hls_selftest.py','collector.py','compose.yaml','Dockerfile','requirements.txt','install-local.sh','README.md','example-feed.json','.gitignore','.dockerignore','build-installer.py','storage-setup.py','local-bot-supervisor.sh']
files += [p.relative_to(root).as_posix() for d in ('static','templates') for p in sorted((root/d).glob('*')) if p.is_file()]
buf=io.BytesIO()
with tarfile.open(fileobj=buf, mode='w:gz') as archive:
    for name in files: archive.add(root/name,arcname=name,recursive=False)
payload=buf.getvalue(); checksum=hashlib.sha256(payload).hexdigest()
header='''#!/usr/bin/env bash
# Remi Media V1.6 standalone installer (embedded release archive).
set -euo pipefail
if [[ -f "$(dirname -- "${BASH_SOURCE[0]}")/app.py" && -f "$(dirname -- "${BASH_SOURCE[0]}")/install-local.sh" ]]; then
  exec bash "$(dirname -- "${BASH_SOURCE[0]}")/install-local.sh"
fi
command -v docker >/dev/null && docker compose version >/dev/null || { echo 'Install Docker Engine and Docker Compose v2 first.'; exit 1; }
command -v openssl >/dev/null || { echo 'Install openssl first.'; exit 1; }
for cmd in base64 sha256sum tar mktemp cp realpath; do command -v "$cmd" >/dev/null || { echo "Missing $cmd"; exit 1; }; done
DEST=${REMI_INSTALL_DIR:-/opt/remi-media}
case "$DEST" in /*) ;; *) echo 'Install path must be absolute'; exit 1;; esac
DEST=$(realpath -m -- "$DEST")
case "$DEST" in /|/opt|/etc|/usr|/var|/root|/home|/tmp|/mnt|/srv|/bin|/sbin|/lib|/dev|/proc|/sys) echo 'Choose a dedicated project directory'; exit 1;; esac
mkdir -p -- "$DEST"
if [[ -n "$(ls -A -- "$DEST")" && ! -f "$DEST/app.py" ]]; then echo 'Target is not an existing Remi Media project; choose an empty directory.'; exit 1; fi
STAGE=$(mktemp -d)
trap 'rm -rf -- "$STAGE"' EXIT
base64 -d > "$STAGE/release.tar.gz" <<'REMI_PAYLOAD'
'''
footer=f'''REMI_PAYLOAD
printf '%s  %s\\n' '{checksum}' "$STAGE/release.tar.gz" | sha256sum -c -
mkdir "$STAGE/src"
tar -xzf "$STAGE/release.tar.gz" -C "$STAGE/src"
cp -a "$STAGE/src/." "$DEST/"
cd "$DEST"
bash install-local.sh
'''
(root/'install.sh').write_text(header+base64.encodebytes(payload).decode()+footer,encoding='utf-8',newline='\n')
(root/'install.sh').chmod(0o755)
