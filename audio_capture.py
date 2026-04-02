"""
audio_capture.py — Audio capture with VAD (Voice Activity Detection).

Live mode:  rtl_fm subprocess → sox resampling → RMS-gate VAD → WAV chunks
Test mode:  reads WAV files from test_audio/ directory in a loop
"""
import io
import os
import sys
import time
import wave
import struct
import subprocess
import threading
import logging
from pathlib import Path
from typing import Generator, Optional, Callable
from datetime import datetime, timezone

import numpy as np

import config

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# WAV chunk helper
# ---------------------------------------------------------------------------

def frames_to_wav_bytes(frames: list[bytes], sample_rate: int = config.AUDIO_SAMPLE_RATE) -> bytes:
    """Pack raw PCM frames into an in-memory WAV file."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(config.AUDIO_CHANNELS)
        wf.setsampwidth(config.AUDIO_BIT_DEPTH // 8)
        wf.setframerate(sample_rate)
        wf.writeframes(b"".join(frames))
    return buf.getvalue()


def wav_bytes_to_file(wav_bytes: bytes, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(wav_bytes)


def rms(frame_bytes: bytes) -> float:
    """Compute RMS energy of a 16-bit PCM frame."""
    if len(frame_bytes) < 2:
        return 0.0
    samples = np.frombuffer(frame_bytes, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(samples ** 2)))


# ---------------------------------------------------------------------------
# VAD chunker
# ---------------------------------------------------------------------------

class VoiceActivityDetector:
    """
    Segments a continuous 16kHz mono PCM stream into speech chunks.
    Uses simple RMS energy gating with pre/post roll.
    """

    def __init__(
        self,
        frame_samples: int = config.VAD_FRAME_SAMPLES,
        threshold: float = config.VAD_RMS_THRESHOLD,
        pre_roll: int = config.VAD_PRE_ROLL_FRAMES,
        post_roll: int = config.VAD_POST_ROLL_FRAMES,
        min_seconds: float = config.VAD_MIN_CHUNK_SECONDS,
        max_seconds: float = config.VAD_MAX_CHUNK_SECONDS,
    ):
        self.frame_bytes = frame_samples * 2  # 16-bit = 2 bytes/sample
        self.threshold = threshold
        self.pre_roll = pre_roll
        self.post_roll = post_roll
        self.min_frames = int(min_seconds * config.AUDIO_SAMPLE_RATE / frame_samples)
        self.max_frames = int(max_seconds * config.AUDIO_SAMPLE_RATE / frame_samples)

        self._ring: list[bytes] = []       # circular pre-roll buffer
        self._speech_frames: list[bytes] = []
        self._in_speech = False
        self._silence_count = 0

    def feed(self, frame: bytes) -> Optional[bytes]:
        """
        Feed one frame of PCM audio.
        Returns WAV bytes if a complete chunk is ready, else None.
        """
        energy = rms(frame)
        is_voiced = energy > self.threshold

        if not self._in_speech:
            # Keep a rolling pre-roll buffer
            self._ring.append(frame)
            if len(self._ring) > self.pre_roll:
                self._ring.pop(0)

            if is_voiced:
                self._in_speech = True
                self._silence_count = 0
                self._speech_frames = list(self._ring)  # include pre-roll
                self._speech_frames.append(frame)
                log.debug(f"VAD: speech start (rms={energy:.0f})")
        else:
            self._speech_frames.append(frame)

            if not is_voiced:
                self._silence_count += 1
            else:
                self._silence_count = 0

            # End of utterance: enough silence or hit max length
            over_max = len(self._speech_frames) >= self.max_frames
            natural_end = (
                self._silence_count >= self.post_roll
                and len(self._speech_frames) >= self.min_frames
            )

            if natural_end or over_max:
                wav = self._flush()
                return wav

        return None

    def _flush(self) -> bytes:
        frames = self._speech_frames[:]
        duration = len(frames) * self.frame_bytes / (config.AUDIO_SAMPLE_RATE * 2)
        log.debug(f"VAD: speech end ({len(frames)} frames, {duration:.1f}s)")
        self._in_speech = False
        self._silence_count = 0
        self._speech_frames = []
        self._ring = []
        return frames_to_wav_bytes(frames)

    def flush_remaining(self) -> Optional[bytes]:
        """Force-flush any buffered speech (call at shutdown)."""
        if self._speech_frames and len(self._speech_frames) >= self.min_frames:
            return self._flush()
        return None


# ---------------------------------------------------------------------------
# Live SDR capture
# ---------------------------------------------------------------------------

class RTLSDRCapture:
    """
    Spawns rtl_fm piped through sox, reads stdout as 16kHz mono PCM,
    feeds into VAD, and yields WAV chunk file paths.
    """

    def __init__(self, audio_dir: Path = config.AUDIO_DIR):
        self.audio_dir = audio_dir
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def capture(self) -> Generator[Path, None, None]:
        """Yields Path objects pointing to saved WAV chunk files."""
        rtl_cmd, sox_cmd = config.get_rtl_fm_command()
        log.info(f"Starting RTL-SDR on {config.SDR_FREQUENCY_MHZ:.3f} MHz")
        log.debug(f"rtl_fm: {' '.join(rtl_cmd)}")
        log.debug(f"sox:    {' '.join(sox_cmd)}")

        try:
            rtl_proc = subprocess.Popen(
                rtl_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            sox_proc = subprocess.Popen(
                sox_cmd,
                stdin=rtl_proc.stdout,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            rtl_proc.stdout.close()  # allow rtl_proc to receive SIGPIPE if sox exits
        except FileNotFoundError as e:
            log.error(f"SDR command not found: {e}. Use --test-mode or install rtl-sdr.")
            return

        vad = VoiceActivityDetector()
        frame_bytes = config.VAD_FRAME_SAMPLES * 2

        try:
            # Skip WAV header bytes if sox outputs WAV container
            # We're piping raw from sox with -t wav output — skip 44-byte header
            header = sox_proc.stdout.read(44)
            if not header.startswith(b"RIFF"):
                # Not a WAV header — treat as raw PCM (shouldn't happen with sox -t wav)
                log.warning("No WAV header from sox; treating as raw PCM")

            while not self._stop.is_set():
                frame = sox_proc.stdout.read(frame_bytes)
                if not frame:
                    log.warning("sox stdout closed — SDR disconnected?")
                    break
                if len(frame) < frame_bytes:
                    continue

                wav_chunk = vad.feed(frame)
                if wav_chunk:
                    path = self._save_chunk(wav_chunk)
                    yield path

            # Flush remaining
            wav_chunk = vad.flush_remaining()
            if wav_chunk:
                yield self._save_chunk(wav_chunk)

        finally:
            rtl_proc.terminate()
            sox_proc.terminate()
            try:
                rtl_proc.wait(timeout=3)
                sox_proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                rtl_proc.kill()
                sox_proc.kill()

    def _save_chunk(self, wav_bytes: bytes) -> Path:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%f")
        path = self.audio_dir / f"chunk_{ts}.wav"
        wav_bytes_to_file(wav_bytes, path)
        log.info(f"Audio chunk saved: {path.name} ({len(wav_bytes)//1024}KB)")
        return path


# ---------------------------------------------------------------------------
# Test mode: play WAV files from test_audio/
# ---------------------------------------------------------------------------

class TestModeCapture:
    """
    Reads WAV files from the test_audio directory.
    Re-runs the VAD on each file and yields chunk paths.
    Loops through files continuously (with a pause between each).
    """

    def __init__(
        self,
        test_dir: Path = config.TEST_AUDIO_DIR,
        audio_dir: Path = config.AUDIO_DIR,
        loop: bool = True,
        interval_seconds: float = 5.0,
    ):
        self.test_dir = test_dir
        self.audio_dir = audio_dir
        self.loop = loop
        self.interval = interval_seconds
        self._stop = threading.Event()
        audio_dir.mkdir(parents=True, exist_ok=True)

    def stop(self):
        self._stop.set()

    def capture(self) -> Generator[Path, None, None]:
        wav_files = sorted(self.test_dir.glob("*.wav"))
        if not wav_files:
            log.warning(f"No WAV files in {self.test_dir} — nothing to play in test mode")
            log.warning("Add 16kHz mono WAV files to test_audio/ and restart")
            return

        log.info(f"Test mode: {len(wav_files)} WAV files in {self.test_dir}")

        while not self._stop.is_set():
            for wav_path in wav_files:
                if self._stop.is_set():
                    return
                log.info(f"Test mode: processing {wav_path.name}")
                yield from self._process_file(wav_path)
                if self._stop.wait(self.interval):
                    return
            if not self.loop:
                break

    def _process_file(self, wav_path: Path) -> Generator[Path, None, None]:
        """Read a WAV file, run it through VAD, yield chunks."""
        try:
            with wave.open(str(wav_path), "rb") as wf:
                src_rate = wf.getframerate()
                n_channels = wf.getnchannels()
                raw = wf.readframes(wf.getnframes())
        except Exception as e:
            log.error(f"Failed to read {wav_path}: {e}")
            return

        # Resample to 16kHz mono if needed
        pcm = self._normalize_audio(raw, src_rate, n_channels)

        # Feed through VAD
        vad = VoiceActivityDetector()
        frame_bytes = config.VAD_FRAME_SAMPLES * 2
        offset = 0
        while offset + frame_bytes <= len(pcm):
            frame = pcm[offset: offset + frame_bytes]
            offset += frame_bytes
            wav_chunk = vad.feed(frame)
            if wav_chunk:
                ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%f")
                out_path = self.audio_dir / f"test_{ts}_{wav_path.stem}.wav"
                wav_bytes_to_file(wav_chunk, out_path)
                log.info(f"Test chunk: {out_path.name}")
                yield out_path

        # Flush
        wav_chunk = vad.flush_remaining()
        if wav_chunk:
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%f")
            out_path = self.audio_dir / f"test_{ts}_{wav_path.stem}_tail.wav"
            wav_bytes_to_file(wav_chunk, out_path)
            log.info(f"Test chunk (tail): {out_path.name}")
            yield out_path

    @staticmethod
    def _normalize_audio(raw: bytes, src_rate: int, n_channels: int) -> bytes:
        """Convert audio to 16kHz mono 16-bit PCM using numpy."""
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)

        # Mix down to mono
        if n_channels > 1:
            samples = samples.reshape(-1, n_channels).mean(axis=1)

        # Resample if needed
        if src_rate != config.AUDIO_SAMPLE_RATE:
            try:
                from scipy.signal import resample_poly
                from math import gcd
                g = gcd(config.AUDIO_SAMPLE_RATE, src_rate)
                up = config.AUDIO_SAMPLE_RATE // g
                down = src_rate // g
                samples = resample_poly(samples, up, down).astype(np.float32)
            except ImportError:
                # Simple linear interpolation fallback
                target_len = int(len(samples) * config.AUDIO_SAMPLE_RATE / src_rate)
                indices = np.linspace(0, len(samples) - 1, target_len)
                samples = np.interp(indices, np.arange(len(samples)), samples)

        return samples.astype(np.int16).tobytes()


# ---------------------------------------------------------------------------
# Factory function
# ---------------------------------------------------------------------------

def get_capture(test_mode: bool = False, **kwargs):
    """Return the appropriate capture object based on mode."""
    if test_mode:
        return TestModeCapture(**kwargs)
    return RTLSDRCapture(**kwargs)
