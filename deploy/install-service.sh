#!/usr/bin/env bash
# Install or update Harness for VTOM as a systemd service started at boot (SPEC §10.13).
#
#   sudo ./deploy/install-service.sh --allowed-host 192.168.1.10 --allowed-host vtom-ia
#
# Options:
#   --allowed-host NAME  name or address the browsers use to reach the page (repeat)
#   --port N             port (default 8765)
#   --source SPEC        what uv installs (default: the GitHub main branch);
#                        a local folder or a git URL with @tag also work
#   --no-start           install and enable, do not start now
#
# Files:
#   /opt/harness-for-vtom/            hfv, its Python and its packages
#   /etc/harness-for-vtom/hfv.env     network settings, access token, secrets (root:hfv 640)
#   /var/lib/harness-for-vtom/        configuration (config.yaml), secrets saved from the
#                                     Settings page (secrets.env, 600), audit log, trends
#   /etc/systemd/system/harness-for-vtom.service
set -euo pipefail

PORT=8765
SOURCE="git+https://github.com/SebastienDelecolle/HarnessForVTOM@main"
START=1
HOSTS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --allowed-host) HOSTS+=("$2"); shift 2 ;;
        --port) PORT="$2"; shift 2 ;;
        --source) SOURCE="$2"; shift 2 ;;
        --no-start) START=0; shift ;;
        -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done

[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 2; }
command -v systemctl >/dev/null || { echo "systemd is required" >&2; exit 2; }

HERE="$(cd "$(dirname "$0")" && pwd)"
PREFIX=/opt/harness-for-vtom
ETC=/etc/harness-for-vtom
STATE=/var/lib/harness-for-vtom
UNIT=/etc/systemd/system/harness-for-vtom.service

# 1. uv, then hfv with its own Python under /opt.
UV="$(command -v uv || true)"
if [ -z "$UV" ]; then
    curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin INSTALLER_NO_MODIFY_PATH=1 sh
    UV=/usr/local/bin/uv
fi
export UV_TOOL_DIR="$PREFIX/tools" UV_TOOL_BIN_DIR="$PREFIX/bin" UV_PYTHON_INSTALL_DIR="$PREFIX/python"
"$UV" tool install --python 3.12 --reinstall --refresh "$SOURCE"
"$PREFIX/bin/hfv" --help >/dev/null

# 2. Service account and folders.
id hfv >/dev/null 2>&1 || useradd --system --home-dir "$STATE" --shell /usr/sbin/nologin hfv
install -d -o hfv -g hfv -m 750 "$STATE"
install -d -o root -g hfv -m 750 "$ETC"

# 3. Settings: written once, kept on update.
if [ ! -f "$ETC/hfv.env" ]; then
    [ ${#HOSTS[@]} -gt 0 ] || HOSTS=("$(hostname -I | awk '{print $1}')" "$(hostname)")
    TOKEN="$(head -c 32 /dev/urandom | base64 | tr -d '/+=' | head -c 40)"
    umask 027
    cat > "$ETC/hfv.env" <<ENV
# Harness for VTOM service settings. Restart after a change:
#   systemctl restart harness-for-vtom
HFV_WEB_HOST=0.0.0.0
HFV_WEB_PORT=$PORT
# Names or addresses the browsers use to reach the page, comma separated.
HFV_WEB_ALLOWED_HOSTS=$(IFS=,; echo "${HOSTS[*]}")
# Fixed access token: open http://HOST:PORT/?token=<value>
HFV_WEB_TOKEN=$TOKEN
# 1: no token at all, the page opens from any browser of the network (trusted network only).
#HFV_WEB_NO_TOKEN=1
# Secrets named in config.yaml (*_env fields): set them in the Settings page
# (stored in $STATE/secrets.env), or here. A value set here takes precedence.
#HFV_LLM_API_KEY=
#HFV_VTOM_TOKEN=
ENV
    chown root:hfv "$ETC/hfv.env"
    chmod 640 "$ETC/hfv.env"
fi

# 4. systemd unit.
install -m 644 "$HERE/harness-for-vtom.service" "$UNIT"
systemctl daemon-reload
systemctl enable harness-for-vtom.service
if [ "$START" -eq 1 ]; then
    systemctl restart harness-for-vtom.service
    sleep 3
    systemctl --no-pager --lines=5 status harness-for-vtom.service || true
fi

set -a; . "$ETC/hfv.env"; set +a
echo
echo "Page: http://${HFV_WEB_ALLOWED_HOSTS%%,*}:${HFV_WEB_PORT}/?token=${HFV_WEB_TOKEN}"
echo "Configuration and secrets: the Settings page ($STATE/config.yaml, $STATE/secrets.env)."
echo "Network settings and access token: $ETC/hfv.env"
