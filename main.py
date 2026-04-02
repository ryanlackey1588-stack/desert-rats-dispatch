"""
main.py — Pipeline orchestrator for the radio dispatch logger.

Ties together: audio capture → transcription → event parsing → storage
Runs the Flask dashboard in a background thread.

Usage:
  python main.py                        # Live SDR mode
  python main.py --test-mode            # Test mode (WAV files)
  python main.py --test-mode --no-dash  # No dashboard (headless)
  python main.py --port 5001            # Custom port
  python main.py --log-level DEBUG      # Verbose logging
"""
import sys
import time
import signal
import logging
import threading
import argparse
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional

import config
import models
from audio_capture import get_capture
from transcriber import WhisperTranscriber
from event_parser import parse_transcription

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pipeline worker
# ---------------------------------------------------------------------------

class DispatchPipeline:
    def __init__(
        self,
        test_mode: bool = False,
        whisper_bin: Optional[str] = None,
        whisper_model: Optional[Path] = None,
        force_regex: bool = False,
    ):
        self.test_mode = test_mode
        self.force_regex = force_regex
        self._stop = threading.Event()
        self._stats = {
            "chunks_processed": 0,
            "transcriptions": 0,
            "events_stored": 0,
            "errors": 0,
            "started_at": datetime.now(timezone.utc).isoformat(),
        }

        # Validate whisper at startup (fail fast)
        self.transcriber = WhisperTranscriber(
            binary=whisper_bin or config.WHISPER_BIN,
            model=whisper_model or config.WHISPER_MODEL,
        )

    def stop(self):
        self._stop.set()

    @property
    def stats(self) -> dict:
        return dict(self._stats)

    def run(self):
        log.info(f"Pipeline starting ({'test' if self.test_mode else 'live SDR'} mode)")
        models.init_db()

        capture = get_capture(
            test_mode=self.test_mode,
            audio_dir=config.AUDIO_DIR,
        )

        try:
            for wav_path in capture.capture():
                if self._stop.is_set():
                    break
                self._process_chunk(wav_path)
        except KeyboardInterrupt:
            log.info("Pipeline interrupted by user")
        finally:
            capture.stop()
            log.info(f"Pipeline stopped. Stats: {self._stats}")

    def _process_chunk(self, wav_path: Path):
        self._stats["chunks_processed"] += 1
        log.debug(f"Processing chunk: {wav_path.name}")

        # Step 1: Transcribe
        text = self.transcriber.transcribe(wav_path)
        if not text:
            log.debug(f"Empty transcription — skipping {wav_path.name}")
            return

        self._stats["transcriptions"] += 1

        # Step 2: Parse
        event = parse_transcription(
            text,
            audio_file=str(wav_path),
            force_regex=self.force_regex,
        )

        # Step 3: Store
        try:
            event_id = models.insert_event(event)
            self._stats["events_stored"] += 1
            self._log_event(event, event_id)
        except Exception as e:
            log.error(f"Failed to store event: {e}")
            self._stats["errors"] += 1

    def _log_event(self, event, event_id: int):
        severity_icons = {
            "emergency": "🚨",
            "priority":  "⚠️ ",
            "routine":   "📻",
        }
        icon = severity_icons.get(event.severity, "  ")
        parts = [
            f"[#{event_id}]",
            icon,
            f"{event.event_type.upper():10}",
            f"{event.severity:9}",
        ]
        if event.station_from:
            parts.append(f"from={event.station_from}")
        if event.location:
            parts.append(f"@{event.location}")
        if event.bib_numbers:
            parts.append(f"bibs={event.bib_numbers}")
        parts.append(f"conf={event.confidence:.2f}")
        log.info(" ".join(parts))


# ---------------------------------------------------------------------------
# Dashboard thread
# ---------------------------------------------------------------------------

def _start_dashboard(port: int, debug: bool = False):
    """Start Flask dashboard in a daemon thread."""
    import dashboard
    thread = threading.Thread(
        target=lambda: dashboard.app.run(
            host=config.FLASK_HOST,
            port=port,
            debug=debug,
            use_reloader=False,
        ),
        daemon=True,
        name="dashboard",
    )
    thread.start()
    log.info(f"Dashboard started at http://localhost:{port}")
    return thread


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def parse_args():
    parser = argparse.ArgumentParser(
        description="Desert Rats Radio Dispatch Logger",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py --test-mode            # Dev mode with WAV files
  python main.py --test-mode --no-dash  # No dashboard (headless test)
  python main.py                        # Live SDR on 449.650 MHz
  python main.py --freq 447.175         # Different frequency
        """,
    )
    parser.add_argument(
        "--test-mode", action="store_true",
        help="Use WAV files from test_audio/ instead of live SDR",
    )
    parser.add_argument(
        "--no-dash", action="store_true",
        help="Don't start the Flask dashboard",
    )
    parser.add_argument(
        "--port", type=int, default=config.FLASK_PORT,
        help=f"Dashboard port (default: {config.FLASK_PORT})",
    )
    parser.add_argument(
        "--model", type=Path,
        help=f"Path to whisper.cpp model (default: {config.WHISPER_MODEL})",
    )
    parser.add_argument(
        "--whisper-bin", type=str,
        help=f"Path to whisper.cpp binary (default: auto-detect)",
    )
    parser.add_argument(
        "--freq", type=float, default=None,
        help=f"SDR frequency in MHz (default: {config.SDR_FREQUENCY_MHZ:.3f})",
    )
    parser.add_argument(
        "--regex-only", action="store_true",
        help="Use regex parser only (no Claude API calls)",
    )
    parser.add_argument(
        "--log-level", default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging verbosity (default: INFO)",
    )
    parser.add_argument(
        "--db", type=Path, default=None,
        help=f"SQLite database path (default: {config.DB_PATH})",
    )
    return parser.parse_args()


def setup_logging(level: str):
    logging.basicConfig(
        level=getattr(logging, level),
        format="%(asctime)s %(name)-20s %(levelname)-8s %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    # Silence noisy libraries
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def main():
    args = parse_args()
    setup_logging(args.log_level)

    # Override config if CLI args given
    if args.freq:
        config.SDR_FREQUENCY_MHZ = args.freq
        config.SDR_FREQUENCY_HZ = int(args.freq * 1_000_000)
    if args.db:
        config.DB_PATH = args.db

    # Ensure data directories exist
    config.AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)

    log.info("=" * 60)
    log.info("Desert Rats Radio Dispatch Logger")
    log.info(f"  Mode:      {'TEST (WAV playback)' if args.test_mode else 'LIVE (RTL-SDR)'}")
    if not args.test_mode:
        log.info(f"  Frequency: {config.SDR_FREQUENCY_MHZ:.3f} MHz")
    log.info(f"  DB:        {config.DB_PATH}")
    log.info(f"  Audio dir: {config.AUDIO_DIR}")
    log.info(f"  API key:   {'set' if config.OPENAI_API_KEY else 'NOT SET (regex fallback)'}")
    log.info("=" * 60)

    # Initialize database
    models.init_db(args.db)

    # Build pipeline (validates whisper before starting anything)
    try:
        pipeline = DispatchPipeline(
            test_mode=args.test_mode,
            whisper_bin=args.whisper_bin,
            whisper_model=args.model,
            force_regex=args.regex_only,
        )
    except FileNotFoundError as e:
        log.error(str(e))
        sys.exit(1)

    # Start dashboard
    if not args.no_dash:
        _start_dashboard(port=args.port)
        time.sleep(0.5)  # brief pause to let Flask bind port

    # Graceful shutdown on Ctrl-C / SIGTERM
    def _shutdown(signum, frame):
        log.info("Shutdown signal received — stopping pipeline...")
        pipeline.stop()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    # Run pipeline (blocks until stopped)
    pipeline.run()

    log.info("Goodbye.")


if __name__ == "__main__":
    main()
