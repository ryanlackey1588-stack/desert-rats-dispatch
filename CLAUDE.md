# Desert Rats Radio Dispatch Logger — Claude Code Context

> **IMPORTANT FOR ALL FUTURE CLAUDE SESSIONS:**
> This file is the single source of truth for this project. After making any changes —
> code, config, credentials, services, network settings — update the relevant section
> of this file before ending the session. Keep it current so the next Claude session
> starts with complete, accurate context.

---

## What This Is
AI-assisted amateur radio dispatch logger for MCARES (Mesa County Amateur Radio Emergency Services)
during the UTMB Desert Rats ultramarathon (Fruita, CO, April 10–12, 2026).

**Full pipeline:**
```
RTL-SDR V3 (USB) → rtl_fm (449.650 MHz, NFM, CTCSS 151.4Hz)
  → sox (resample 12kHz→16kHz)
  → VAD (RMS energy gating, Python)
  → OpenAI Whisper API (cloud) OR local whisper.cpp (offline fallback)
  → OpenAI GPT-4o-mini (cloud) OR regex parser (offline fallback)
  → SQLite (/var/lib/dispatch/events.db)
  → Flask dashboard (port 5001)
```

---

## Deployment Target — BMAX B2 Mini-PC

| Component | Details |
|-----------|---------|
| **Machine** | BMAX B2 mini-PC |
| **CPU** | Intel Celeron N3450 (Apollo Lake, x86_64, 4 cores) |
| **RAM** | 7.6 GB |
| **SSD** | 128 GB SATA M.2 2242 |
| **OS** | Debian 13 "Trixie" (kernel 6.12.74) |
| **SDR** | RTL-SDR V3 (RTL2838UHIDIR, Realtek R820T tuner) — USB port |
| **Network** | Ethernet to AREDN mesh node |

---

## Network / Access

| | Value |
|---|---|
| **AREDN IP (static)** | `10.170.160.99` |
| **AREDN hostname** | `racecommand-ai-trans.local.mesh` |
| **SSH user** | `aredn` |
| **SSH password** | `Rad10active` |
| **Dashboard URL** | `http://10.170.160.99:5001` |
| **App directory** | `/opt/dispatch/` |
| **Data directory** | `/var/lib/dispatch/` |
| **DB path** | `/var/lib/dispatch/events.db` |
| **Audio chunks** | `/var/lib/dispatch/audio/` |

**SSH access:**
```bash
ssh aredn@10.170.160.99
# password: Rad10active
# sudo: passwordless (aredn has NOPASSWD in /etc/sudoers.d/aredn-nopasswd)
```

**Note:** AREDN mesh does NOT have internet access. OpenAI API calls will fail silently
and the pipeline automatically falls back to local whisper.cpp + regex parsing.
This is expected and correct behavior for field operations.

---

## Related Machines on AREDN Mesh

| Host | IP | Role |
|------|----|------|
| `racecommand.local.mesh` | `10.170.160.98` | Raspberry Pi 5 — race map dashboard |
| `racecommand-ai-trans.local.mesh` | `10.170.160.99` | **This machine** — radio dispatch logger |
| Mac mini | `10.170.160.102` | Dev machine |
| AREDN router/gateway | `10.170.160.97` | Mesh node |

---

## Application Structure

```
dispatch/
├── CLAUDE.md           ← This file
├── BMAX_CLAUDE.md      ← Extended hardware/network context (also lives at /opt/dispatch/ on BMAX)
├── config.py           ← All config; reads /opt/dispatch/.env
├── models.py           ← SQLite schema + CRUD
├── audio_capture.py    ← RTL-SDR subprocess + RMS-gate VAD
├── transcriber.py      ← OpenAI Whisper API → local whisper.cpp fallback + noise filter
├── event_parser.py     ← OpenAI GPT-4o-mini → regex fallback
├── main.py             ← Pipeline orchestrator
├── dashboard.py        ← Flask REST API + SSE live stream
├── templates/
│   └── index.html      ← Single-page dispatch console
├── static/
│   ├── dashboard.js    ← SSE client, filters, CSV export
│   └── style.css       ← Dark tactical theme
├── setup_bmax.sh       ← One-shot post-install script for BMAX B2 (Debian)
├── bootstrap.sh        ← Dev setup (macOS or Linux)
├── start_rtl_tcp.sh    ← rtl_tcp server script (Mac mini → BMAX over TCP)
└── test_audio/         ← WAV files for --test-mode development
```

**Not in repo (generated/runtime):**
```
venv/               ← Python 3.13 virtualenv (created by bootstrap.sh / setup_bmax.sh)
whisper.cpp/        ← Built from source
models/             ← ggml-base.en.bin (148MB, downloaded by setup_bmax.sh)
data/               ← SQLite DB + audio chunks
.env                ← Secrets (chmod 600)
```

---

## Environment Variables (`.env` on BMAX at `/opt/dispatch/.env`)

| Variable | Value | Notes |
|----------|-------|-------|
| `OPENAI_API_KEY` | `sk-proj-...` | Also set in systemd unit `Environment=` |
| `SDR_TCP_HOST` | *(empty)* | Empty = use local USB dongle |
| `SDR_TCP_PORT` | `1234` | Only used if SDR_TCP_HOST is set |
| `SDR_FREQUENCY` | `449650000` | 449.650 MHz primary |
| `SDR_GAIN` | `40` | RTL-SDR gain (0-49 dB) |
| `DISPATCH_DB_PATH` | `/var/lib/dispatch/events.db` | SQLite database |
| `DISPATCH_AUDIO_DIR` | `/var/lib/dispatch/audio` | WAV chunk storage |
| `FLASK_HOST` | `0.0.0.0` | Listen on all interfaces |
| `FLASK_PORT` | `5001` | Dashboard port |

---

## Services (on BMAX)

```bash
sudo systemctl status dispatch      # Main pipeline + dashboard
sudo systemctl restart dispatch     # Restart after code changes
sudo journalctl -u dispatch -f      # Live logs
sudo journalctl -u dispatch -n 50   # Last 50 log lines
```

**Service file:** `/etc/systemd/system/dispatch.service`
**Runs as:** `dispatch` user (system account, no login shell)
**Auto-starts:** yes (enabled in systemd)

---

## Radio Configuration

| Setting | Value |
|---------|-------|
| Primary frequency | 449.650 MHz (WestCo Grand Mesa repeater output) |
| Mode | NFM (narrow FM) |
| CTCSS | 151.4 Hz |
| SDR gain | 40 dB |
| rtl_fm squelch | 40 (tune higher to reject more noise) |
| Sample rate | 12000 Hz (rtl_fm) → 16000 Hz (sox resample) |
| VAD RMS threshold | 800 (tune higher to reject noise) |

**Noise rejection — three layers:**
1. `SDR_SQUELCH = 40` in `config.py` — hardware-level rtl_fm squelch
2. `VAD_RMS_THRESHOLD = 800` in `config.py` — Python RMS energy gate
3. `_is_noise_only()` in `transcriber.py` — drops whisper annotations like `(machine whirring)`

**To change frequency:**
```bash
sudo sed -i 's/SDR_FREQUENCY=.*/SDR_FREQUENCY=449075000/' /opt/dispatch/.env
sudo systemctl restart dispatch
```

---

## API Endpoints

| Route | Method | Purpose |
|-------|--------|---------|
| `/api/events` | GET | Events (params: type, severity, station, minutes, limit) |
| `/api/events` | POST | Manual event entry |
| `/api/events/<id>` | GET | Single event detail |
| `/api/stats` | GET | Event counts by type/severity |
| `/api/stations` | GET | Station log (heard callsigns) |
| `/api/stream` | GET | SSE live event stream |
| `/api/config` | GET | Frequency/station reference data |
| `/api/health` | GET | Health check + event count |

---

## Whisper Performance on This Hardware

Local whisper.cpp (base.en) on Celeron N3450:
- **~44 seconds** per audio chunk (4 threads)
- This is slow but acceptable — radio transmissions are infrequent
- OpenAI Whisper API (~1-2s) is used when internet is available
- On AREDN mesh (no internet): falls back to local automatically

To improve local speed: switch to `ggml-tiny.en.bin` (~75MB, ~2x faster):
```bash
curl -L -o /opt/dispatch/models/ggml-tiny.en.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-tiny.en.bin
sudo sed -i 's/ggml-base.en.bin/ggml-tiny.en.bin/' /opt/dispatch/.env
sudo systemctl restart dispatch
```

---

## Deploying Code Changes

**From Mac mini or any machine with SSH access:**
```bash
# Edit files locally, then copy to BMAX:
scp /path/to/file.py aredn@10.170.160.99:/opt/dispatch/file.py
ssh aredn@10.170.160.99 'sudo chown dispatch:dispatch /opt/dispatch/file.py'

# Restart after Python changes:
ssh aredn@10.170.160.99 'sudo systemctl restart dispatch'

# Watch logs after restart:
ssh aredn@10.170.160.99 'sudo journalctl -u dispatch -f'
```

---

## First-Time Setup on a New BMAX

```bash
# 1. Copy project to BMAX
scp -r dispatch/ aredn@10.170.160.99:/home/aredn/

# 2. Run setup script (as root)
ssh aredn@10.170.160.99 'sudo bash /home/aredn/dispatch/setup_bmax.sh YOUR_OPENAI_API_KEY'

# 3. Watch it come up
ssh aredn@10.170.160.99 'sudo journalctl -u dispatch -f'
```

---

## Development (macOS)

```bash
cd dispatch/
./bootstrap.sh
source venv/bin/activate

# Test with WAV files (no SDR required)
python main.py --test-mode

# Test with live SDR on Mac mini
python main.py --freq 449.650

# Regex-only mode (no API calls)
python main.py --test-mode --regex-only
```

---

## Stations & Frequencies Reference

### WestCo Repeaters
| MHz | Name | CTCSS | Use |
|-----|------|-------|-----|
| 449.650 | Grand Mesa | 151.4 | **Primary — Net Control** |
| 447.175 | Glade Park | 151.4 | West side aid stations |
| 447.650 | Rapid Creek | 151.4 | East side aid stations |
| 449.075 | Pinyon Mesa | 151.4 | Backup/overflow |
| 449.425 | Mesa Labs | 151.4 | Admin/logistics |
| 146.520 | Simplex | — | Emergency direct |

### Key Callsigns
| Callsign | Location | Role |
|----------|----------|------|
| KE0ZZZ | Hawkeye TH (Start/Finish) | Net Control |
| KE0BPD | Pizza/Crossroads | Aid Station |
| KF0NYB | Andy's Trail | Aid Station |
| AE0IF | Bangs Canyon | Aid Station |
| N0WKR | Lunch Loops | Aid Station |
| K0DZ | Kodels Canyon | Aid Station |
| AE0WZ | Gunny Loop | Aid Station |
| W0RRZ | Mobile | Medical/SAR |
| N2KNK | Course | Sweep |

---

## Change Log
> All future changes to this system should be recorded here.

| Date | Change | Who |
|------|--------|-----|
| 2026-04-01 | Initial setup: Debian 13, dispatch app deployed, RTL-SDR on USB, static IP 10.170.160.99 | Ryan + Claude |
| 2026-04-01 | Fixed `load_dotenv(override=True)` and OPENAI_API_KEY detection | Claude |
| 2026-04-01 | OpenAI key injected into systemd unit Environment= directive | Claude |
| 2026-04-01 | Claude Code installed, BMAX_CLAUDE.md created | Claude |
| 2026-04-01 | Noise rejection: squelch→40, VAD→800, whisper noise filter added to transcriber.py | Claude |
| 2026-04-01 | Created standalone GitHub repo: ryanlackey1588-stack/desert-rats-dispatch | Claude |
