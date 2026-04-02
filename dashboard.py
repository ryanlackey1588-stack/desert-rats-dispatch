"""
dashboard.py — Flask dispatch console with REST API and SSE event stream.

Serves the single-page dispatch dashboard and provides:
  GET  /                    → index.html
  GET  /api/events          → recent events (filterable)
  POST /api/events          → manual event entry
  GET  /api/events/<id>     → single event
  GET  /api/stats           → counts by type/severity
  GET  /api/stations        → station log
  GET  /api/stream          → Server-Sent Events (live feed)
  GET  /api/health          → health check
"""
import json
import time
import queue
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from flask import Flask, jsonify, request, render_template, Response, stream_with_context

import config
import models
from models import DispatchEvent

log = logging.getLogger(__name__)

# SSE subscriber queues
_sse_subscribers: list[queue.Queue] = []


def _broadcast(data: dict):
    """Push an event to all active SSE subscribers."""
    dead = []
    for q in _sse_subscribers:
        try:
            q.put_nowait(data)
        except queue.Full:
            dead.append(q)
    for q in dead:
        _sse_subscribers.remove(q)


# Monkey-patch models.insert_event to also broadcast over SSE
_orig_insert_event = models.insert_event


def _patched_insert_event(event: DispatchEvent, db_path=None) -> int:
    event_id = _orig_insert_event(event, db_path)
    event.id = event_id
    _broadcast({
        "type": "event",
        "data": {
            "id": event_id,
            "timestamp": event.timestamp,
            "event_type": event.event_type,
            "severity": event.severity,
            "station_from": event.station_from,
            "station_to": event.station_to,
            "location": event.location,
            "bib_numbers": event.bib_numbers,
            "runner_count": event.runner_count,
            "parsed_notes": event.parsed_notes,
            "raw_transcription": event.raw_transcription,
            "frequency_mhz": event.frequency_mhz,
            "confidence": event.confidence,
            "source": event.source,
        },
    })
    return event_id


models.insert_event = _patched_insert_event


# ---------------------------------------------------------------------------
# Flask app
# ---------------------------------------------------------------------------

app = Flask(
    __name__,
    template_folder=str(Path(__file__).parent / "templates"),
    static_folder=str(Path(__file__).parent / "static"),
)
app.secret_key = config.FLASK_SECRET_KEY


@app.route("/")
def index():
    return render_template("index.html",
                           frequency=config.SDR_FREQUENCY_MHZ,
                           version="1.0")


# ---------------------------------------------------------------------------
# Events API
# ---------------------------------------------------------------------------

@app.route("/api/events", methods=["GET"])
def get_events():
    limit = min(int(request.args.get("limit", 100)), 500)
    offset = int(request.args.get("offset", 0))
    event_type = request.args.get("type")
    severity = request.args.get("severity")
    station = request.args.get("station")
    since = request.args.get("since")
    minutes = request.args.get("minutes")

    if minutes:
        from datetime import timedelta
        since = (datetime.now(timezone.utc) -
                 timedelta(minutes=int(minutes))).isoformat()

    events = models.get_events(
        limit=limit,
        offset=offset,
        event_type=event_type,
        severity=severity,
        station=station,
        since=since,
    )
    return jsonify({"events": events, "count": len(events)})


@app.route("/api/events/<int:event_id>", methods=["GET"])
def get_event(event_id: int):
    conn = models.get_connection()
    row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    conn.close()
    if not row:
        return jsonify({"error": "not found"}), 404
    d = dict(row)
    d["bib_numbers"] = json.loads(d.get("bib_numbers") or "[]")
    return jsonify(d)


@app.route("/api/events", methods=["POST"])
def post_event():
    """Manual event entry from the dashboard UI."""
    data = request.get_json(force=True)
    if not data:
        return jsonify({"error": "No JSON body"}), 400

    required = ("event_type", "raw_transcription")
    missing = [f for f in required if not data.get(f)]
    if missing:
        return jsonify({"error": f"Missing fields: {missing}"}), 400

    event = DispatchEvent(
        event_type=data.get("event_type", "unknown"),
        severity=data.get("severity", "routine"),
        station_from=data.get("station_from"),
        station_to=data.get("station_to"),
        location=data.get("location"),
        bib_numbers=data.get("bib_numbers", []),
        runner_count=data.get("runner_count"),
        raw_transcription=data["raw_transcription"],
        parsed_notes=data.get("parsed_notes"),
        frequency_mhz=float(data.get("frequency_mhz", config.SDR_FREQUENCY_MHZ)),
        confidence=float(data.get("confidence", 1.0)),
        source="manual",
    )
    event_id = models.insert_event(event)
    return jsonify({"id": event_id, "status": "ok"}), 201


# ---------------------------------------------------------------------------
# Stats / stations
# ---------------------------------------------------------------------------

@app.route("/api/stats", methods=["GET"])
def get_stats():
    counts = models.get_event_counts()
    conn = models.get_connection()
    latest = conn.execute(
        "SELECT timestamp FROM events ORDER BY timestamp DESC LIMIT 1"
    ).fetchone()
    conn.close()
    return jsonify({
        "counts": counts,
        "frequency_mhz": config.SDR_FREQUENCY_MHZ,
        "latest_event": latest[0] if latest else None,
    })


@app.route("/api/stations", methods=["GET"])
def get_stations():
    stations = models.get_stations()
    # Merge with static station registry
    registry = config.STATIONS
    result = []
    seen = set()
    for s in stations:
        cs = s["callsign"]
        seen.add(cs)
        info = registry.get(cs, {})
        result.append({**s, **{
            "name": info.get("name", cs),
            "role": info.get("role", "unknown"),
            "static_location": info.get("location"),
            "lat": info.get("lat"),
            "lon": info.get("lon"),
        }})
    # Add registered stations not yet heard
    for cs, info in registry.items():
        if cs not in seen:
            result.append({
                "callsign": cs,
                "name": info.get("name", cs),
                "role": info.get("role", "unknown"),
                "static_location": info.get("location"),
                "lat": info.get("lat"),
                "lon": info.get("lon"),
                "last_seen": None,
                "signal_count": 0,
            })
    return jsonify({"stations": result})


# ---------------------------------------------------------------------------
# Server-Sent Events
# ---------------------------------------------------------------------------

@app.route("/api/stream")
def sse_stream():
    """Real-time event stream using Server-Sent Events."""
    q: queue.Queue = queue.Queue(maxsize=50)
    _sse_subscribers.append(q)

    def generate():
        try:
            # Send a heartbeat immediately
            yield "data: {\"type\":\"connected\"}\n\n"
            while True:
                try:
                    msg = q.get(timeout=15)
                    yield f"data: {json.dumps(msg)}\n\n"
                except queue.Empty:
                    # Keep-alive comment
                    yield ": heartbeat\n\n"
        except GeneratorExit:
            pass
        finally:
            if q in _sse_subscribers:
                _sse_subscribers.remove(q)

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------

@app.route("/api/health")
def health():
    conn = models.get_connection()
    event_count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    conn.close()
    return jsonify({
        "status": "ok",
        "event_count": event_count,
        "frequency_mhz": config.SDR_FREQUENCY_MHZ,
        "db": str(config.DB_PATH),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })


# ---------------------------------------------------------------------------
# Config reference
# ---------------------------------------------------------------------------

@app.route("/api/config")
def get_config():
    return jsonify({
        "stations": config.STATIONS,
        "event_types": config.EVENT_TYPES,
        "severity_levels": config.SEVERITY_LEVELS,
        "frequencies": {str(k): v for k, v in config.FREQUENCIES.items()},
        "aid_stations": config.AID_STATIONS,
        "primary_frequency_mhz": config.SDR_FREQUENCY_MHZ,
    })


# ---------------------------------------------------------------------------
# Dev server entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    port = int(sys.argv[1]) if len(sys.argv) > 1 else config.FLASK_PORT
    models.init_db()
    log.info(f"Dashboard on http://localhost:{port}")
    app.run(host=config.FLASK_HOST, port=port, debug=True)
