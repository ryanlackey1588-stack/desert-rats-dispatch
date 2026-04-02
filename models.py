"""
models.py — SQLite schema and lightweight data-access helpers.
No ORM dependency — just sqlite3 + dataclasses.
"""
import sqlite3
import json
import time
from datetime import datetime, timezone
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Optional

import config


# ---------------------------------------------------------------------------
# Dataclasses (in-memory representation)
# ---------------------------------------------------------------------------

@dataclass
class DispatchEvent:
    event_type: str                         # checkin, medical, dnf, etc.
    raw_transcription: str                  # verbatim whisper output
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    severity: str = "routine"               # routine, priority, emergency
    station_from: Optional[str] = None      # callsign
    station_to: Optional[str] = None        # callsign or "net"
    location: Optional[str] = None          # aid station name
    bib_numbers: list = field(default_factory=list)
    runner_count: Optional[int] = None
    parsed_notes: Optional[str] = None
    frequency_mhz: float = config.SDR_FREQUENCY_MHZ
    audio_file: Optional[str] = None
    confidence: float = 0.0
    source: str = "whisper"                 # whisper or manual
    id: Optional[int] = None


@dataclass
class TranscriptionLog:
    audio_file: str
    raw_text: str
    duration_seconds: float
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    whisper_duration_ms: Optional[int] = None
    id: Optional[int] = None


@dataclass
class StationLog:
    callsign: str
    last_seen: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    last_location: Optional[str] = None
    signal_count: int = 1
    id: Optional[int] = None


# ---------------------------------------------------------------------------
# Database management
# ---------------------------------------------------------------------------

def get_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    path = db_path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(db_path: Optional[Path] = None) -> None:
    """Create tables if they don't exist."""
    conn = get_connection(db_path)
    with conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS events (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp        TEXT NOT NULL,
                event_type       TEXT NOT NULL,
                severity         TEXT NOT NULL DEFAULT 'routine',
                station_from     TEXT,
                station_to       TEXT,
                location         TEXT,
                bib_numbers      TEXT DEFAULT '[]',
                runner_count     INTEGER,
                raw_transcription TEXT NOT NULL,
                parsed_notes     TEXT,
                frequency_mhz    REAL,
                audio_file       TEXT,
                confidence       REAL DEFAULT 0.0,
                source           TEXT DEFAULT 'whisper',
                created_at       TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS transcriptions (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp           TEXT NOT NULL,
                audio_file          TEXT NOT NULL,
                raw_text            TEXT NOT NULL,
                duration_seconds    REAL,
                whisper_duration_ms INTEGER,
                created_at          TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS station_log (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                callsign       TEXT UNIQUE NOT NULL,
                last_seen      TEXT NOT NULL,
                last_location  TEXT,
                signal_count   INTEGER DEFAULT 1,
                updated_at     TEXT DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_events_timestamp   ON events(timestamp);
            CREATE INDEX IF NOT EXISTS idx_events_type        ON events(event_type);
            CREATE INDEX IF NOT EXISTS idx_events_severity    ON events(severity);
            CREATE INDEX IF NOT EXISTS idx_events_station     ON events(station_from);
            CREATE INDEX IF NOT EXISTS idx_transcriptions_ts  ON transcriptions(timestamp);
        """)
    conn.close()


# ---------------------------------------------------------------------------
# Event CRUD
# ---------------------------------------------------------------------------

def insert_event(event: DispatchEvent, db_path: Optional[Path] = None) -> int:
    conn = get_connection(db_path)
    with conn:
        cur = conn.execute("""
            INSERT INTO events (
                timestamp, event_type, severity, station_from, station_to,
                location, bib_numbers, runner_count, raw_transcription,
                parsed_notes, frequency_mhz, audio_file, confidence, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            event.timestamp, event.event_type, event.severity,
            event.station_from, event.station_to, event.location,
            json.dumps(event.bib_numbers), event.runner_count,
            event.raw_transcription, event.parsed_notes,
            event.frequency_mhz, event.audio_file,
            event.confidence, event.source,
        ))
        event_id = cur.lastrowid
    conn.close()

    # Update station log
    if event.station_from:
        _upsert_station(event.station_from, event.timestamp, event.location, db_path)

    return event_id


def get_events(
    limit: int = 100,
    offset: int = 0,
    event_type: Optional[str] = None,
    severity: Optional[str] = None,
    station: Optional[str] = None,
    since: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> list[dict]:
    conn = get_connection(db_path)
    query = "SELECT * FROM events WHERE 1=1"
    params: list = []

    if event_type:
        query += " AND event_type = ?"
        params.append(event_type)
    if severity:
        query += " AND severity = ?"
        params.append(severity)
    if station:
        query += " AND (station_from = ? OR station_to = ?)"
        params.extend([station, station])
    if since:
        query += " AND timestamp >= ?"
        params.append(since)

    query += " ORDER BY timestamp DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])

    rows = conn.execute(query, params).fetchall()
    conn.close()
    result = []
    for row in rows:
        d = dict(row)
        d["bib_numbers"] = json.loads(d.get("bib_numbers") or "[]")
        result.append(d)
    return result


def get_event_counts(db_path: Optional[Path] = None) -> dict:
    conn = get_connection(db_path)
    counts = {}
    for row in conn.execute(
        "SELECT event_type, COUNT(*) as cnt FROM events GROUP BY event_type"
    ):
        counts[row["event_type"]] = row["cnt"]
    emergency_count = conn.execute(
        "SELECT COUNT(*) FROM events WHERE severity = 'emergency'"
    ).fetchone()[0]
    counts["_emergency"] = emergency_count
    counts["_total"] = sum(v for k, v in counts.items() if not k.startswith("_"))
    conn.close()
    return counts


def get_recent_events(minutes: int = 60, db_path: Optional[Path] = None) -> list[dict]:
    since = datetime.fromtimestamp(time.time() - minutes * 60, tz=timezone.utc).isoformat()
    return get_events(limit=200, since=since, db_path=db_path)


# ---------------------------------------------------------------------------
# Transcription log
# ---------------------------------------------------------------------------

def insert_transcription(t: TranscriptionLog, db_path: Optional[Path] = None) -> int:
    conn = get_connection(db_path)
    with conn:
        cur = conn.execute("""
            INSERT INTO transcriptions (timestamp, audio_file, raw_text, duration_seconds, whisper_duration_ms)
            VALUES (?, ?, ?, ?, ?)
        """, (t.timestamp, t.audio_file, t.raw_text, t.duration_seconds, t.whisper_duration_ms))
        row_id = cur.lastrowid
    conn.close()
    return row_id


# ---------------------------------------------------------------------------
# Station log
# ---------------------------------------------------------------------------

def _upsert_station(
    callsign: str,
    last_seen: str,
    location: Optional[str],
    db_path: Optional[Path] = None,
) -> None:
    conn = get_connection(db_path)
    with conn:
        conn.execute("""
            INSERT INTO station_log (callsign, last_seen, last_location, signal_count)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(callsign) DO UPDATE SET
                last_seen     = excluded.last_seen,
                last_location = COALESCE(excluded.last_location, last_location),
                signal_count  = signal_count + 1,
                updated_at    = datetime('now')
        """, (callsign, last_seen, location))
    conn.close()


def get_stations(db_path: Optional[Path] = None) -> list[dict]:
    conn = get_connection(db_path)
    rows = conn.execute("SELECT * FROM station_log ORDER BY last_seen DESC").fetchall()
    conn.close()
    return [dict(row) for row in rows]
