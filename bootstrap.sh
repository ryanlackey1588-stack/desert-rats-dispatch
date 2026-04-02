#!/usr/bin/env bash
# bootstrap.sh — Setup script for radio dispatch logger
# Works on macOS (dev) and Debian 12 (deploy on BMAX B2)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

WHISPER_DIR="$SCRIPT_DIR/whisper.cpp"
MODELS_DIR="$SCRIPT_DIR/models"
VENV_DIR="$SCRIPT_DIR/venv"
AUDIO_DIR="$SCRIPT_DIR/test_audio"

# Detect OS
OS="$(uname -s)"
ARCH="$(uname -m)"
echo "==> Bootstrap: $OS / $ARCH"

# --------------------------------------------------------------------------
# 1. System dependencies
# --------------------------------------------------------------------------
install_system_deps() {
    if [[ "$OS" == "Darwin" ]]; then
        echo "==> Installing macOS deps via Homebrew..."
        if ! command -v brew &>/dev/null; then
            echo "ERROR: Homebrew not found. Install from https://brew.sh"
            exit 1
        fi
        # Only install missing packages
        for pkg in cmake sox python3; do
            if ! brew list "$pkg" &>/dev/null; then
                brew install "$pkg"
            else
                echo "  $pkg already installed"
            fi
        done
        # RTL-SDR (optional on macOS — only needed for live mode)
        if ! brew list librtlsdr &>/dev/null; then
            echo "  Installing librtlsdr (for live SDR mode)..."
            brew install librtlsdr || echo "  WARNING: librtlsdr install failed — --test-mode will still work"
        fi

    elif [[ "$OS" == "Linux" ]]; then
        echo "==> Installing Debian/Ubuntu deps via apt..."
        export DEBIAN_FRONTEND=noninteractive
        sudo apt-get update -qq
        sudo apt-get install -y \
            build-essential cmake git \
            sox libsox-fmt-all \
            python3 python3-pip python3-venv \
            rtl-sdr librtlsdr-dev \
            ffmpeg \
            curl wget \
            2>/dev/null
        # Blacklist kernel DVB drivers that conflict with RTL-SDR
        if ! grep -q "rtl2832" /etc/modprobe.d/rtlsdr.conf 2>/dev/null; then
            echo "==> Blacklisting DVB kernel modules..."
            sudo tee /etc/modprobe.d/rtlsdr.conf > /dev/null <<'EOF'
blacklist dvb_usb_rtl28xxu
blacklist rtl2832
blacklist rtl2830
EOF
            echo "  NOTE: Reboot or run 'sudo rmmod dvb_usb_rtl28xxu' to take effect"
        fi
    else
        echo "ERROR: Unsupported OS: $OS"
        exit 1
    fi
}

# --------------------------------------------------------------------------
# 2. Build whisper.cpp
# --------------------------------------------------------------------------
build_whisper() {
    if [[ -f "$WHISPER_DIR/build/bin/whisper-cli" ]] || [[ -f "$WHISPER_DIR/main" ]]; then
        echo "==> whisper.cpp already built — skipping"
        return
    fi

    echo "==> Cloning whisper.cpp..."
    if [[ -d "$WHISPER_DIR/.git" ]]; then
        echo "  Already cloned, pulling latest..."
        git -C "$WHISPER_DIR" pull --ff-only || true
    else
        git clone --depth 1 https://github.com/ggerganov/whisper.cpp.git "$WHISPER_DIR"
    fi

    echo "==> Building whisper.cpp..."
    mkdir -p "$WHISPER_DIR/build"
    cd "$WHISPER_DIR/build"

    CMAKE_ARGS="-DCMAKE_BUILD_TYPE=Release"
    # Enable Metal on macOS for GPU acceleration
    if [[ "$OS" == "Darwin" ]] && [[ "$ARCH" == "arm64" || "$ARCH" == "x86_64" ]]; then
        CMAKE_ARGS="$CMAKE_ARGS -DWHISPER_METAL=ON"
        echo "  Metal acceleration enabled (macOS)"
    fi

    cmake .. $CMAKE_ARGS
    cmake --build . --config Release -j "$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 2)"
    cd "$SCRIPT_DIR"
    echo "==> whisper.cpp built successfully"
}

# --------------------------------------------------------------------------
# 3. Download model
# --------------------------------------------------------------------------
download_model() {
    mkdir -p "$MODELS_DIR"
    MODEL_FILE="$MODELS_DIR/ggml-base.en.bin"

    if [[ -f "$MODEL_FILE" ]]; then
        SIZE=$(stat -f%z "$MODEL_FILE" 2>/dev/null || stat -c%s "$MODEL_FILE" 2>/dev/null || echo 0)
        if [[ "$SIZE" -gt 100000000 ]]; then
            echo "==> Model already downloaded ($SIZE bytes) — skipping"
            return
        fi
    fi

    echo "==> Downloading whisper base.en model (~148MB)..."
    MODEL_URL="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin"
    curl -L --progress-bar -o "$MODEL_FILE" "$MODEL_URL"
    echo "==> Model downloaded to $MODEL_FILE"
}

# --------------------------------------------------------------------------
# 4. Python virtual environment
# --------------------------------------------------------------------------
setup_venv() {
    if [[ -d "$VENV_DIR" ]]; then
        echo "==> Python venv already exists — updating packages..."
    else
        echo "==> Creating Python virtual environment..."
        python3 -m venv "$VENV_DIR"
    fi

    source "$VENV_DIR/bin/activate"
    pip install --upgrade pip -q

    echo "==> Installing Python packages..."
    pip install -q \
        flask>=3.0.0 \
        httpx>=0.27.0 \
        numpy>=1.26.0 \
        scipy>=1.13.0 \
        python-dotenv>=1.0.0 \
        pyyaml>=6.0 \
        click>=8.1.0

    echo "==> Python packages installed"
    deactivate
}

# --------------------------------------------------------------------------
# 5. Create runtime directories
# --------------------------------------------------------------------------
setup_dirs() {
    mkdir -p "$AUDIO_DIR"
    mkdir -p "$SCRIPT_DIR/data"

    # Create default .env if missing
    if [[ ! -f "$SCRIPT_DIR/.env" ]]; then
        cat > "$SCRIPT_DIR/.env" <<'EOF'
# Radio Dispatch Logger — Environment Variables
# Copy this file to .env and fill in your values

# Claude API key (required for AI parsing; regex fallback used if missing)
ANTHROPIC_API_KEY=

# Database path (default: ./data/events.db)
DISPATCH_DB_PATH=

# Audio chunk storage (default: ./data/audio/)
DISPATCH_AUDIO_DIR=

# Override whisper model path (default: ./models/ggml-base.en.bin)
WHISPER_MODEL=

# Override whisper binary path (default: auto-detect)
WHISPER_BIN=

# SDR frequency in Hz (default: 449650000)
SDR_FREQUENCY=449650000

# SDR gain 0-49 (default: 40)
SDR_GAIN=40
EOF
        echo "==> Created .env template — edit to add ANTHROPIC_API_KEY"
    fi
}

# --------------------------------------------------------------------------
# 6. Generate test WAV file
# --------------------------------------------------------------------------
generate_test_audio() {
    TEST_WAV="$AUDIO_DIR/test_checkin.wav"
    if [[ -f "$TEST_WAV" ]]; then
        echo "==> Test audio already exists — skipping"
        return
    fi

    echo "==> Generating synthetic test WAV files..."

    # Generate a tone-based test file that sox can produce without TTS
    # 3-second 440Hz tone at 16kHz mono (placeholder for real radio audio)
    if command -v sox &>/dev/null; then
        sox -n -r 16000 -c 1 -b 16 "$AUDIO_DIR/test_tone.wav" \
            synth 3 sine 440 gain -10 2>/dev/null || true
        echo "  Created test_tone.wav (440Hz tone)"
    fi

    # Create a README explaining test audio format
    cat > "$AUDIO_DIR/README.txt" <<'EOF'
Test Audio Directory
====================
Place 16kHz mono WAV files here for --test-mode playback.

File naming convention:
  test_checkin_KE0BPD.wav   — runner check-in call
  test_medical_AE0IF.wav    — medical emergency
  test_weather_KE0ZZZ.wav   — weather report

Audio requirements:
  Format: WAV (PCM 16-bit)
  Sample rate: 16000 Hz
  Channels: 1 (mono)
  Duration: 2–30 seconds

Convert existing audio:
  sox input.mp3 -r 16000 -c 1 -b 16 output.wav

Record from radio (via line-in on macOS):
  sox -d -r 16000 -c 1 -b 16 output.wav trim 0 10
EOF
    echo "  Created test_audio/README.txt"
}

# --------------------------------------------------------------------------
# 7. Find whisper binary
# --------------------------------------------------------------------------
print_whisper_path() {
    WHISPER_BIN=""
    if [[ -f "$WHISPER_DIR/build/bin/whisper-cli" ]]; then
        WHISPER_BIN="$WHISPER_DIR/build/bin/whisper-cli"
    elif [[ -f "$WHISPER_DIR/main" ]]; then
        WHISPER_BIN="$WHISPER_DIR/main"
    fi

    if [[ -n "$WHISPER_BIN" ]]; then
        echo "==> whisper binary: $WHISPER_BIN"
    else
        echo "WARNING: whisper binary not found — check build output above"
    fi
}

# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
echo ""
echo "╔══════════════════════════════════════════════╗"
echo "║  Desert Rats Radio Dispatch Logger — Setup   ║"
echo "╚══════════════════════════════════════════════╝"
echo ""

install_system_deps
build_whisper
download_model
setup_venv
setup_dirs
generate_test_audio
print_whisper_path

echo ""
echo "╔══════════════════════════════════════════════╗"
echo "║  Bootstrap complete!                          ║"
echo "╠══════════════════════════════════════════════╣"
echo "║  To start (test mode):                        ║"
echo "║    source venv/bin/activate                   ║"
echo "║    python main.py --test-mode                 ║"
echo "║                                               ║"
echo "║  To start (live SDR):                         ║"
echo "║    source venv/bin/activate                   ║"
echo "║    python main.py                             ║"
echo "║                                               ║"
echo "║  Dashboard: http://localhost:5001             ║"
echo "╚══════════════════════════════════════════════╝"
