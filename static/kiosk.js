let currentCoverUrl = "";
let lastRenderKey = "";

function resetTheme() {
  const root = document.documentElement;
  root.style.setProperty("--bg-glow", "rgba(99, 102, 241, 0.22)");
  root.style.setProperty("--accent", "#a5b4fc");
  root.style.setProperty("--border-tint", "rgba(255, 255, 255, 0.12)");
}

function applyPaletteFromImage(url) {
  if (!url) {
    currentCoverUrl = "";
    resetTheme();
    return;
  }
  if (url === currentCoverUrl) return;
  currentCoverUrl = url;

  const img = new Image();
  img.crossOrigin = "anonymous";
  img.onload = () => {
    try {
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

      if (count > 0) {
        const avgR = Math.round(rSum / count);
        const avgG = Math.round(gSum / count);
        const avgB = Math.round(bSum / count);
        const root = document.documentElement;
        root.style.setProperty("--bg-glow", `rgba(${avgR}, ${avgG}, ${avgB}, 0.36)`);
        root.style.setProperty("--accent", `rgb(${best.r}, ${best.g}, ${best.b})`);
        root.style.setProperty("--border-tint", `rgba(${best.r}, ${best.g}, ${best.b}, 0.32)`);
      }
    } catch (_) {
      resetTheme();
    }
  };
  img.onerror = () => resetTheme();
  img.src = url;
}

async function refresh() {
  try {
    const res = await fetch("/api/now-playing", { cache: "no-store" });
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
    applyPaletteFromImage(data.cover_url || "");
  } catch (_) {}
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "\x26amp;")
    .replace(/</g, "\x26lt;")
    .replace(/>/g, "\x26gt;")
    .replace(/"/g, "\x26quot;");
}

refresh();
setInterval(refresh, 1500);
