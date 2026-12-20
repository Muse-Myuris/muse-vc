#!/bin/bash
# Wait until a transcript arrives, print it, exit.
# Set MUSE_VC_HOST to the PC's Tailscale IP.
# Token is read from ~/.config/muse-vc/token (mode 600).
tunnel_proxy="${HTTPS_PROXY%:*}:3130"
token_file="$HOME/.config/muse-vc/token"
[ -f "$token_file" ] || token_file="$HOME/.config/myuris-vc/token"
token=$(cat "$token_file" 2>/dev/null)
host="${MUSE_VC_HOST:-${MYURIS_VC_HOST:-127.0.0.1}}"
for i in $(seq 1 90); do
  out=$(curl -s --proxy "$tunnel_proxy" --max-time 10 -H "Authorization: Bearer $token" "http://$host:8765/pending")
  if [ -n "$out" ] && [ "$out" != '{"items": []}' ]; then
    echo "$out"
    exit 0
  fi
  sleep 2
done
echo '{"items": [], "timeout": true}'
