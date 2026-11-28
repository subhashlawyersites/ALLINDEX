(() => {
  if (window.__telemetrySimController) return;
  window.__telemetrySimController = true;

  const PROFILES = [
    {
      id: "30M_MULTI",
      label: "30m Multi-Event",
      totalSec: 1800,
      points: [
        { min: 0,  tPct: 0,   sPct: 0,  note: "Session Open" },
        { min: 5,  tPct: 35,  sPct: 8,  note: "Initial Push" },
        { min: 10, tPct: 60,  sPct: 5,  note: "60% Milestone" },
        { min: 16, tPct: 88,  sPct: 7,  note: "Target Approach" },
        { min: 24, tPct: 120, sPct: 0,  note: "120% Extension" },
        { min: 30, tPct: 145, sPct: 0,  note: "30m Peak Sweep" }
      ]
    },
    {
      id: "10M_SCALP",
      label: "10m Fast Scalp",
      totalSec: 600,
      points: [
        { min: 0,  tPct: 12,  sPct: 4,  note: "10m Kickoff" },
        { min: 3,  tPct: 60,  sPct: 8,  note: "60% Hit" },
        { min: 6,  tPct: 100, sPct: 0,  note: "100% Target" },
        { min: 10, tPct: 138, sPct: 0,  note: "138% Surge" }
      ]
    },
    {
      id: "SL_REBOUND",
      label: "SL & Rebound",
      totalSec: 900,
      points: [
        { min: 0,  tPct: 15,  sPct: 10, note: "Entry Probe" },
        { min: 4,  tPct: 8,   sPct: 78, note: "SL Heat Test" },
        { min: 8,  tPct: 60,  sPct: 18, note: "60% Rebound" },
        { min: 15, tPct: 125, sPct: 0,  note: "125% Recovery" }
      ]
    }
  ];

  let timer = null;
  let elapsedSec = 0;
  let profileIdx = 0;
  let lastLiveSnapshot = null;

  const origRender = window.renderGlassTelemetryCard;
  if (typeof origRender === "function" && !origRender.__simSnapshotHook) {
    const wrapped = function(cfg) {
      if (cfg && !String(cfg.tradeKey || "").endsWith("_SIM")) {
        lastLiveSnapshot = Object.assign({}, cfg);
      }
      return origRender.apply(this, arguments);
    };
    wrapped.__simSnapshotHook = true;
    window.renderGlassTelemetryCard = wrapped;
  }

  function currentProfile(modeVal) {
    if (modeVal === "AUTO") return PROFILES[profileIdx % PROFILES.length];
    return PROFILES.find(p => p.id === modeVal) || PROFILES[0];
  }

  function samplePoint(profile, sec) {
    const minNow = Math.max(0, Math.min(profile.totalSec / 60, sec / 60));
    const pts = profile.points;
    let p0 = pts[0];
    let p1 = pts[pts.length - 1];
    for (let i = 0; i < pts.length - 1; i++) {
      if (minNow >= pts[i].min && minNow <= pts[i + 1].min) {
        p0 = pts[i];
        p1 = pts[i + 1];
        break;
      }
    }
    const span = Math.max(0.001, p1.min - p0.min);
    const frac = Math.max(0, Math.min(1, (minNow - p0.min) / span));
    const microWave = Math.sin(sec * 0.4) * 2.0;
    const tPct = Math.max(0, Math.min(150, p0.tPct + (p1.tPct - p0.tPct) * frac + microWave));
    const sPct = Math.max(0, Math.min(150, p0.sPct + (p1.sPct - p0.sPct) * frac));
    const note = frac < 0.5 ? p0.note : p1.note;
    return { tPct, sPct, note };
  }

  function ensureControls() {
    const metaBox = document.getElementById("glassCardMetaText");
    if (!metaBox || document.getElementById("cleanSimDock")) return;

    const dock = document.createElement("div");
    dock.id = "cleanSimDock";
    dock.style.cssText = [
      "display:flex",
      "flex-wrap:wrap",
      "align-items:center",
      "gap:8px",
      "margin-top:8px",
      "padding:7px 10px",
      "border-radius:10px",
      "background:rgba(15,23,42,0.88)",
      "border:1px solid rgba(125,211,252,0.32)",
      "font-size:12px"
    ].join(";");

    dock.innerHTML = `
      <button type="button" class="glass-telemetry-btn" id="cleanStartSimBtn">30 min Sim</button>
      <button type="button" class="glass-telemetry-btn" id="cleanStopSimBtn" disabled>Stop Simulation</button>
      <select id="cleanSimTypeSel" class="glass-speed-select" aria-label="Simulation type">
        <option value="AUTO" selected>All Types (Continuous)</option>
        <option value="30M_MULTI">30m Multi-Event</option>
        <option value="10M_SCALP">10m Fast Scalp</option>
        <option value="SL_REBOUND">SL &amp; Rebound</option>
      </select>
      <select id="cleanSimSpeedSel" class="glass-speed-select" aria-label="Simulation speed">
        <option value="1">1x</option>
        <option value="10">10x</option>
        <option value="60" selected>60x</option>
        <option value="120">120x</option>
      </select>
      <span id="cleanSimReadout" style="color:#fde047;font-weight:800;font-family:monospace;">Ready</span>
    `;

    metaBox.parentNode.insertBefore(dock, metaBox);

    const startBtn = document.getElementById("cleanStartSimBtn");
    const stopBtn = document.getElementById("cleanStopSimBtn");
    const typeSel = document.getElementById("cleanSimTypeSel");
    const speedSel = document.getElementById("cleanSimSpeedSel");
    const readout = document.getElementById("cleanSimReadout");

    function tick() {
      const modeVal = typeSel ? typeSel.value : "AUTO";
      const profile = currentProfile(modeVal);
      const pt = samplePoint(profile, elapsedSec);

      const base = lastLiveSnapshot || {
        tradeKey: "SIM_INDEX",
        direction: "PUT",
        entry: 24500,
        target: 24350,
        sl: 24575,
        spot: 24500
      };
      const entry = Number(base.entry) || 24500;
      const target = Number(base.target) || 24350;
      const sl = Number.isFinite(Number(base.sl)) ? Number(base.sl) : entry + 75;
      const dir = String(base.direction || "PUT").toUpperCase();
      const isShort = dir === "PUT" || dir === "SHORT";

      const spot = pt.sPct > pt.tPct && pt.sPct > 10
        ? (isShort ? entry + (pt.sPct / 100) * Math.abs(sl - entry) : entry - (pt.sPct / 100) * Math.abs(sl - entry))
        : (isShort ? entry - (pt.tPct / 100) * Math.abs(target - entry) : entry + (pt.tPct / 100) * Math.abs(target - entry));

      if (typeof window.renderGlassTelemetryCard === "function") {
        window.renderGlassTelemetryCard({
          tradeKey: `${base.tradeKey || "SIM"}_SIM`,
          direction: dir,
          entry,
          target,
          sl,
          spot
        });
      }

      const mm = String(Math.floor(elapsedSec / 60)).padStart(2, "0");
      const ss = String(elapsedSec % 60).padStart(2, "0");
      const totMin = String(Math.floor(profile.totalSec / 60)).padStart(2, "0");
      if (readout) {
        readout.textContent = `${profile.label} · ${mm}:${ss}/${totMin}:00 · ${pt.note}`;
      }

      const stepSec = Math.max(1, Number(speedSel && speedSel.value) || 60);
      if (elapsedSec >= profile.totalSec) {
        elapsedSec = 0;
        if (modeVal === "AUTO") {
          profileIdx = (profileIdx + 1) % PROFILES.length;
        }
      } else {
        elapsedSec = Math.min(profile.totalSec, elapsedSec + stepSec);
      }
    }

    function startSim() {
      if (timer) clearInterval(timer);
      elapsedSec = 0;
      if (startBtn) startBtn.classList.add("is-testing");
      if (stopBtn) stopBtn.disabled = false;
      tick();
      timer = setInterval(tick, 1000);
    }

    function stopSim() {
      if (timer) {
        clearInterval(timer);
        timer = null;
      }
      elapsedSec = 0;
      if (startBtn) startBtn.classList.remove("is-testing");
      if (stopBtn) stopBtn.disabled = true;
      if (readout) readout.textContent = "Stopped";
      if (lastLiveSnapshot && typeof window.renderGlassTelemetryCard === "function") {
        window.renderGlassTelemetryCard(lastLiveSnapshot);
      }
    }

    startBtn.addEventListener("click", (e) => { e.stopPropagation(); startSim(); });
    stopBtn.addEventListener("click", (e) => { e.stopPropagation(); stopSim(); });
    typeSel.addEventListener("change", (e) => {
      e.stopPropagation();
      elapsedSec = 0;
      if (timer) tick();
    });
    speedSel.addEventListener("change", (e) => {
      e.stopPropagation();
      if (timer) {
        clearInterval(timer);
        timer = setInterval(tick, 1000);
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", ensureControls);
  } else {
    ensureControls();
  }
})();
