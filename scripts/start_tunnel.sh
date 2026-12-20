#!/usr/bin/env bash
set -euo pipefail

PORT="${VOICEORDER_BACKEND_PORT:-8000}"

echo "=================================================================="
echo " VoiceOrder Public Tunnel Helper (targeting http://localhost:${PORT})"
echo "=================================================================="
echo ""
echo "Once the tunnel URL prints below (e.g. https://xxxx.trycloudflare.com or https://xxxx.ngrok-free.app):"
echo "  1. Set in voiceorder/.env:"
echo "       PUBLIC_BASE_URL=https://<tunnel-host>"
echo "       PUBLIC_WS_URL=wss://<tunnel-host>"
echo "  2. Recreate backend so it loads the new URLs:"
echo "       docker compose up -d --force-recreate backend"
echo "  3. Paste these endpoints in your Exotel App Bazaar Flow:"
echo "       Voicebot WSS URL     : wss://<tunnel-host>/ws/exotel/stream"
echo "       Passthru URL         : https://<tunnel-host>/api/telephony/exotel-passthru"
echo "       Status Callback URL  : https://<tunnel-host>/api/telephony/exotel-status"
echo "  4. Verify readiness via: curl http://localhost:8000/api/telephony/status"
echo ""

if command -v cloudflared >/dev/null 2>&1; then
  echo "Starting Cloudflare quick tunnel..."
  exec cloudflared tunnel --url "http://localhost:${PORT}"
elif command -v ngrok >/dev/null 2>&1; then
  echo "Starting ngrok tunnel..."
  exec ngrok http "${PORT}"
else
  echo "ERROR: Neither 'cloudflared' nor 'ngrok' is installed on PATH." >&2
  echo "Install one on macOS via:" >&2
  echo "  brew install cloudflared" >&2
  echo "  # or: brew install ngrok" >&2
  exit 1
fi

