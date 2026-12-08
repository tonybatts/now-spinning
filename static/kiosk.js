let currentCoverUrl = "";
let lastRenderKey = "";
let artworkRequestId = 0;

const root = document.documentElement;

const app = document.getElementById("app");
const idleMessage = document.getElementById("idle-message");
const playerCard = document.getElementById("player-card");

const artImg = document.getElementById("art-img");
const artPlaceholder = document.getElementById("art-placeholder");

const backdrop = document.getElementById("backdrop");
const backdropImg = document.getElementById("backdrop-img");

const trackTitle = document.getElementById("track-title");
const trackArtist = document.getElementById("track-artist");
const trackAlbum = document.getElementById("track-album");

function resetTheme() {
  root.style.setProperty("--bg-glow", "rgba(99, 102, 241, 0.16)");
  root.style.setProperty("--accent", "#a5b4fc");
  root.style.setProperty("--border-tint", "rgba(255, 255, 255, 0.14)");
}

function syncArtworkVisibility(hasArtwork) {
  artImg.hidden = !hasArtwork;
  artPlaceholder.hidden = hasArtwork;
}

function showIdle() {
  artworkRequestId++;
  currentCoverUrl = "";
  lastRenderKey = "idle";

  idleMessage.hidden = false;
  playerCard.hidden = true;

  app.className = "idle";

  backdrop.classList.remove("active");
  resetTheme();
}

function applyPalette(img) {
  try {
    const canvas = document.createElement("canvas");
    const size = 48;

    canvas.width = size;
    canvas.height = size;

    const ctx = canvas.getContext("2d", {
      willReadFrequently: true
    });

    ctx.drawImage(img, 0, 0, size, size);

    const pixels = ctx.getImageData(0, 0, size, size).data;

    let rSum = 0;
    let gSum = 0;
    let bSum = 0;
    let count = 0;

    let best = {
      r: 165,
      g: 180,
      b: 252,
      score: -1
    };

    for (let i = 0; i < pixels.length; i += 4) {
      const r = pixels[i];
      const g = pixels[i + 1];
      const b = pixels[i + 2];
      const a = pixels[i + 3];

      if (a < 128) continue;

      rSum += r;
      gSum += g;
      bSum += b;
      count++;

      const maxC = Math.max(r, g, b);
      const minC = Math.min(r, g, b);

      const sat = maxC === 0 ? 0 : (maxC - minC) / maxC;

      const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;

      const score = sat * (lum > 0.18 && lum < 0.92 ? 1.2 : 0.4);

      if (score > best.score) {
        best = { r, g, b, score };
      }
    }

    if (!count) return;

    const avgR = Math.round(rSum / count);
    const avgG = Math.round(gSum / count);
    const avgB = Math.round(bSum / count);

    root.style.setProperty("--bg-glow", `rgba(${avgR}, ${avgG}, ${avgB}, 0.24)`);

    root.style.setProperty("--accent", `rgb(${best.r}, ${best.g}, ${best.b})`);

    root.style.setProperty("--border-tint", `rgba(${best.r}, ${best.g}, ${best.b}, 0.24)`);
  } catch (error) {
    // External artwork may not permit canvas pixel access.
    resetTheme();
  }
}

function loadArtwork(url) {
  if (!url) {
    artworkRequestId++;
    currentCoverUrl = "";

    syncArtworkVisibility(false);
    backdrop.classList.remove("active");

    resetTheme();
    return;
  }

  if (url === currentCoverUrl) return;

  currentCoverUrl = url;

  const requestId = ++artworkRequestId;

  // Keep the previous artwork visible until the new one is ready.
  const img = new Image();

  img.onload = async () => {
    try {
      if (img.decode) await img.decode();
    } catch (_) {
      // onload already confirms the image is available.
    }

    // Ignore stale image requests.
    if (requestId !== artworkRequestId) return;

    artImg.src = url;
    syncArtworkVisibility(true);

    // The backdrop is updated only after the image is loaded.
    backdropImg.src = url;
    backdrop.classList.add("active");

    // Reuse the decoded image for palette extraction.
    applyPalette(img);
  };

  img.onerror = () => {
    if (requestId !== artworkRequestId) return;

    syncArtworkVisibility(false);
    backdrop.classList.remove("active");
    resetTheme();
  };

  img.src = url;
}

function renderFallbackArt() {
  syncArtworkVisibility(false);
  backdrop.classList.remove("active");
  resetTheme();
}

artImg.addEventListener("error", renderFallbackArt, {
  once: false
});

function renderTrack(data) {
  const renderKey = [data.title || "", data.artist || "", data.album || "", data.cover_url || ""].join("||");

  if (renderKey === lastRenderKey) return;

  lastRenderKey = renderKey;

  idleMessage.hidden = true;
  playerCard.hidden = false;

  app.className = "";

  trackTitle.textContent = data.title || "";
  trackArtist.textContent = data.artist || "";
  trackAlbum.textContent = data.album || "";

  trackAlbum.hidden = !data.album;

  loadArtwork(data.cover_url || "");
}

async function refresh() {
  try {
    const res = await fetch("/api/now-playing", {
      cache: "no-store"
    });

    if (!res.ok) {
      console.warn("Now Playing API:", res.status);
      return;
    }

    const data = await res.json();

    if (!data.playing) {
      if (lastRenderKey !== "idle") {
        showIdle();
      }
      return;
    }

    renderTrack(data);
  } catch (_) {
    // Retry on the next polling interval.
  }
}

async function refreshLoop() {
  await refresh();
  setTimeout(refreshLoop, 1500);
}

refreshLoop();
