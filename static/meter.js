// Visual ceiling for the RMS bar fill; values above this clamp to 100% width.
const RMS_SCALE_MAX = 1500.0;
const DEFAULT_THRESHOLD = 500.0;
const POLL_INTERVAL_MS = 500;
const MAX_HISTORY_ITEMS = 4;

let activeBottomMode = "art";
let lastLyricsKey = "";
let lastShazamHistoryKey = "";
let apiReachable = true;
let failedCoverUrl = "";

// Cache DOM nodes once at startup rather than querying on every 500ms tick.
const elements = {
  btnArtMode: document.getElementById("btnArtMode"),
  btnLyricsMode: document.getElementById("btnLyricsMode"),
  matchArtView: document.getElementById("matchArtView"),
  matchLyricsView: document.getElementById("matchLyricsView"),
  meterArt: document.getElementById("meterArt"),
  meterArtPlaceholder: document.getElementById("meterArtPlaceholder"),
  trackTitle: document.getElementById("trackTitle"),
  trackSub: document.getElementById("trackSub"),
  audioGateTile: document.getElementById("audioGateTile"),
  audioGateSub: document.getElementById("audioGateSub"),
  deltaVal: document.getElementById("deltaVal"),
  deltaSub: document.getElementById("deltaSub"),
  rmsVal: document.getElementById("rmsVal"),
  rmsBar: document.getElementById("rmsBar"),
  threshMarker: document.getElementById("threshMarker"),
  threshLabel: document.getElementById("threshLabel"),
  gateState: document.getElementById("gateState"),
  playbackStatus: document.getElementById("playbackStatus"),
  updatedAt: document.getElementById("updatedAt"),

  // New audio diagnostics.
  peakVal: document.getElementById("peakVal"),
  peakBar: document.getElementById("peakBar"),
  clippingStatus: document.getElementById("clippingStatus"),
  clippingSub: document.getElementById("clippingSub"),

  // New Shazam diagnostics.
  shazamStatus: document.getElementById("shazamStatus"),
  shazamSub: document.getElementById("shazamSub"),
  shazamLastMatch: document.getElementById("shazamLastMatch"),
  shazamHistory: document.getElementById("shazamHistory")
};

function showMeterArtPlaceholder() {
  elements.meterArt.removeAttribute("src");
  elements.meterArt.classList.remove("visible");
  elements.meterArtPlaceholder.style.display = "flex";
}

function setBottomMode(mode) {
  activeBottomMode = mode === "lyrics" ? "lyrics" : "art";
  const isLyrics = activeBottomMode === "lyrics";

  elements.btnArtMode.classList.toggle("active", !isLyrics);
  elements.btnLyricsMode.classList.toggle("active", isLyrics);
  elements.matchArtView.style.display = isLyrics ? "none" : "flex";
  elements.matchLyricsView.classList.toggle("visible", isLyrics);
}

function updateMeterArt(coverUrl, isPlaying) {
  const hasArt = Boolean(isPlaying && coverUrl);

  elements.matchArtView.classList.toggle("idle", !hasArt);

  if (!hasArt) {
    showMeterArtPlaceholder();
    return;
  }

  // A new URL gives us another opportunity to load artwork.
  if (coverUrl !== failedCoverUrl) {
    failedCoverUrl = "";
  } else {
    showMeterArtPlaceholder();
    return;
  }

  if (elements.meterArt.getAttribute("src") !== coverUrl) {
    elements.meterArt.setAttribute("src", coverUrl);
  }

  elements.meterArt.classList.add("visible");
  elements.meterArtPlaceholder.style.display = "none";
}

function renderLyricsStatusMessage(message) {
  elements.matchLyricsView.replaceChildren();

  const statusNode = document.createElement("div");
  statusNode.className = "meter-lyrics-empty";
  // Using textContent treats strings as plain text and avoids HTML escaping issues.
  statusNode.textContent = message;

  elements.matchLyricsView.appendChild(statusNode);
}

function updateMeterLyrics(nowPlaying, isPlaying) {
  const lines = isPlaying && Array.isArray(nowPlaying.lyrics) ? nowPlaying.lyrics : [];

  // Include full lyric text in the key so line edits still refresh even if line count matches.
  const nextKey = isPlaying
    ? `${nowPlaying.title || ""}|${nowPlaying.artist || ""}|${lines.length}|${lines.join("\n")}`
    : "idle";

  if (nextKey === lastLyricsKey) return;
  lastLyricsKey = nextKey;

  if (!isPlaying || !nowPlaying.title) {
    renderLyricsStatusMessage("No active track — lyrics appear once vinyl is matched.");
    return;
  }

  if (!lines.length) {
    renderLyricsStatusMessage(`No lyrics available for ${nowPlaying.title}.`);
    return;
  }

  // Recycle existing lyric line nodes in place to avoid tearing down the container.
  const existingNodes = Array.from(elements.matchLyricsView.querySelectorAll(".meter-lyrics-line"));

  if (existingNodes.length !== elements.matchLyricsView.children.length) {
    elements.matchLyricsView.replaceChildren();
    existingNodes.length = 0;
  }

  lines.forEach((lineText, index) => {
    let lineNode = existingNodes[index];

    if (!lineNode) {
      lineNode = document.createElement("div");
      lineNode.className = "meter-lyrics-line";
      elements.matchLyricsView.appendChild(lineNode);
    }

    if (lineNode.textContent !== lineText) {
      lineNode.textContent = lineText;
    }
  });

  while (elements.matchLyricsView.children.length > lines.length) {
    elements.matchLyricsView.lastElementChild.remove();
  }

  elements.matchLyricsView.scrollTop = 0;
}

function updateGateDiagnostics(rms, threshold, isPlaying, gateState) {
  elements.audioGateTile.classList.remove("open", "muted", "closed");

  const delta = rms - threshold;
  const prefix = delta >= 0 ? "+" : "";

  elements.deltaVal.textContent = `${prefix}${delta.toFixed(1)}`;
  elements.deltaSub.textContent = delta >= 0 ? "Above threshold" : "Below threshold";

  if (gateState === "active" || isPlaying) {
    elements.audioGateTile.textContent = "Audio Gated Open";
    elements.audioGateTile.classList.add("open");
    elements.audioGateSub.textContent = rms >= threshold ? "Streaming / recognizing" : "Idle hold countdown";
  } else if (gateState === "start_hold" || rms >= threshold) {
    elements.audioGateTile.textContent = "Start Hold";
    elements.audioGateTile.classList.add("muted");
    elements.audioGateSub.textContent = "Confirming signal above floor";
  } else {
    elements.audioGateTile.textContent = "Below Threshold";
    elements.audioGateTile.classList.add("closed");
    elements.audioGateSub.textContent = "Silence / noise floor";
  }
}

function updateAudioDiagnostics(nowPlaying) {
  const peak = Number(nowPlaying.peak);
  const peakValue = Number.isFinite(peak) ? peak : 0;

  const suppliedPeakPercent = Number(nowPlaying.peak_percent);
  const peakPercent = Number.isFinite(suppliedPeakPercent) ? suppliedPeakPercent : (peakValue / 32767) * 100;

  const clippedSamples = Number(nowPlaying.clipped_samples_5s) || 0;
  const clippingDetected = Boolean(nowPlaying.clipping_detected);
  const currentlyClipped = Boolean(nowPlaying.clipped);

  if (elements.peakVal) {
    elements.peakVal.textContent = peakValue.toFixed(0);
  }

  if (elements.peakBar) {
    const fillPercent = Math.min(100, Math.max(0, peakPercent));
    elements.peakBar.style.width = `${fillPercent}%`;
    elements.peakBar.classList.toggle("clipping", clippingDetected || currentlyClipped);
  }

  if (elements.clippingStatus) {
    elements.clippingStatus.classList.remove("normal", "warning", "muted");

    if (clippingDetected || currentlyClipped || clippedSamples > 0) {
      elements.clippingStatus.textContent = "Clipping Detected";
      elements.clippingStatus.classList.add("warning");
    } else {
      elements.clippingStatus.textContent = "No Clipping";
      elements.clippingStatus.classList.add(nowPlaying.playing ? "normal" : "muted");
    }
  }
  if (elements.clippingSub) {
    if (currentlyClipped) {
      elements.clippingSub.textContent = "Input is clipping right now";
    } else if (clippingDetected || clippedSamples > 0) {
      elements.clippingSub.textContent = `${clippedSamples.toLocaleString()} clipped samples in the last 5s`;
    } else {
      elements.clippingSub.textContent = "Input levels look clean";
    }
  }
}

function formatTimestamp(timestamp) {
  const value = Number(timestamp);

  if (!Number.isFinite(value) || value <= 0) {
    return "";
  }

  return new Date(value * 1000).toLocaleTimeString();
}

function formatShazamStatus(status) {
  const labels = {
    waiting: "Waiting",
    recognizing: "Recognizing",
    matched: "Matched",
    unmatched: "No Match",
    error: "Error",
    rate_limited: "Rate Limited"
  };

  return labels[status] || status || "Unknown";
}

function updateShazamDiagnostics(nowPlaying) {
  const status = nowPlaying.shazam_status || "waiting";
  const lastAttempt = nowPlaying.shazam_last_attempt;
  const lastMatch = nowPlaying.shazam_last_match;
  const lastResult = nowPlaying.shazam_last_result || {};

  if (elements.shazamStatus) {
    elements.shazamStatus.textContent = formatShazamStatus(status);
    elements.shazamStatus.classList.remove("waiting", "recognizing", "matched", "unmatched", "error", "rate_limited");
    elements.shazamStatus.classList.add(status);
  }

  if (elements.shazamSub) {
    const attemptTime = formatTimestamp(lastAttempt);
    const duration = Number(lastResult.duration);

    if (status === "recognizing") {
      elements.shazamSub.textContent = "Analyzing audio with Shazam";
    } else if (status === "error") {
      elements.shazamSub.textContent = lastResult.error || "Recognition request failed";
    } else if (status === "rate_limited") {
      elements.shazamSub.textContent = "Waiting before retrying recognition";
    } else if (attemptTime && Number.isFinite(duration)) {
      elements.shazamSub.textContent = `Last attempt ${attemptTime} · ${duration.toFixed(1)}s`;
    } else if (attemptTime) {
      elements.shazamSub.textContent = `Last attempt ${attemptTime}`;
    } else {
      elements.shazamSub.textContent = "Waiting for audio";
    }
  }

  if (elements.shazamLastMatch) {
    if (lastMatch) {
      const matchTime = formatTimestamp(lastMatch);
      elements.shazamLastMatch.textContent = matchTime ? `Last match: ${matchTime}` : "Previous match found";
    } else {
      elements.shazamLastMatch.textContent = "No matches yet";
    }
  }

  updateShazamHistory(nowPlaying.shazam_history);
}

function updateShazamHistory(history) {
  if (!elements.shazamHistory) return;

  const items = Array.isArray(history) ? history.slice(0, MAX_HISTORY_ITEMS) : [];

  const nextKey = JSON.stringify(items);

  if (nextKey === lastShazamHistoryKey) return;
  lastShazamHistoryKey = nextKey;

  elements.shazamHistory.replaceChildren();

  if (!items.length) {
    const emptyNode = document.createElement("div");
    emptyNode.className = "shazam-history-empty";
    emptyNode.textContent = "No recognition attempts yet";
    elements.shazamHistory.appendChild(emptyNode);
    return;
  }

  items.forEach((item) => {
    const row = document.createElement("div");
    row.className = "shazam-history-item";

    const details = document.createElement("div");
    details.className = "shazam-history-details";

    const title = document.createElement("div");
    title.className = "shazam-history-title";

    const status = item.status || "unknown";
    const hasTrack = Boolean(item.title || item.artist);

    title.textContent = hasTrack ? [item.title, item.artist].filter(Boolean).join(" — ") : formatShazamStatus(status);

    const subtitle = document.createElement("div");
    subtitle.className = "shazam-history-subtitle";

    const time = formatTimestamp(item.timestamp);
    const duration = Number(item.duration);
    const durationText = Number.isFinite(duration) ? `${duration.toFixed(1)}s` : "";

    const metadata = [time, durationText].filter(Boolean);
    subtitle.textContent = metadata.join(" · ");

    if (item.error) {
      subtitle.textContent += metadata.length ? ` · ${item.error}` : item.error;
    }

    const statusLabel = document.createElement("span");
    statusLabel.className = `shazam-history-status ${status}`;
    statusLabel.textContent = formatShazamStatus(status);

    details.appendChild(title);
    details.appendChild(subtitle);
    row.appendChild(details);
    row.appendChild(statusLabel);

    elements.shazamHistory.appendChild(row);
  });
}

function markApiDisconnected(statusText) {
  apiReachable = false;
  elements.playbackStatus.textContent = "API Offline";
  elements.updatedAt.textContent = statusText;
}

async function pollMeter() {
  try {
    const response = await fetch("/api/now-playing", {
      cache: "no-store"
    });

    if (!response.ok) {
      markApiDisconnected(`HTTP ${response.status}`);
      return;
    }

    const nowPlaying = await response.json();
    apiReachable = true;

    const parsedRms = Number(nowPlaying.rms);
    const rms = Number.isFinite(parsedRms) ? parsedRms : 0;

    const parsedThreshold = Number(nowPlaying.threshold);
    const threshold = Number.isFinite(parsedThreshold) ? parsedThreshold : DEFAULT_THRESHOLD;

    const isAboveThreshold = rms >= threshold;
    const isPlaying = Boolean(nowPlaying.playing);

    // Derive gateState if an older/partial API payload omits explicit gate_state.
    const gateState =
      nowPlaying.gate_state || (isPlaying ? "active" : isAboveThreshold ? "start_hold" : "below_threshold");

    elements.rmsVal.textContent = rms.toFixed(1);

    const fillPercent = Math.min(100, Math.max(0, (rms / RMS_SCALE_MAX) * 100));

    elements.rmsBar.style.width = `${fillPercent}%`;
    elements.rmsBar.className = isAboveThreshold ? "bar-fill" : "bar-fill below";

    // Clamp marker position slightly inside the bar bounds so the indicator stays visible on edges.
    const thresholdPercent = Math.min(98, Math.max(2, (threshold / RMS_SCALE_MAX) * 100));

    elements.threshMarker.style.left = `${thresholdPercent}%`;
    elements.threshLabel.textContent = `Threshold: ${threshold.toFixed(1)}`;

    elements.gateState.textContent = isAboveThreshold ? "Above threshold (signal)" : "Below threshold (quiet)";

    updateGateDiagnostics(rms, threshold, isPlaying, gateState);
    updateAudioDiagnostics(nowPlaying);
    updateShazamDiagnostics(nowPlaying);

    elements.playbackStatus.textContent = isPlaying ? "Active" : "Idle";

    if (nowPlaying.updated_at) {
      // Backend sends Unix epoch seconds; Date expects milliseconds.
      elements.updatedAt.textContent = new Date(nowPlaying.updated_at * 1000).toLocaleTimeString();
    }

    updateMeterArt(nowPlaying.cover_url || "", isPlaying);
    updateMeterLyrics(nowPlaying, isPlaying);

    if (isPlaying && nowPlaying.title) {
      elements.trackTitle.textContent = nowPlaying.title;
      elements.trackSub.textContent = (nowPlaying.artist || "") + (nowPlaying.album ? ` — ${nowPlaying.album}` : "");
    } else {
      elements.trackTitle.textContent = "No active track";
      elements.trackSub.textContent = "Waiting for audio above threshold";
    }
  } catch (error) {
    if (apiReachable) {
      markApiDisconnected("Connection error");
    }

    console.debug("Meter poll skipped:", error);
  }
}

elements.meterArt.addEventListener("error", () => {
  failedCoverUrl = elements.meterArt.getAttribute("src") || "";
  showMeterArtPlaceholder();
});
elements.btnArtMode.addEventListener("click", () => setBottomMode("art"));
elements.btnLyricsMode.addEventListener("click", () => setBottomMode("lyrics"));

// Wait for each poll to finish before scheduling the next timer so slow requests don't overlap.
async function pollLoop() {
  await pollMeter();
  setTimeout(pollLoop, POLL_INTERVAL_MS);
}

pollLoop();
