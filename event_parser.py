"""
event_parser.py — Parse radio transcriptions into structured DispatchEvents.

Primary:  Claude Haiku via Anthropic API (httpx, async-capable)
Fallback: Regex-based extraction (works fully offline)
"""
import re
import json
import logging
import time
from datetime import datetime, timezone
from typing import Optional

import httpx

import config
from models import DispatchEvent

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Regex patterns for fallback parsing
# ---------------------------------------------------------------------------

# Callsign: 1–2 letters, 1 digit, 1–4 letters (e.g. K0DZ, KE0BPD, N2KNK-5)
_CALLSIGN_RE = re.compile(
    r"\b([AKNW][A-Z]?\d[A-Z]{1,4}(?:-\d{1,2})?)\b",
    re.IGNORECASE,
)

# Bib numbers: standalone 1–4 digit numbers
_BIB_RE = re.compile(r"\b(\d{1,4})\b")

# Aid station names (longest first to avoid partial matches)
_AID_STATIONS = sorted(config.AID_STATIONS, key=len, reverse=True)
_AID_RE = re.compile(
    r"\b(" + "|".join(re.escape(s) for s in _AID_STATIONS) + r")\b",
    re.IGNORECASE,
)

# Event type keyword maps
_TYPE_KEYWORDS: dict[str, list[str]] = {
    "medical":   ["medical", "injury", "down", "fall", "fallen", "broken", "unconscious",
                   "bleeding", "help", "mayday", "emergency", "cardiac", "seizure", "unresponsive"],
    "sar":       ["search", "missing", "overdue", "lost", "find", "locate"],
    "dnf":       ["dnf", "did not finish", "dropping", "withdrawal", "drop bag"],
    "checkin":   ["check in", "checking in", "arrived", "at the", "we have", "station with"],
    "checkout":  ["departed", "leaving", "check out", "heading out", "on the move"],
    "sweep":     ["sweep", "tail end", "charlie", "all runners", "clear of"],
    "weather":   ["weather", "wind", "rain", "lightning", "thunder", "temperature", "storm", "cold"],
    "logistics": ["supply", "supplies", "need", "water", "food", "vehicle", "ice", "bags"],
    "comms":     ["radio check", "comms check", "how copy", "loud and clear", "signal", "copy"],
}

_SEVERITY_EMERGENCY = set(config.EMERGENCY_KEYWORDS)
_SEVERITY_PRIORITY = set(config.PRIORITY_KEYWORDS)


# ---------------------------------------------------------------------------
# Regex-based fallback parser
# ---------------------------------------------------------------------------

def _regex_parse(text: str, audio_file: Optional[str] = None) -> DispatchEvent:
    lower = text.lower()

    # Callsigns
    callsigns = [m.upper() for m in _CALLSIGN_RE.findall(text)]
    # Filter to known callsigns if possible
    known = [c for c in callsigns if c in config.ALL_CALLSIGNS]
    callsigns_used = known if known else callsigns

    station_from = callsigns_used[0] if callsigns_used else None
    station_to = callsigns_used[1] if len(callsigns_used) > 1 else "net"

    # Location
    loc_match = _AID_RE.search(text)
    location = loc_match.group(1).title() if loc_match else None

    # Bib numbers (exclude years and large numbers)
    bibs = [int(m) for m in _BIB_RE.findall(text) if 1 <= int(m) <= 9999]

    # Event type
    event_type = "unknown"
    for etype, keywords in _TYPE_KEYWORDS.items():
        if any(kw in lower for kw in keywords):
            event_type = etype
            break

    # Severity
    severity = "routine"
    if any(kw in lower for kw in _SEVERITY_EMERGENCY):
        severity = "emergency"
    elif any(kw in lower for kw in _SEVERITY_PRIORITY):
        severity = "priority"

    # Upgrade severity for certain event types
    if event_type == "medical":
        severity = "emergency"
    elif event_type in ("sar", "dnf") and severity == "routine":
        severity = "priority"

    return DispatchEvent(
        event_type=event_type,
        severity=severity,
        station_from=station_from,
        station_to=station_to,
        location=location,
        bib_numbers=bibs,
        runner_count=len(bibs) if bibs else None,
        raw_transcription=text,
        parsed_notes=f"[regex] {event_type.upper()} — {text[:100]}",
        audio_file=audio_file,
        confidence=0.4,
        source="whisper",
    )


# ---------------------------------------------------------------------------
# Claude Haiku parser
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = f"""You are a radio dispatch log parser for an amateur radio emergency communications team (MCARES) supporting the Desert Rats ultramarathon in Fruita, Colorado.

Your job: parse raw radio transcription text and extract structured dispatch events in JSON format.

Known callsigns: {', '.join(sorted(config.ALL_CALLSIGNS))}

Known aid stations: {', '.join(config.AID_STATIONS)}

Event types: {', '.join(config.EVENT_TYPES)}

Severity levels: routine, priority, emergency

Rules:
- medical/SAR events are always "emergency" severity
- DNF events are "priority" severity
- weather/logistics/comms are "routine" unless there is urgency
- bib_numbers is a list of integers (runner bib numbers, not callsign digits)
- runner_count is the number of runners mentioned at an aid station (may differ from bib_numbers length)
- station_from is the transmitting callsign, station_to is the receiving callsign (often "net" for net control)
- If a field cannot be determined, use null
- confidence is your certainty 0.0–1.0 that the transcription contains real radio traffic (low for noise/silence)

Return ONLY valid JSON, no explanation:
{{
  "event_type": "<type>",
  "severity": "<level>",
  "station_from": "<callsign or null>",
  "station_to": "<callsign or 'net' or null>",
  "location": "<aid station name or null>",
  "bib_numbers": [<integers>],
  "runner_count": <integer or null>,
  "parsed_notes": "<brief human-readable summary>",
  "confidence": <0.0-1.0>
}}"""


def _openai_parse(text: str, audio_file: Optional[str] = None) -> DispatchEvent:
    """Call OpenAI gpt-4o-mini to parse the transcription."""
    if not config.OPENAI_API_KEY:
        raise ValueError("OPENAI_API_KEY not set")

    payload = {
        "model": config.OPENAI_PARSE_MODEL,
        "max_tokens": 512,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user",   "content": f"Parse this radio transcription:\n\n{text}"},
        ],
    }

    t0 = time.monotonic()
    with httpx.Client(timeout=15.0) as client:
        resp = client.post(
            "https://api.openai.com/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {config.OPENAI_API_KEY}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
    elapsed_ms = int((time.monotonic() - t0) * 1000)

    if resp.status_code != 200:
        raise RuntimeError(f"OpenAI API error {resp.status_code}: {resp.text[:200]}")

    content = resp.json()["choices"][0]["message"]["content"].strip()
    log.debug(f"OpenAI parse ({elapsed_ms}ms): {content[:200]}")

    if content.startswith("```"):
        content = re.sub(r"^```\w*\n?", "", content)
        content = re.sub(r"\n?```$", "", content)
        content = content.strip()

    parsed = json.loads(content)

    return DispatchEvent(
        event_type=parsed.get("event_type", "unknown"),
        severity=parsed.get("severity", "routine"),
        station_from=parsed.get("station_from"),
        station_to=parsed.get("station_to"),
        location=parsed.get("location"),
        bib_numbers=parsed.get("bib_numbers") or [],
        runner_count=parsed.get("runner_count"),
        raw_transcription=text,
        parsed_notes=parsed.get("parsed_notes"),
        audio_file=audio_file,
        confidence=float(parsed.get("confidence", 0.8)),
        source="whisper",
    )


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def parse_transcription(
    text: str,
    audio_file: Optional[str] = None,
    force_regex: bool = False,
) -> DispatchEvent:
    """
    Parse a radio transcription into a DispatchEvent.
    Tries Claude Haiku first; falls back to regex on any error.
    """
    if not text or not text.strip():
        return DispatchEvent(
            event_type="unknown",
            severity="routine",
            raw_transcription=text or "",
            parsed_notes="[empty transcription]",
            audio_file=audio_file,
            confidence=0.0,
        )

    if force_regex or not config.OPENAI_API_KEY:
        log.debug("Using regex parser (no API key or force_regex)")
        return _regex_parse(text, audio_file)

    try:
        event = _openai_parse(text, audio_file)
        log.info(
            f"Parsed ({event.event_type}/{event.severity}): "
            f"from={event.station_from} loc={event.location} bibs={event.bib_numbers}"
        )
        return event
    except httpx.TimeoutException:
        log.warning("OpenAI parse API timeout — falling back to regex")
        return _regex_parse(text, audio_file)
    except (httpx.RequestError, RuntimeError) as e:
        log.warning(f"OpenAI parse API error ({e}) — falling back to regex")
        return _regex_parse(text, audio_file)
    except (json.JSONDecodeError, KeyError) as e:
        log.warning(f"OpenAI parse JSON error ({e}) — falling back to regex")
        return _regex_parse(text, audio_file)
