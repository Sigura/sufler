#!/usr/bin/env bash
# Keeps the knowledge base folder in sync between the laptop and the server with Syncthing, as a
# devbox service on each side (docs/08-store.md, Where it lives).
#
#   scripts/sync.sh id                                   this machine's device ID (made on first use)
#   scripts/sync.sh run --role server --peer LAPTOP_ID   on the server: devbox serve sync --port LAN_IP:22000 -- ...
#   scripts/sync.sh run --role laptop --peer SERVER_ID --address tcp://SERVER:22000
#                                                        on the laptop: devbox serve sync --peer SERVER:22000 -- ...
#
# Options of run: --kb DIR (default: kb of ~/.config/sufler/config.toml, else ~/sufler-kb),
# --listen PORT (22000). Keys and state stay in .sync/ of the project, never in the folder.
# Syncthing talks to the peer only: no discovery, no relays, no NAT traversal, no web page.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
home="${SUFLER_SYNC_HOME:-$root/.sync}"
folder_id="sufler-kb"

command -v syncthing >/dev/null || { echo "sync.sh needs syncthing: APT_PACKAGES in .devbox.conf"; exit 1; }

keys() {
    if [[ ! -f "$home/cert.pem" ]]; then
        echo "== making this machine's Syncthing keys in $home" >&2
        mkdir -p "$home" && chmod 700 "$home"
        syncthing generate --home "$home" --no-default-folder >/dev/null
    fi
    syncthing serve --home "$home" --device-id
}

default_kb() {
    local config="${XDG_CONFIG_HOME:-$HOME/.config}/sufler/config.toml" line
    # The quoted value, spaces and all; a comment after it is not part of it.
    line="$(sed -nE "s/^kb *= *[\"']([^\"']*)[\"'].*/\1/p" "$config" 2>/dev/null | head -1 || true)"
    if [[ -n "$line" ]]; then
        echo "${line/#\~/$HOME}"
    else
        echo "$HOME/sufler-kb"
    fi
}

case "${1:-}" in
    id) keys; exit 0 ;;
    run) shift ;;
    *) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac

role="" peer="" address="dynamic" kb="" listen=22000
while [[ $# -gt 0 ]]; do
    case "$1" in
        --role) role="$2"; shift 2 ;;
        --peer) peer="$2"; shift 2 ;;
        --address) address="$2"; shift 2 ;;
        --kb) kb="$2"; shift 2 ;;
        --listen) listen="$2"; shift 2 ;;
        *) echo "unknown option: $1"; exit 1 ;;
    esac
done
[[ "$role" == server || "$role" == laptop ]] || { echo "--role must be server or laptop"; exit 1; }
[[ "$peer" =~ ^[A-Z2-7]{7}(-[A-Z2-7]{7}){7}$ ]] || { echo "--peer must be the other side's device ID (scripts/sync.sh id there)"; exit 1; }
[[ "$role" == server || "$address" != dynamic ]] || { echo "the laptop needs --address tcp://SERVER:PORT"; exit 1; }
kb="${kb:-$(default_kb)}"
[[ -d "$kb" ]] || { echo "no folder $kb: mount it into the devbox (RW_MOUNTS) or pass --kb"; exit 1; }

self="$(keys)"
other="laptop"
versioning=""
if [[ "$role" == server ]]; then
    # A deletion syncs too: the server keeps old copies, so it stays the backup.
    versioning='<versioning type="staggered"><param key="maxAge" val="31536000"></param><cleanupIntervalS>3600</cleanupIntervalS></versioning>'
else
    other="server"
fi

echo "== $role $self, peer $other $peer at $address, folder $kb"
# Each machine builds its own index from the files.
grep -qxF ".index" "$kb/.stignore" 2>/dev/null || echo ".index" >>"$kb/.stignore"

# The whole config is written on every start, so what runs is what this script says.
cat >"$home/config.xml" <<EOF
<configuration version="37">
    <folder id="$folder_id" label="$folder_id" path="$kb" type="sendreceive" fsWatcherEnabled="true" fsWatcherDelayS="2" rescanIntervalS="3600">
        <device id="$self"></device>
        <device id="$peer"></device>
        $versioning
    </folder>
    <device id="$self" name="$role"><address>dynamic</address></device>
    <device id="$peer" name="$other"><address>$address</address></device>
    <gui enabled="false"></gui>
    <options>
        <listenAddress>tcp://0.0.0.0:$listen</listenAddress>
        <globalAnnounceEnabled>false</globalAnnounceEnabled>
        <localAnnounceEnabled>false</localAnnounceEnabled>
        <relaysEnabled>false</relaysEnabled>
        <natEnabled>false</natEnabled>
        <urAccepted>-1</urAccepted>
        <autoUpgradeIntervalH>0</autoUpgradeIntervalH>
        <crashReportingEnabled>false</crashReportingEnabled>
        <startBrowser>false</startBrowser>
    </options>
</configuration>
EOF
chmod 600 "$home/config.xml"
exec syncthing serve --home "$home" --no-browser --no-upgrade --no-restart
