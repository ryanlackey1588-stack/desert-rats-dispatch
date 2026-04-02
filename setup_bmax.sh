#!/usr/bin/env bash
# setup_bmax.sh — Post-install setup for Desert Rats Dispatch on BMAX B2 (Debian 13)
# Run once as root after first boot:
#   bash setup_bmax.sh YOUR_OPENAI_API_KEY
set -euo pipefail

OPENAI_KEY="${1:-}"
APP_DIR="/opt/dispatch"
DATA_DIR="/var/lib/dispatch"
SERVICE_USER="dispatch"

if [[ $EUID -ne 0 ]]; then
  echo "Run as root: sudo bash setup_bmax.sh YOUR_OPENAI_API_KEY"
  exit 1
fi

if [[ -z "$OPENAI_KEY" ]]; then
  echo "Usage: sudo bash setup_bmax.sh YOUR_OPENAI_API_KEY"
  exit 1
fi

echo ""
echo "╔══════════════════════════════════════════════════╗"
echo "║  Desert Rats Dispatch — BMAX B2 Setup            ║"
echo "╚══════════════════════════════════════════════════╝"
echo ""

# ---------------------------------------------------------------------------
# 1. System packages
# ---------------------------------------------------------------------------
echo "==> Installing system packages..."
apt-get update -qq
apt-get install -y \
    build-essential cmake git curl wget \
    sox libsox-fmt-all \
    python3 python3-pip python3-venv \
    rtl-sdr librtlsdr-dev \
    ffmpeg \
    2>/dev/null

# Blacklist DVB kernel modules that conflict with RTL-SDR
if ! grep -q "rtl2832" /etc/modprobe.d/rtlsdr.conf 2>/dev/null; then
    echo "==> Blacklisting DVB kernel modules..."
    tee /etc/modprobe.d/rtlsdr.conf > /dev/null <<'EOF'
blacklist dvb_usb_rtl28xxu
blacklist rtl2832
blacklist rtl2830
EOF
fi

# ---------------------------------------------------------------------------
# 2. Service user
# ---------------------------------------------------------------------------
if ! id "$SERVICE_USER" &>/dev/null; then
    echo "==> Creating service user: $SERVICE_USER"
    useradd -r -s /usr/sbin/nologin -d "$APP_DIR" "$SERVICE_USER"
    usermod -aG plugdev "$SERVICE_USER"   # access to USB/RTL-SDR
fi

# ---------------------------------------------------------------------------
# 3. App directory
# ---------------------------------------------------------------------------
echo "==> Setting up $APP_DIR..."
mkdir -p "$APP_DIR"
mkdir -p "$DATA_DIR/audio"
chown -R "$SERVICE_USER:$SERVICE_USER" "$DATA_DIR"

# Copy dispatch files if we're running from inside them
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ "$SCRIPT_DIR" != "$APP_DIR" ]]; then
    echo "  Copying app files from $SCRIPT_DIR → $APP_DIR..."
    cp -r "$SCRIPT_DIR"/. "$APP_DIR/"
fi

# ---------------------------------------------------------------------------
# 4. Write .env
# ---------------------------------------------------------------------------
echo "==> Writing /opt/dispatch/.env..."
cat > "$APP_DIR/.env" <<EOF
# Desert Rats Dispatch — BMAX B2 runtime config

# OpenAI API key (Whisper transcription + GPT parsing)
OPENAI_API_KEY=${OPENAI_KEY}

# Remote RTL-SDR server (Mac mini)
SDR_TCP_HOST=192.168.1.106
SDR_TCP_PORT=1234
SDR_FREQUENCY=449650000
SDR_GAIN=40

# Storage
DISPATCH_DB_PATH=${DATA_DIR}/events.db
DISPATCH_AUDIO_DIR=${DATA_DIR}/audio

# Flask
FLASK_HOST=0.0.0.0
FLASK_PORT=5001
EOF
chmod 600 "$APP_DIR/.env"
chown "$SERVICE_USER:$SERVICE_USER" "$APP_DIR/.env"

# ---------------------------------------------------------------------------
# 5. Python venv + packages
# ---------------------------------------------------------------------------
echo "==> Creating Python venv..."
python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install --upgrade pip -q
"$APP_DIR/venv/bin/pip" install -q \
    flask>=3.0.0 \
    httpx>=0.27.0 \
    numpy>=1.26.0 \
    scipy>=1.13.0 \
    python-dotenv>=1.0.0 \
    pyyaml>=6.0

# ---------------------------------------------------------------------------
# 6. Build whisper.cpp (offline fallback)
# ---------------------------------------------------------------------------
echo "==> Building whisper.cpp (offline transcription fallback)..."
if [[ ! -d "$APP_DIR/whisper.cpp/.git" ]]; then
    git clone --depth 1 https://github.com/ggerganov/whisper.cpp.git "$APP_DIR/whisper.cpp"
fi
mkdir -p "$APP_DIR/whisper.cpp/build"
cmake -S "$APP_DIR/whisper.cpp" -B "$APP_DIR/whisper.cpp/build" \
    -DCMAKE_BUILD_TYPE=Release -DWHISPER_SDL2=OFF 2>/dev/null
cmake --build "$APP_DIR/whisper.cpp/build" --config Release -j "$(nproc)" 2>/dev/null
echo "  whisper.cpp built"

# ---------------------------------------------------------------------------
# 7. Download Whisper model
# ---------------------------------------------------------------------------
echo "==> Downloading whisper base.en model (~148MB)..."
mkdir -p "$APP_DIR/models"
MODEL="$APP_DIR/models/ggml-base.en.bin"
if [[ ! -f "$MODEL" ]] || [[ $(stat -c%s "$MODEL" 2>/dev/null || echo 0) -lt 100000000 ]]; then
    curl -L --progress-bar \
        -o "$MODEL" \
        "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin"
fi

# ---------------------------------------------------------------------------
# 8. systemd service
# ---------------------------------------------------------------------------
echo "==> Installing systemd service..."
cat > /etc/systemd/system/dispatch.service <<EOF
[Unit]
Description=Desert Rats Radio Dispatch Logger
After=network.target
Wants=network-online.target

[Service]
Type=simple
User=${SERVICE_USER}
WorkingDirectory=${APP_DIR}
ExecStart=${APP_DIR}/venv/bin/python ${APP_DIR}/main.py --port 5001
Restart=on-failure
RestartSec=10
StandardOutput=journal
StandardError=journal
SyslogIdentifier=dispatch

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable dispatch
systemctl start dispatch
echo "  dispatch.service enabled and started"

# ---------------------------------------------------------------------------
# 9. udev rule for RTL-SDR (so service user has USB access)
# ---------------------------------------------------------------------------
if [[ ! -f /etc/udev/rules.d/20-rtlsdr.rules ]]; then
    echo "==> Adding udev rule for RTL-SDR..."
    cat > /etc/udev/rules.d/20-rtlsdr.rules <<'EOF'
SUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2838", MODE="0666", GROUP="plugdev"
SUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2832", MODE="0666", GROUP="plugdev"
EOF
    udevadm control --reload-rules
fi

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------
BMAX_IP=$(hostname -I | awk '{print $1}')
echo ""
echo "╔══════════════════════════════════════════════════╗"
echo "║  Setup complete!                                  ║"
echo "╠══════════════════════════════════════════════════╣"
echo "║  Service:   systemctl status dispatch             ║"
echo "║  Logs:      journalctl -u dispatch -f             ║"
echo "╠══════════════════════════════════════════════════╣"
echo "  Dashboard:  http://${BMAX_IP}:5001"
echo "╚══════════════════════════════════════════════════╝"
