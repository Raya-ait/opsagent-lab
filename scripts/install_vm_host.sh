#!/usr/bin/env bash
# Install/update this project's Linux host collector, preserving existing model settings.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
if [[ "$(pwd)" != /root/opsagent-lab || "$(id -u)" != 0 ]]; then
  printf 'Run this script as root in /root/opsagent-lab.\n' >&2
  exit 1
fi
docker info >/dev/null
docker compose version >/dev/null
install -d -m 755 /root/opsagent-lab/run
install -d -m 700 /etc/opsagent-lab
python3 - <<'PY'
import json
import secrets
import subprocess
from pathlib import Path
path = Path('.env')
lines = path.read_text().splitlines() if path.exists() else Path('.env.example').read_text().splitlines()
values = dict(line.split('=', 1) for line in lines if '=' in line and not line.lstrip().startswith('#'))
token = values.get('HOST_AGENT_TOKEN', '').strip().strip('"').strip("'") or secrets.token_urlsafe(32)
image = values.get('NGINX_IMAGE', '').strip()
if not image:
    cached = subprocess.run(['docker', 'image', 'inspect', 'nginx:latest'], capture_output=True, text=True)
    digests = json.loads(cached.stdout)[0].get('RepoDigests', []) if cached.returncode == 0 else []
    image = digests[0] if digests else 'nginx:1.28-alpine'
lines = [line for line in lines if line.split('=', 1)[0].strip() not in {'HOST_AGENT_TOKEN', 'NGINX_IMAGE'}]
path.write_text('\n'.join(lines + ['HOST_AGENT_TOKEN=' + token, 'NGINX_IMAGE=' + image]) + '\n')
path.chmod(0o600)
env = Path('/etc/opsagent-lab/host-agent.env')
env.write_text('HOST_AGENT_TOKEN=' + token + '\n')
env.chmod(0o600)
PY
install -m 644 deploy/opsagent-host.service /etc/systemd/system/opsagent-host.service
systemctl daemon-reload
systemctl enable opsagent-host.service
systemctl restart opsagent-host.service
systemctl is-active opsagent-host.service
docker compose -f compose.yaml -f compose.vm.yaml -p opsagent-lab config --quiet
printf 'Host collector installed. Start the VM extension with compose.yaml and compose.vm.yaml.\n'
