/**
 * dashboard.js — Desert Rats Radio Dispatch console
 * Handles: SSE live feed, REST polling, filtering, manual entry, modal, CSV export
 */

"use strict";

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------
const state = {
  events: [],           // all loaded events (newest first)
  stations: {},         // callsign → station info
  paused: false,
  filters: { type: "", severity: "", station: "", minutes: "60" },
  sseConnected: false,
  lastEventId: 0,
  config: null,
};

// ---------------------------------------------------------------------------
// DOM refs
// ---------------------------------------------------------------------------
const $ = id => document.getElementById(id);

const els = {
  eventList:     $("event-list"),
  feedCount:     $("feed-count"),
  stationList:   $("station-list"),
  transcriptFeed:$("transcript-feed"),
  connStatus:    $("conn-status"),
  connDot:       $("conn-status")?.querySelector(".conn-dot"),
  connLabel:     $("conn-status")?.querySelector(".conn-label"),
  clock:         $("header-clock"),
  statTotal:     $("stat-total")?.querySelector(".stat-num"),
  statEmergency: $("stat-emergency")?.querySelector(".stat-num"),
  statPriority:  $("stat-priority")?.querySelector(".stat-num"),
  statCheckin:   $("stat-checkin")?.querySelector(".stat-num"),
  freqBadge:     $("freq-badge"),
  modalOverlay:  $("modal-overlay"),
  modalTitle:    $("modal-title"),
  modalBody:     $("modal-body"),
  alertBanner:   $("alert-banner"),
  alertText:     $("alert-text"),
  btnPause:      $("btn-pause"),
  btnExport:     $("btn-export"),
  filterType:    $("filter-type"),
  filterSev:     $("filter-severity"),
  filterStation: $("filter-station"),
  filterMinutes: $("filter-minutes"),
};

// ---------------------------------------------------------------------------
// Clock
// ---------------------------------------------------------------------------
function updateClock() {
  const now = new Date();
  const opts = { hour: "2-digit", minute: "2-digit", second: "2-digit",
                 timeZone: "America/Denver", hour12: false };
  const t = new Intl.DateTimeFormat("en-US", opts).format(now);
  if (els.clock) els.clock.textContent = `${t} MDT`;
}
setInterval(updateClock, 1000);
updateClock();

// ---------------------------------------------------------------------------
// SSE connection
// ---------------------------------------------------------------------------
let _sseSource = null;

function connectSSE() {
  if (_sseSource) _sseSource.close();

  _sseSource = new EventSource("/api/stream");

  _sseSource.onopen = () => {
    setConnected(true);
    console.log("SSE connected");
  };

  _sseSource.onerror = () => {
    setConnected(false);
    // Reconnect after 5s
    setTimeout(connectSSE, 5000);
  };

  _sseSource.onmessage = (e) => {
    try {
      const msg = JSON.parse(e.data);
      if (msg.type === "connected") {
        setConnected(true);
        return;
      }
      if (msg.type === "event" && msg.data) {
        handleNewEvent(msg.data);
      }
    } catch (err) {
      console.warn("SSE parse error:", err);
    }
  };
}

function setConnected(connected) {
  state.sseConnected = connected;
  if (!els.connDot) return;
  if (connected) {
    els.connDot.className = "conn-dot connected";
    els.connLabel.textContent = "LIVE";
  } else {
    els.connDot.className = "conn-dot disconnected";
    els.connLabel.textContent = "RECONNECTING";
  }
}

// ---------------------------------------------------------------------------
// New event handler
// ---------------------------------------------------------------------------
function handleNewEvent(event) {
  // Deduplicate
  if (state.events.find(e => e.id === event.id)) return;

  // Prepend to state
  state.events.unshift(event);

  // Update station registry
  if (event.station_from) {
    state.stations[event.station_from] = {
      ...(state.stations[event.station_from] || {}),
      last_seen: event.timestamp,
      last_location: event.location || state.stations[event.station_from]?.last_location,
    };
  }

  if (!state.paused) {
    prependEventRow(event, true);
  }

  updateStats();
  updateStationList();
  addTranscript(event);

  // Show alert for emergency events
  if (event.severity === "emergency") {
    showAlert(`🚨 EMERGENCY — ${event.event_type.toUpperCase()} from ${event.station_from || "unknown"} @ ${event.location || "unknown location"}`);
  }
}

// ---------------------------------------------------------------------------
// Render event row
// ---------------------------------------------------------------------------
function prependEventRow(event, isNew = false) {
  const list = els.eventList;

  // Remove empty state if present
  const empty = list.querySelector(".empty-state");
  if (empty) empty.remove();

  // Check if filtered out
  if (!passesFilter(event)) return;

  const row = makeEventRow(event, isNew);
  list.insertBefore(row, list.firstChild);

  // Trim DOM to last 200 rows
  while (list.children.length > 200) {
    list.removeChild(list.lastChild);
  }

  updateFeedCount();
}

function makeEventRow(event, isNew = false) {
  const row = document.createElement("div");
  row.className = `event-row severity-${event.severity}${isNew ? " new-event" : ""}`;
  row.dataset.id = event.id;

  const time = formatTime(event.timestamp);
  const bibs = (event.bib_numbers || []).length
    ? `<span class="bibs">${event.bib_numbers.map(b => `<span class="bib-tag">#${b}</span>`).join("")}</span>`
    : "";
  const notes = escapeHtml(event.parsed_notes || event.raw_transcription || "");

  row.innerHTML = `
    <span class="event-time">${time}</span>
    <span class="event-type-badge type-${event.event_type}">${event.event_type.toUpperCase()}</span>
    <span class="event-station">${escapeHtml(event.station_from || "—")}</span>
    <span class="event-location">${escapeHtml(event.location || "—")}</span>
    <span class="event-notes">${bibs}${notes}</span>
  `;

  row.addEventListener("click", () => showModal(event));
  return row;
}

// ---------------------------------------------------------------------------
// Full event list render (after filter change or initial load)
// ---------------------------------------------------------------------------
function renderEventList() {
  const list = els.eventList;
  list.innerHTML = "";

  const filtered = state.events.filter(passesFilter);
  if (filtered.length === 0) {
    list.innerHTML = `
      <div class="empty-state">
        <div class="empty-icon">📡</div>
        <div>${state.events.length === 0 ? "Waiting for radio traffic..." : "No events match filters"}</div>
        <div class="empty-sub">${state.events.length === 0
          ? "Events will appear here as they are received."
          : `${state.events.length} total events hidden by filters.`}</div>
      </div>`;
    return;
  }

  const frag = document.createDocumentFragment();
  filtered.forEach(e => frag.appendChild(makeEventRow(e)));
  list.appendChild(frag);
  updateFeedCount();
}

function passesFilter(event) {
  const { type, severity, station, minutes } = state.filters;
  if (type && event.event_type !== type) return false;
  if (severity && event.severity !== severity) return false;
  if (station && event.station_from !== station && event.station_to !== station) return false;
  if (minutes) {
    const cutoff = Date.now() - parseInt(minutes) * 60 * 1000;
    const evtTime = new Date(event.timestamp).getTime();
    if (evtTime < cutoff) return false;
  }
  return true;
}

function updateFeedCount() {
  const visible = els.eventList.querySelectorAll(".event-row").length;
  if (els.feedCount) els.feedCount.textContent = `${visible} event${visible !== 1 ? "s" : ""}`;
}

// ---------------------------------------------------------------------------
// Load events (initial + periodic refresh)
// ---------------------------------------------------------------------------
async function loadEvents() {
  const params = new URLSearchParams();
  params.set("limit", "200");
  if (state.filters.type)     params.set("type", state.filters.type);
  if (state.filters.severity) params.set("severity", state.filters.severity);
  if (state.filters.station)  params.set("station", state.filters.station);
  if (state.filters.minutes)  params.set("minutes", state.filters.minutes);

  try {
    const resp = await fetch(`/api/events?${params}`);
    if (!resp.ok) throw new Error(resp.status);
    const data = await resp.json();

    // Merge: replace state if filter changed, else merge new ones in
    const incoming = data.events || [];
    const existingIds = new Set(state.events.map(e => e.id));
    incoming.forEach(e => {
      if (!existingIds.has(e.id)) state.events.push(e);
    });
    // Sort newest-first
    state.events.sort((a, b) => new Date(b.timestamp) - new Date(a.timestamp));

    if (!state.paused) renderEventList();
    updateStats();
    updateStationList();
  } catch (err) {
    console.warn("loadEvents failed:", err);
  }
}

// ---------------------------------------------------------------------------
// Stats
// ---------------------------------------------------------------------------
async function loadStats() {
  try {
    const resp = await fetch("/api/stats");
    const data = await resp.json();
    const c = data.counts || {};
    if (els.statTotal)     els.statTotal.textContent     = c._total || 0;
    if (els.statEmergency) els.statEmergency.textContent = c._emergency || 0;
    if (els.statPriority)  els.statPriority.textContent  = c.priority || 0;
    if (els.statCheckin)   els.statCheckin.textContent   = c.checkin || 0;
    if (data.frequency_mhz && els.freqBadge) {
      els.freqBadge.textContent = `${data.frequency_mhz.toFixed(3)} MHz`;
    }
  } catch (e) { /* ignore */ }
}

function updateStats() {
  // Quick local count while API is fetched
  const total = state.events.length;
  const emergency = state.events.filter(e => e.severity === "emergency").length;
  const checkins  = state.events.filter(e => e.event_type === "checkin").length;
  if (els.statTotal)    els.statTotal.textContent    = total;
  if (els.statEmergency) els.statEmergency.textContent = emergency;
  if (els.statCheckin)  els.statCheckin.textContent  = checkins;
}

// ---------------------------------------------------------------------------
// Stations
// ---------------------------------------------------------------------------
async function loadStations() {
  try {
    const resp = await fetch("/api/stations");
    const data = await resp.json();
    (data.stations || []).forEach(s => {
      state.stations[s.callsign] = s;
    });
    updateStationList();
  } catch (e) { /* ignore */ }
}

function updateStationList() {
  const list = els.stationList;
  if (!list) return;

  const stations = Object.values(state.stations).sort((a, b) => {
    if (!a.last_seen && !b.last_seen) return 0;
    if (!a.last_seen) return 1;
    if (!b.last_seen) return -1;
    return new Date(b.last_seen) - new Date(a.last_seen);
  });

  if (stations.length === 0) {
    list.innerHTML = `<div class="loading-text">No stations heard yet</div>`;
    return;
  }

  const now = Date.now();
  list.innerHTML = stations.map(s => {
    const lastSeen = s.last_seen ? new Date(s.last_seen).getTime() : 0;
    const age = (now - lastSeen) / 1000 / 60;  // minutes
    let dotClass = "inactive";
    if (lastSeen && age < 5)  dotClass = "active";
    else if (lastSeen && age < 30) dotClass = "recent";

    const location = s.last_location || s.static_location || "";
    const count = s.signal_count || 0;

    return `<div class="station-item">
      <span class="station-dot ${dotClass}"></span>
      <span class="station-call">${escapeHtml(s.callsign)}</span>
      <span class="station-loc">${escapeHtml(location)}</span>
      ${count ? `<span class="station-count">${count}</span>` : ""}
    </div>`;
  }).join("");

  // Also update station filter dropdown
  updateStationFilter(stations);
}

function updateStationFilter(stations) {
  const sel = els.filterStation;
  if (!sel) return;
  const current = sel.value;
  const opts = stations
    .filter(s => s.signal_count > 0)
    .map(s => `<option value="${escapeHtml(s.callsign)}">${escapeHtml(s.callsign)}</option>`)
    .join("");
  sel.innerHTML = `<option value="">All Stations</option>${opts}`;
  sel.value = current;
}

// ---------------------------------------------------------------------------
// Transcript feed
// ---------------------------------------------------------------------------
function addTranscript(event) {
  const feed = els.transcriptFeed;
  if (!feed) return;

  const loading = feed.querySelector(".loading-text");
  if (loading) loading.remove();

  const item = document.createElement("div");
  item.className = "transcript-item";
  item.innerHTML = `
    <div class="transcript-time">${formatTime(event.timestamp)} — ${escapeHtml(event.station_from || "?")} [${event.event_type}]</div>
    <div class="transcript-text">"${escapeHtml(event.raw_transcription || event.parsed_notes || "")}"</div>
  `;
  feed.insertBefore(item, feed.firstChild);

  // Keep last 5
  while (feed.children.length > 5) feed.removeChild(feed.lastChild);
}

// ---------------------------------------------------------------------------
// Modal
// ---------------------------------------------------------------------------
function showModal(event) {
  if (!els.modalOverlay) return;

  if (els.modalTitle) {
    els.modalTitle.textContent = `Event #${event.id} — ${event.event_type.toUpperCase()}`;
  }

  const bibs = (event.bib_numbers || []).map(b => `#${b}`).join(", ") || "—";
  const confidence = typeof event.confidence === "number"
    ? `${(event.confidence * 100).toFixed(0)}%` : "—";

  if (els.modalBody) {
    els.modalBody.innerHTML = `
      <div class="detail-grid">
        <span class="detail-label">Timestamp</span>
        <span class="detail-value mono">${formatTimeFull(event.timestamp)}</span>

        <span class="detail-label">Event Type</span>
        <span class="detail-value">
          <span class="event-type-badge type-${event.event_type}">${event.event_type.toUpperCase()}</span>
        </span>

        <span class="detail-label">Severity</span>
        <span class="detail-value">
          <span class="badge badge-${event.severity}">${event.severity.toUpperCase()}</span>
        </span>

        <span class="detail-label">From Station</span>
        <span class="detail-value mono">${escapeHtml(event.station_from || "—")}</span>

        <span class="detail-label">To Station</span>
        <span class="detail-value mono">${escapeHtml(event.station_to || "—")}</span>

        <span class="detail-label">Location</span>
        <span class="detail-value">${escapeHtml(event.location || "—")}</span>

        <span class="detail-label">Bib Numbers</span>
        <span class="detail-value mono">${escapeHtml(bibs)}</span>

        <span class="detail-label">Runner Count</span>
        <span class="detail-value">${event.runner_count ?? "—"}</span>

        <span class="detail-label">Frequency</span>
        <span class="detail-value mono">${event.frequency_mhz ? event.frequency_mhz.toFixed(3) + " MHz" : "—"}</span>

        <span class="detail-label">Source</span>
        <span class="detail-value">${escapeHtml(event.source || "—")}</span>

        <span class="detail-label">AI Confidence</span>
        <span class="detail-value">${confidence}</span>
      </div>

      ${event.parsed_notes ? `
        <div style="margin-top:12px">
          <div class="detail-label" style="margin-bottom:4px">Parsed Notes</div>
          <div class="detail-full">${escapeHtml(event.parsed_notes)}</div>
        </div>
      ` : ""}

      <div style="margin-top:12px">
        <div class="detail-label" style="margin-bottom:4px">Raw Transcription</div>
        <div class="detail-full">${escapeHtml(event.raw_transcription || "(none)")}</div>
      </div>
    `;
  }

  els.modalOverlay.style.display = "flex";
}

function closeModal() {
  if (els.modalOverlay) els.modalOverlay.style.display = "none";
}

// ---------------------------------------------------------------------------
// Alert banner
// ---------------------------------------------------------------------------
let _alertTimer = null;
function showAlert(message) {
  if (!els.alertBanner) return;
  if (els.alertText) els.alertText.textContent = message;
  els.alertBanner.style.display = "flex";
  clearTimeout(_alertTimer);
  _alertTimer = setTimeout(() => {
    if (els.alertBanner) els.alertBanner.style.display = "none";
  }, 10000);
}

// ---------------------------------------------------------------------------
// Manual event form
// ---------------------------------------------------------------------------
$("manual-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const bibs = $("m-bibs")?.value.trim()
    ? $("m-bibs").value.split(",").map(s => parseInt(s.trim())).filter(n => !isNaN(n))
    : [];
  const body = {
    event_type:       $("m-type")?.value,
    severity:         $("m-severity")?.value || "routine",
    station_from:     $("m-station")?.value.trim().toUpperCase() || null,
    location:         $("m-location")?.value.trim() || null,
    bib_numbers:      bibs,
    raw_transcription:$("m-notes")?.value.trim(),
    parsed_notes:     $("m-notes")?.value.trim(),
    confidence:       1.0,
    source:           "manual",
  };
  if (!body.event_type || !body.raw_transcription) return;

  try {
    const resp = await fetch("/api/events", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (resp.ok) {
      $("manual-form").reset();
      await loadEvents();
      await loadStats();
    }
  } catch (err) {
    console.error("Manual entry failed:", err);
  }
});

// ---------------------------------------------------------------------------
// Filters
// ---------------------------------------------------------------------------
function applyFilters() {
  state.filters.type     = els.filterType?.value || "";
  state.filters.severity = els.filterSev?.value || "";
  state.filters.station  = els.filterStation?.value || "";
  state.filters.minutes  = els.filterMinutes?.value || "";
  loadEvents();
}

[els.filterType, els.filterSev, els.filterStation, els.filterMinutes].forEach(el => {
  el?.addEventListener("change", applyFilters);
});

$("btn-clear-filters")?.addEventListener("click", () => {
  if (els.filterType)    els.filterType.value = "";
  if (els.filterSev)     els.filterSev.value = "";
  if (els.filterStation) els.filterStation.value = "";
  if (els.filterMinutes) els.filterMinutes.value = "60";
  applyFilters();
});

// ---------------------------------------------------------------------------
// Pause / resume
// ---------------------------------------------------------------------------
els.btnPause?.addEventListener("click", () => {
  state.paused = !state.paused;
  if (els.btnPause) {
    els.btnPause.textContent = state.paused ? "▶ Resume" : "⏸ Pause";
    els.btnPause.classList.toggle("active", state.paused);
  }
  document.querySelector(".event-feed")?.classList.toggle("feed-paused", state.paused);
  if (!state.paused) renderEventList();
});

// ---------------------------------------------------------------------------
// CSV export
// ---------------------------------------------------------------------------
els.btnExport?.addEventListener("click", () => {
  const headers = ["id","timestamp","event_type","severity","station_from","station_to",
                   "location","bib_numbers","runner_count","parsed_notes","raw_transcription","confidence"];
  const rows = state.events.filter(passesFilter).map(e =>
    headers.map(h => {
      let v = e[h];
      if (Array.isArray(v)) v = v.join("|");
      if (v === null || v === undefined) v = "";
      return `"${String(v).replace(/"/g, '""')}"`;
    }).join(",")
  );
  const csv = [headers.join(","), ...rows].join("\n");
  const blob = new Blob([csv], { type: "text/csv" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `dispatch_${new Date().toISOString().slice(0,10)}.csv`;
  a.click();
  URL.revokeObjectURL(url);
});

// ---------------------------------------------------------------------------
// Modal close handlers
// ---------------------------------------------------------------------------
$("modal-close")?.addEventListener("click", closeModal);
els.modalOverlay?.addEventListener("click", (e) => {
  if (e.target === els.modalOverlay) closeModal();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeModal();
});
$("alert-dismiss")?.addEventListener("click", () => {
  if (els.alertBanner) els.alertBanner.style.display = "none";
});

// ---------------------------------------------------------------------------
// Config load
// ---------------------------------------------------------------------------
async function loadConfig() {
  try {
    const resp = await fetch("/api/config");
    const data = await resp.json();
    state.config = data;
    if (data.primary_frequency_mhz && els.freqBadge) {
      els.freqBadge.textContent = `${data.primary_frequency_mhz.toFixed(3)} MHz`;
    }
  } catch (e) { /* ignore */ }
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
function formatTime(iso) {
  if (!iso) return "--:--";
  const d = new Date(iso);
  return d.toLocaleTimeString("en-US", {
    hour: "2-digit", minute: "2-digit", second: "2-digit",
    timeZone: "America/Denver", hour12: false,
  });
}

function formatTimeFull(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toLocaleString("en-US", {
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
    timeZone: "America/Denver", hour12: false,
  }) + " MDT";
}

function escapeHtml(str) {
  if (!str) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// ---------------------------------------------------------------------------
// Startup
// ---------------------------------------------------------------------------
async function init() {
  await loadConfig();
  await loadEvents();
  await loadStats();
  await loadStations();
  connectSSE();

  // Periodic refresh (fallback if SSE misses events)
  setInterval(loadEvents, 30000);
  setInterval(loadStats, 15000);
  setInterval(loadStations, 30000);
}

init();
