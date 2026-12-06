// Visual ceiling for the RMS bar fill; values above this clamp to 100% width.
const RMS_SCALE_MAX = 1500.0;
const DEFAULT_THRESHOLD = 150.0;
const POLL_INTERVAL_MS = 500;

let activeBottomMode = "art";
let lastLyricsKey = "";
let apiReachable = true;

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
  updatedAt: document.getElementById("updatedAt")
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
  // Toggling .idle switches #matchArtView between compact idle row and centered active card.
  elements.matchArtView.classList.toggle("idle", !hasArt);

  if (hasArt) {
    // Only update src when the URL changes so polling doesn't re-trigger image decoding.
    if (elements.meterArt.getAttribute("src") !== coverUrl) {
      elements.meterArt.setAttribute("src", coverUrl);
    }
    elements.meterArt.classList.add("visible");
    elements.meterArtPlaceholder.style.display = "none";
  } else {
    showMeterArtPlaceholder();
  }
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
    // Treat above-threshold samples as start-hold even if gate_state lags before start_hold completes.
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

function markApiDisconnected(statusText) {
  apiReachable = false;
  elements.playbackStatus.textContent = "API Offline";
  elements.updatedAt.textContent = statusText;
}

async function pollMeter() {
  try {
    const response = await fetch("/api/now-playing", { cache: "no-store" });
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

    elements.playbackStatus.textContent = isPlaying ? "Active" : "Idle";
    if (nowPlaying.updated_at) {
      // Backend sends Unix epoch seconds; Date expects milliseconds.
      elements.updatedAt.textContent = new Date(nowPlaying.updated_at * 1000).toLocaleTimeString();
    }

    updateMeterArt(nowPlaying.cover_url || "", isPlaying);
    updateMeterLyrics(nowPlaying, isPlaying);

    if (isPlaying && nowPlaying.title) {
      elements.trackTitle.textContent = nowPlaying.title;
      elements.trackSub.textContent = nowPlaying.artist + (nowPlaying.album ? ` — ${nowPlaying.album}` : "");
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

elements.meterArt.addEventListener("error", showMeterArtPlaceholder);
elements.btnArtMode.addEventListener("click", () => setBottomMode("art"));
elements.btnLyricsMode.addEventListener("click", () => setBottomMode("lyrics"));

// Wait for each poll to finish before scheduling the next timer so slow requests don't overlap.
async function pollLoop() {
  await pollMeter();
  setTimeout(pollLoop, POLL_INTERVAL_MS);
}

pollLoop();
