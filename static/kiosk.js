// Track the active cover URL so palette extraction is skipped when unchanged
// and stale async image loads do not overwrite a newer track.
let currentCoverUrl = "";
// Cache the last rendered DOM state key to avoid unnecessary DOM rebuilds.
let lastRenderKey = "";

// Restore default kiosk theme tokens when idle, missing artwork, or sampling fails.
function resetTheme() {
  const root = document.documentElement;
  root.style.setProperty("--bg-glow", "rgba(99, 102, 241, 0.22)");
  root.style.setProperty("--accent", "#a5b4fc");
  root.style.setProperty("--border-tint", "rgba(255, 255, 255, 0.14)");
}

// Show or hide the full-bleed blurred artwork backdrop cleanly.
function syncBackdrop(url) {
  const backdrop = document.getElementById("backdrop");
  const backdropImg = document.getElementById("backdrop-img");
  if (!backdrop || !backdropImg) return;

  if (!url) {
    backdrop.classList.remove("active");
    backdropImg.removeAttribute("src");
    return;
  }

  if (backdropImg.getAttribute("src") !== url) {
    backdropImg.src = url;
  }
  backdrop.classList.add("active");
}

// Sample cover artwork on a small offscreen canvas to derive ambient glow and accent colors.
function applyPaletteFromImage(url) {
  if (!url) {
    currentCoverUrl = "";
    syncBackdrop("");
    resetTheme();
    return;
  }
  if (url === currentCoverUrl) return;
  currentCoverUrl = url;
  syncBackdrop(url);

  const img = new Image();
  // Request CORS access so getImageData() can read pixels from external cover art.
  img.crossOrigin = "anonymous";
  img.onload = () => {
    // Ignore late callbacks if the track/artwork changed while this image loaded.
    if (img.src !== currentCoverUrl) return;
    try {
      // Downsample to 48x48 to keep pixel iteration fast on low-power kiosk hardware.
      const canvas = document.createElement("canvas");
      const size = 48;
      canvas.width = size;
      canvas.height = size;
      const ctx = canvas.getContext("2d");
      ctx.drawImage(img, 0, 0, size, size);
      const data = ctx.getImageData(0, 0, size, size).data;

      let rSum = 0,
        gSum = 0,
        bSum = 0,
        count = 0;
      let best = { r: 165, g: 180, b: 252, score: -1 };

      for (let i = 0; i < data.length; i += 4) {
        const r = data[i],
          g = data[i + 1],
          b = data[i + 2],
          a = data[i + 3];
        // Skip transparent or semi-transparent pixels.
        if (a < 128) continue;
        rSum += r;
        gSum += g;
        bSum += b;
        count++;

        // Prefer saturated mid-luminance pixels for readable accent highlights.
        const maxC = Math.max(r, g, b);
        const minC = Math.min(r, g, b);
        const sat = maxC === 0 ? 0 : (maxC - minC) / maxC;
        const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
        const score = sat * (lum > 0.18 && lum < 0.92 ? 1.2 : 0.4);
        if (score > best.score) {
          best = { r, g, b, score };
        }
      }

      if (count > 0 && img.src === currentCoverUrl) {
        const avgR = Math.round(rSum / count);
        const avgG = Math.round(gSum / count);
        const avgB = Math.round(bSum / count);
        const root = document.documentElement;
        root.style.setProperty("--bg-glow", `rgba(${avgR}, ${avgG}, ${avgB}, 0.36)`);
        root.style.setProperty("--accent", `rgb(${best.r}, ${best.g}, ${best.b})`);
        root.style.setProperty("--border-tint", `rgba(${best.r}, ${best.g}, ${best.b}, 0.32)`);
      }
    } catch (_) {
      // Cross-origin hosts without CORS headers trigger SecurityError on getImageData.
      if (img.src === currentCoverUrl) resetTheme();
    }
  };
  img.onerror = () => {
    if (img.src === currentCoverUrl) resetTheme();
  };
  img.src = url;
}

// Replace a broken cover <img> with the placeholder box, hide backdrop, and reset theme colors.
function renderFallbackArt(app) {
  const artEl = app.querySelector("img.art");
  if (!artEl) return;
  const placeholder = document.createElement("div");
  placeholder.className = "art-placeholder";
  placeholder.textContent = "Vinyl";
  artEl.replaceWith(placeholder);
  currentCoverUrl = "";
  syncBackdrop("");
  resetTheme();
}

// Poll /api/now-playing and update the DOM only when playback state or metadata changes.
async function refresh() {
  try {
    const res = await fetch("/api/now-playing", { cache: "no-store" });
    if (!res.ok) {
      console.warn("Now Playing API:", res.status);
      return;
    }
    const data = await res.json();
    const app = document.getElementById("app");
    if (!data.playing) {
      if (lastRenderKey !== "idle") {
        lastRenderKey = "idle";
        app.className = "idle";
        app.innerHTML = "<h1>Turntable Idle</h1><p>Waiting for vinyl playback...</p>";
        applyPaletteFromImage("");
      }
      return;
    }

    const renderKey = `${data.title || ""}||${data.artist || ""}||${data.album || ""}||${data.cover_url || ""}`;
    if (renderKey === lastRenderKey) return;
    lastRenderKey = renderKey;

    app.className = "card";
    const artHtml = data.cover_url
      ? `<img class="art" src="${escapeHtml(data.cover_url)}" alt="Cover Art" />`
      : `<div class="art-placeholder">Vinyl</div>`;
    const albumHtml = data.album ? `<div class="album">${escapeHtml(data.album)}</div>` : "";
    app.innerHTML = `
          ${artHtml}
          <div class="meta">
            <div class="label">Now Playing</div>
            <div class="title">${escapeHtml(data.title)}</div>
            <div class="artist">${escapeHtml(data.artist)}</div>
            ${albumHtml}
          </div>
        `;
    const artEl = app.querySelector("img.art");
    if (artEl) {
      // Attach once so a failed image load swaps cleanly to the fallback placeholder.
      artEl.addEventListener("error", () => renderFallbackArt(app), { once: true });
    }
    applyPaletteFromImage(data.cover_url || "");
  } catch (_) {
    // Ignore transient network errors; the next loop tick will retry.
  }
}

// Escape dynamic strings before interpolating into HTML templates.
function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "\x26amp;")
    .replace(/</g, "\x26lt;")
    .replace(/>/g, "\x26gt;")
    .replace(/"/g, "\x26quot;");
}

// Schedule the next poll after refresh() finishes so slow requests never overlap.
async function refreshLoop() {
  await refresh();
  setTimeout(refreshLoop, 1500);
}

refreshLoop();
