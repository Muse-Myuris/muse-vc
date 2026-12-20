#!/bin/bash
# Wait until a transcript arrives, print it, exit.
tunnel_proxy="${HTTPS_PROXY%:*}:3130"
token=$(cat ~/.config/myuris-vc/token 2>/dev/null)
for i in $(seq 1 90); do
  out=$(curl -s --proxy "$tunnel_proxy" --max-time 10 -H "Authorization: Bearer $token" "http://${MYURIS_VC_HOST:-127.0.0.1}:8765/pending")
  if [ -n "$out" ] && [ "$out" != '{"items": []}' ]; then
    echo "$out"
    exit 0
  fi
  sleep 2
done
echo '{"items": [], "timeout": true}'
