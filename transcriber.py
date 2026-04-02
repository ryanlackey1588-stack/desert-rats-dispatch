"""
transcriber.py — Audio transcription with OpenAI Whisper API primary,
local whisper.cpp fallback when offline.

Priority order:
  1. OpenAI Whisper API  (cloud, fast, accurate — requires OPENAI_API_KEY + internet)
  2. Local whisper.cpp   (offline fallback — requires bootstrap.sh to have run)
"""
import time
import logging
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

import httpx

import config

log = logging.getLogger(__name__)

WHISPER_TIMEOUT   = 60      # seconds — local whisper.cpp max wait
OPENAI_TIMEOUT    = 20      # seconds — OpenAI API call timeout
OPENAI_MAX_BYTES  = 25 * 1024 * 1024  # 25 MB — OpenAI Whisper file size limit


# ---------------------------------------------------------------------------
# OpenAI Whisper API
# ---------------------------------------------------------------------------

def _transcribe_openai(wav_path: Path) -> Optional[str]:
    """
    POST the WAV file to OpenAI's whisper-1 endpoint.
    Returns transcription text, or None on any error.
    """
    if not config.OPENAI_API_KEY:
        return None

    size = wav_path.stat().st_size
    if size > OPENAI_MAX_BYTES:
        log.warning(f"WAV too large for OpenAI ({size//1024}KB > 25MB) — using local whisper")
        return None

    t0 = time.monotonic()
    try:
        with open(wav_path, "rb") as f:
            wav_bytes = f.read()

        with httpx.Client(timeout=OPENAI_TIMEOUT) as client:
            resp = client.post(
                "https://api.openai.com/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
                files={"file": (wav_path.name, wav_bytes, "audio/wav")},
                data={
                    "model": config.OPENAI_WHISPER_MODEL,
                    "language": config.WHISPER_LANGUAGE,
                    "response_format": "text",
                },
            )

        elapsed_ms = int((time.monotonic() - t0) * 1000)

        if resp.status_code != 200:
            log.warning(f"OpenAI Whisper API {resp.status_code}: {resp.text[:120]} — falling back")
            return None

        text = resp.text.strip()
        if text:
            log.info(f"OpenAI transcribed in {elapsed_ms}ms: {text[:80]}{'...' if len(text) > 80 else ''}")
        return text or None

    except httpx.TimeoutException:
        log.warning("OpenAI Whisper API timeout — falling back to local whisper")
        return None
    except httpx.RequestError as e:
        log.warning(f"OpenAI Whisper API unreachable ({e}) — falling back to local whisper")
        return None


# ---------------------------------------------------------------------------
# Local whisper.cpp CLI
# ---------------------------------------------------------------------------

class WhisperTranscriber:
    def __init__(
        self,
        binary: Optional[str] = None,
        model: Optional[Path] = None,
        threads: int = config.WHISPER_THREADS,
    ):
        self.binary = binary or config.WHISPER_BIN
        self.model = model or config.WHISPER_MODEL
        self.threads = threads
        self._available: Optional[bool] = None  # cached availability check

    def available(self) -> bool:
        if self._available is None:
            self._available = (
                Path(self.binary).is_file() and self.model.is_file()
            )
            if not self._available:
                log.warning(
                    f"Local whisper.cpp not ready "
                    f"(bin={Path(self.binary).exists()}, model={self.model.exists()}). "
                    f"Run bootstrap.sh to build it."
                )
        return self._available

    def transcribe(self, wav_path: Path) -> Optional[str]:
        if not self.available():
            return None
        if not wav_path.is_file():
            log.error(f"WAV not found: {wav_path}")
            return None

        t0 = time.monotonic()
        cmd = [
            self.binary,
            "-m", str(self.model),
            "-f", str(wav_path),
            "--language", config.WHISPER_LANGUAGE,
            "--no-timestamps",
            "--threads", str(self.threads),
            "--print-progress", "0",
        ]

        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=WHISPER_TIMEOUT
            )
        except subprocess.TimeoutExpired:
            log.error(f"Local whisper timed out on {wav_path.name}")
            return None
        except FileNotFoundError:
            log.error(f"whisper binary not executable: {self.binary}")
            self._available = False
            return None

        elapsed_ms = int((time.monotonic() - t0) * 1000)

        if result.returncode != 0:
            log.warning(f"whisper exit {result.returncode}: {result.stderr[:120]}")
            return None

        text = _clean_whisper_output(result.stdout)
        if text:
            log.info(f"Local whisper in {elapsed_ms}ms: {text[:80]}{'...' if len(text) > 80 else ''}")
        return text or None


def _clean_whisper_output(raw: str) -> str:
    lines = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith(("whisper_", "system_info", "main:")):
            continue
        if line.startswith("[") and "-->" in line:
            bracket_end = line.find("]")
            if bracket_end != -1:
                line = line[bracket_end + 1:].strip()
        if line:
            lines.append(line)
    return " ".join(lines).strip()


# ---------------------------------------------------------------------------
# Unified transcribe function — OpenAI first, local fallback
# ---------------------------------------------------------------------------

_local: Optional[WhisperTranscriber] = None


def _get_local() -> WhisperTranscriber:
    global _local
    if _local is None:
        _local = WhisperTranscriber()
    return _local


def transcribe_file(
    wav_path: Path,
    force_local: bool = False,
) -> Optional[str]:
    """
    Transcribe a WAV file.
    Tries OpenAI Whisper API first (if key is set and not force_local),
    falls back to local whisper.cpp.
    Returns text or None if both fail.
    """
    if not force_local and config.OPENAI_API_KEY:
        text = _transcribe_openai(wav_path)
        if text is not None:
            return text
        log.info("Falling back to local whisper.cpp")

    return _get_local().transcribe(wav_path)


def get_transcriber() -> WhisperTranscriber:
    """Return local whisper.cpp instance (for direct access if needed)."""
    return _get_local()
