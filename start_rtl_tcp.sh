#!/usr/bin/env bash
# start_rtl_tcp.sh — Run rtl_tcp on the Mac mini to serve the RTL-SDR V3
# over the network so the BMAX B2 can use it as a remote SDR device.
#
# Usage:
#   ./start_rtl_tcp.sh            # foreground (Ctrl-C to stop)
#   ./start_rtl_tcp.sh --daemon   # background (writes PID to rtl_tcp.pid)
#   ./start_rtl_tcp.sh --stop     # kill background instance
set -euo pipefail

BIND_ADDR="0.0.0.0"
PORT=1234
GAIN=40          # RTL-SDR V3 gain (0-49 dB; 40 is a good starting point)
DEVICE_INDEX=0   # first dongle
PIDFILE="$(dirname "$0")/rtl_tcp.pid"

case "${1:-}" in
  --stop)
    if [[ -f "$PIDFILE" ]]; then
      PID=$(cat "$PIDFILE")
      echo "Stopping rtl_tcp (PID $PID)..."
      kill "$PID" 2>/dev/null && rm -f "$PIDFILE" && echo "Stopped."
    else
      echo "No PID file found; killing any rtl_tcp processes..."
      pkill -x rtl_tcp 2>/dev/null && echo "Done." || echo "None running."
    fi
    exit 0
    ;;

  --daemon)
    echo "Starting rtl_tcp in background on $BIND_ADDR:$PORT..."
    nohup rtl_tcp -a "$BIND_ADDR" -p "$PORT" -d "$DEVICE_INDEX" -g "$GAIN" \
      > "$(dirname "$0")/rtl_tcp.log" 2>&1 &
    echo $! > "$PIDFILE"
    sleep 1
    if kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
      echo "rtl_tcp running (PID $(cat "$PIDFILE"))"
      echo ""
      echo "BMAX B2 connection:"
      echo "  SDR_TCP_HOST=192.168.1.106"
      echo "  SDR_TCP_PORT=$PORT"
    else
      echo "ERROR: rtl_tcp failed to start. Check rtl_tcp.log"
      exit 1
    fi
    ;;

  *)
    echo "Starting rtl_tcp on $BIND_ADDR:$PORT (foreground — Ctrl-C to stop)"
    echo ""
    echo "BMAX B2 connection:"
    echo "  SDR_TCP_HOST=192.168.1.106"
    echo "  SDR_TCP_PORT=$PORT"
    echo ""
    exec rtl_tcp -a "$BIND_ADDR" -p "$PORT" -d "$DEVICE_INDEX" -g "$GAIN"
    ;;
esac
