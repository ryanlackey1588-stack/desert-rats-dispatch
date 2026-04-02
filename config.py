"""
config.py — All configuration for the radio dispatch logger.
Values come from environment variables or .env file, with sensible defaults.
"""
import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env from the dispatch directory
_HERE = Path(__file__).parent
load_dotenv(_HERE / ".env", override=True)

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
BASE_DIR = _HERE
DATA_DIR = Path(os.getenv("DISPATCH_DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = Path(os.getenv("DISPATCH_DB_PATH", str(DATA_DIR / "events.db")))
AUDIO_DIR = Path(os.getenv("DISPATCH_AUDIO_DIR", str(DATA_DIR / "audio")))
TEST_AUDIO_DIR = BASE_DIR / "test_audio"

# whisper.cpp — auto-detect binary from common build locations
def _find_whisper_bin() -> str:
    candidates = [
        os.getenv("WHISPER_BIN", ""),
        str(BASE_DIR / "whisper.cpp" / "build" / "bin" / "whisper-cli"),
        str(BASE_DIR / "whisper.cpp" / "build" / "bin" / "main"),
        str(BASE_DIR / "whisper.cpp" / "main"),
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return c
    return candidates[1]  # return preferred path even if missing (bootstrap handles it)

WHISPER_BIN = _find_whisper_bin()
WHISPER_MODEL = Path(os.getenv("WHISPER_MODEL", str(BASE_DIR / "models" / "ggml-base.en.bin")))
WHISPER_THREADS = int(os.getenv("WHISPER_THREADS", "4"))
WHISPER_LANGUAGE = "en"

# ---------------------------------------------------------------------------
# API keys
# ---------------------------------------------------------------------------
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_WHISPER_MODEL = "whisper-1"             # OpenAI Whisper transcription API
OPENAI_PARSE_MODEL   = "gpt-4o-mini"           # OpenAI model for event parsing

# Anthropic kept as optional secondary option
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = "claude-haiku-4-5-20251001"

# ---------------------------------------------------------------------------
# SDR / Audio
# ---------------------------------------------------------------------------
SDR_FREQUENCY_HZ = int(os.getenv("SDR_FREQUENCY", "449650000"))
SDR_FREQUENCY_MHZ = SDR_FREQUENCY_HZ / 1_000_000
SDR_SAMPLE_RATE = 12000          # rtl_fm output sample rate
SDR_GAIN = int(os.getenv("SDR_GAIN", "40"))
SDR_SQUELCH = 10                 # rtl_fm squelch level (-l flag)
SDR_CTCSS_HZ = 151.4             # WestCo repeater tone

# Remote SDR: set SDR_TCP_HOST to the Mac mini IP to use rtl_tcp network source
# e.g. SDR_TCP_HOST=192.168.1.106  SDR_TCP_PORT=1234
# Leave blank to use a locally-attached USB dongle.
SDR_TCP_HOST = os.getenv("SDR_TCP_HOST", "")
SDR_TCP_PORT = int(os.getenv("SDR_TCP_PORT", "1234"))

AUDIO_SAMPLE_RATE = 16000        # whisper.cpp requires 16kHz
AUDIO_CHANNELS = 1
AUDIO_BIT_DEPTH = 16

# VAD (Voice Activity Detection) parameters
VAD_FRAME_SAMPLES = 1600         # 100ms at 16kHz
VAD_RMS_THRESHOLD = 200          # tune higher to reject noise
VAD_PRE_ROLL_FRAMES = 5          # frames to include before speech (500ms)
VAD_POST_ROLL_FRAMES = 10        # frames of silence before cutting (1s)
VAD_MIN_CHUNK_SECONDS = 0.5
VAD_MAX_CHUNK_SECONDS = 30.0

# ---------------------------------------------------------------------------
# Flask dashboard
# ---------------------------------------------------------------------------
FLASK_HOST = os.getenv("FLASK_HOST", "0.0.0.0")
FLASK_PORT = int(os.getenv("FLASK_PORT", "5001"))
FLASK_DEBUG = os.getenv("FLASK_DEBUG", "false").lower() == "true"
FLASK_SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "dispatch-secret-change-me")

# ---------------------------------------------------------------------------
# Radio network — station registry
# ---------------------------------------------------------------------------
STATIONS = {
    "KE0ZZZ": {"name": "Net Control", "location": "Hawkeye TH", "role": "net_control",
                "lat": 39.0551, "lon": -108.7346},
    "KE0BPD": {"name": "KE0BPD",     "location": "Pizza/Crossroads", "role": "aid_station",
                "lat": 39.0601, "lon": -108.7501},
    "KF0NYB": {"name": "KF0NYB",     "location": "Andy's Trail",     "role": "aid_station",
                "lat": 39.0712, "lon": -108.7623},
    "AE0IF":  {"name": "AE0IF",      "location": "Bangs Canyon",     "role": "aid_station",
                "lat": 39.0445, "lon": -108.7189},
    "N0WKR":  {"name": "N0WKR",      "location": "Lunch Loops",      "role": "aid_station",
                "lat": 39.0380, "lon": -108.7055},
    "K0DZ":   {"name": "K0DZ",       "location": "Kodels Canyon",    "role": "aid_station",
                "lat": 39.0298, "lon": -108.6934},
    "AE0WZ":  {"name": "AE0WZ",      "location": "Gunny Loop",       "role": "aid_station",
                "lat": 39.0201, "lon": -108.6812},
    "W0RRZ":  {"name": "W0RRZ",      "location": "Mobile",           "role": "medical",
                "lat": None, "lon": None},
    "N2KNK":  {"name": "N2KNK",      "location": "Course Sweep",     "role": "sweep",
                "lat": None, "lon": None},
    "KB0SNI": {"name": "KB0SNI",     "location": "Vehicle Support",  "role": "logistics",
                "lat": None, "lon": None},
}

ALL_CALLSIGNS = set(STATIONS.keys()) | {
    "KF0OKV", "WA0KAV", "N5LKO", "K0UNC", "KC0VDY", "KF0VVH", "KB5EIL",
    "AJ6LI", "N0WRK", "AE0VC", "KB0GYX", "N2COL", "AE0RE", "KD0NSP",
    "KF0DMD", "KF0VMF", "KE0SWC",
}

AID_STATIONS = [
    "Hawkeye TH", "Start/Finish", "Pizza", "Crossroads", "Andy's Trail",
    "Bangs Canyon", "Lunch Loops", "Kodels Canyon", "Gunny Loop",
    "Rabbit Valley", "18 Road", "Mack Ridge",
]

# ---------------------------------------------------------------------------
# Event type definitions
# ---------------------------------------------------------------------------
EVENT_TYPES = [
    "checkin", "checkout", "medical", "dnf", "sweep",
    "weather", "logistics", "comms", "sar", "unknown",
]

SEVERITY_LEVELS = ["routine", "priority", "emergency"]

# Emergency keywords trigger priority/emergency classification
EMERGENCY_KEYWORDS = [
    "emergency", "mayday", "medical", "injury", "down", "fall", "broken",
    "unconscious", "bleeding", "help", "sar", "search", "missing", "overdue",
    "lost", "unresponsive", "cardiac", "seizure",
]

PRIORITY_KEYWORDS = [
    "priority", "urgent", "dnf", "dropping", "need", "weather", "lightning",
    "wind", "storm",
]

# ---------------------------------------------------------------------------
# Frequencies reference
# ---------------------------------------------------------------------------
FREQUENCIES = {
    449.650: {"name": "WestCo Grand Mesa",  "ctcss": 151.4, "primary": True},
    447.175: {"name": "WestCo Glade Park",  "ctcss": 151.4, "primary": False},
    447.650: {"name": "WestCo Rapid Creek", "ctcss": 151.4, "primary": False},
    449.075: {"name": "WestCo Pinyon Mesa", "ctcss": 151.4, "primary": False},
    449.425: {"name": "WestCo Mesa Labs",   "ctcss": 151.4, "primary": False},
    146.520: {"name": "Simplex",            "ctcss": None,  "primary": False},
}

# ---------------------------------------------------------------------------
# rtl_fm command builder
# ---------------------------------------------------------------------------
def get_rtl_fm_command() -> list[str]:
    """Returns the rtl_fm + sox pipeline command as a list for subprocess.Popen."""
    rtl_cmd = ["rtl_fm"]

    # Remote dongle via rtl_tcp (BMAX pulling from Mac mini)
    if SDR_TCP_HOST:
        rtl_cmd += ["-d", f"rtl_tcp:{SDR_TCP_HOST}:{SDR_TCP_PORT}"]

    rtl_cmd += [
        "-f", f"{SDR_FREQUENCY_MHZ:.3f}M",
        "-M", "fm",
        "-s", str(SDR_SAMPLE_RATE),
        "-g", str(SDR_GAIN),
        "-l", str(SDR_SQUELCH),
        "-t", str(SDR_CTCSS_HZ),
        "-",
    ]
    sox_cmd = [
        "sox",
        "-t", "raw",
        "-r", str(SDR_SAMPLE_RATE),
        "-es",
        "-b", str(AUDIO_BIT_DEPTH),
        "-c", str(AUDIO_CHANNELS),
        "-",           # stdin from rtl_fm
        "-t", "wav",
        "-",           # stdout for our process
        "rate", str(AUDIO_SAMPLE_RATE),
    ]
    return rtl_cmd, sox_cmd
