(() => {
  if (window.__criticalAlertsLogEnhancer) return;
  window.__criticalAlertsLogEnhancer = true;

  function parsePctFromRow(eventText, msgText) {
    const combined = `${eventText || ""} ${msgText || ""}`;
    const m = combined.match(/(\d+(?:\.\d+)?)\s*PCT|(\d+(?:\.\d+)?)\s*%/i);
    if (m) return Math.max(0, Math.min(150, parseFloat(m[1] || m[2])));
    if (/EXIT_TARGET|0\.60R/i.test(combined)) return 60;
    return 0;
  }

  function parseTimeKey(timeStr) {
    const clean = String(timeStr || "").replace("IST", "").trim();
    const ts = Date.parse(clean.replace(" ", "T"));
    return Number.isFinite(ts) ? ts : 0;
  }

  function barColorForPct(pct, eventText) {
    if (/EXIT_TARGET/i.test(eventText || "")) return "linear-gradient(90deg, #f59e0b, #fde047)";
    if (pct >= 100) return "linear-gradient(90deg, #10b981, #38bdf8)";
    if (pct >= 80)  return "linear-gradient(90deg, #22c55e, #10b981)";
    if (pct >= 60)  return "linear-gradient(90deg, #eab308, #fde047)";
    if (pct > 0)    return "linear-gradient(90deg, #84cc16, #4ade80)";
    return "linear-gradient(90deg, #38bdf8, #64748b)";
  }

  function findAlertsContainer() {
    const headings = Array.from(document.querySelectorAll("h1, h2, h3, h4, h5, h6, div, span, strong"));
    for (const h of headings) {
      if (h.closest("#criticalAlertsAccordionWrap")) continue;
      if (/Critical Event Alerts Log/i.test((h.textContent || "").trim())) {
        const section = h.closest("section, .card, .panel, .box") || h.parentElement;
        if (section && section.querySelector("table")) return section;
      }
    }
    const tables = Array.from(document.querySelectorAll("table"));
    for (const tbl of tables) {
      if (tbl.closest("#criticalAlertsAccordionWrap")) continue;
      if (/MILESTONE_60PCT|TRADE_MONITOR_STARTED/i.test(tbl.textContent || "")) {
        return tbl.parentElement || tbl;
      }
    }
    return null;
  }

  function ensureFullViewModal() {
    if (document.getElementById("alertsFullViewModal")) return;

    const style = document.createElement("style");
    style.id = "alertsFullViewModalStyle";
    style.textContent = `
      #alertsFullViewModal {
        display: none;
        position: fixed;
        inset: 0;
        z-index: 2100;
        background: rgba(2, 6, 23, 0.85);
        backdrop-filter: blur(6px);
        -webkit-backdrop-filter: blur(6px);
        align-items: center;
        justify-content: center;
        padding: 18px;
      }
      #alertsFullViewModal.is-open {
        display: flex;
      }
      #alertsFullViewDialog {
        width: min(1160px, 96vw);
        max-height: 88vh;
        display: flex;
        flex-direction: column;
        border-radius: 16px;
        overflow: hidden;
        background: linear-gradient(160deg, rgba(15, 23, 42, 0.98), rgba(4, 9, 20, 0.99));
        border: 1.5px solid rgba(125, 211, 252, 0.45);
        box-shadow: 0 28px 75px rgba(0, 0, 0, 0.85), 0 0 28px rgba(16, 185, 129, 0.18);
        color: #f8fafc;
      }
      #alertsFullViewHeader {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        padding: 12px 16px;
        background: rgba(255, 255, 255, 0.05);
        border-bottom: 1px solid rgba(148, 163, 184, 0.25);
        font-weight: 700;
        font-size: 14px;
      }
      #alertsFullViewBody {
        padding: 14px 16px;
        overflow: auto;
        flex: 1;
      }
      #alertsFullViewBody table {
        width: 100%;
        border-collapse: collapse;
      }
      #alertsFullViewBody th,
      #alertsFullViewBody td {
        padding: 8px 10px;
        border-bottom: 1px solid rgba(148, 163, 184, 0.18);
        text-align: left;
        vertical-align: middle;
        white-space: nowrap;
      }
      #alertsFullViewBody td:last-child,
      #alertsFullViewBody th:last-child {
        white-space: normal;
      }
    `;
    document.head.appendChild(style);

    const modal = document.createElement("div");
    modal.id = "alertsFullViewModal";
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-label", "Critical Event Alerts Full View");
    modal.innerHTML = `
      <div id="alertsFullViewDialog">
        <div id="alertsFullViewHeader">
          <span>Critical Event Alerts Log — Full Popup View</span>
          <button type="button" class="btn" id="closeAlertsFullViewBtn" style="padding:4px 12px;font-size:12px;">Close</button>
        </div>
        <div id="alertsFullViewBody"></div>
      </div>
    `;
    document.body.appendChild(modal);

    const closeBtn = document.getElementById("closeAlertsFullViewBtn");
    closeBtn.addEventListener("click", () => modal.classList.remove("is-open"));
    modal.addEventListener("click", (ev) => {
      if (ev.target === modal) modal.classList.remove("is-open");
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && modal.classList.contains("is-open")) {
        modal.classList.remove("is-open");
      }
    });
  }

  function enhanceLog() {
    if (document.getElementById("criticalAlertsAccordionWrap")) return;
    const container = findAlertsContainer();
    if (!container) return;

    const tbl = container.querySelector("table");
    const tbody = tbl ? (tbl.tBodies[0] || tbl) : null;
    if (!tbl || !tbody) return;

    const rows = Array.from(tbody.querySelectorAll("tr")).filter(r => r.querySelectorAll("td").length >= 3);
    if (!rows.length) return;

    ensureFullViewModal();

    const enriched = rows.map((tr, idx) => {
      const cells = Array.from(tr.querySelectorAll("td"));
      const timeTxt = (cells[0] && cells[0].textContent) || "";
      const evtTxt = (cells[2] && cells[2].textContent) || "";
      const msgTxt = (cells[3] && cells[3].textContent) || cells.map(c => c.textContent).join(" ");
      const pct = parsePctFromRow(evtTxt, msgTxt);
      return { tr, cells, tKey: parseTimeKey(timeTxt), idx, evtTxt, pct };
    });

    enriched.sort((a, b) => (a.tKey - b.tKey) || (a.pct - b.pct) || (a.idx - b.idx));

    const headRow = tbl.tHead && tbl.tHead.rows[0] ? tbl.tHead.rows[0] : null;
    if (headRow && !headRow.querySelector(".alerts-pct-hdr")) {
      const th = document.createElement("th");
      th.className = "alerts-pct-hdr";
      th.textContent = "% Level";
      headRow.insertBefore(th, headRow.cells[Math.min(3, headRow.cells.length)]);
    }

    for (const item of enriched) {
      if (!item.tr.querySelector(".alerts-pct-cell")) {
        const td = document.createElement("td");
        td.className = "alerts-pct-cell";
        const widthPct = Math.max(8, Math.min(100, (item.pct / 100) * 100));
        td.innerHTML = `
          <div style="display:flex;align-items:center;gap:6px;min-width:96px;">
            <div style="flex:1;height:9px;border-radius:999px;background:rgba(15,23,42,0.75);border:1px solid rgba(148,163,184,0.3);overflow:hidden;">
              <div style="width:${widthPct.toFixed(0)}%;height:100%;background:${barColorForPct(item.pct, item.evtTxt)};border-radius:999px;"></div>
            </div>
            <span style="font-family:monospace;font-size:11px;font-weight:700;">${item.pct > 0 ? item.pct + "%" : "—"}</span>
          </div>
        `;
        item.tr.insertBefore(td, item.tr.cells[Math.min(3, item.tr.cells.length)]);
      }
      tbody.appendChild(item.tr);
    }

    const wrap = document.createElement("div");
    wrap.id = "criticalAlertsAccordionWrap";
    wrap.style.cssText = "margin:10px 0;border:1px solid var(--border, rgba(148,163,184,0.3));border-radius:12px;overflow:hidden;";

    const bar = document.createElement("div");
    bar.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:8px 12px;background:rgba(15,23,42,0.55);font-size:13px;font-weight:700;";
    bar.innerHTML = `
      <span>Critical Event Alerts Log (${enriched.length} events · Chronological)</span>
      <div style="display:flex;align-items:center;gap:6px;">
        <button type="button" class="btn primary" id="openAlertsFullViewBtn" style="padding:3px 10px;font-size:12px;">Full View</button>
        <button type="button" class="btn" id="toggleAlertsLogBtn" style="padding:3px 10px;font-size:12px;">Expand</button>
      </div>
    `;

    const bodyBox = document.createElement("div");
    bodyBox.id = "criticalAlertsAccordionBody";
    bodyBox.style.display = "none";

    container.parentNode.insertBefore(wrap, container);
    wrap.appendChild(bar);
    wrap.appendChild(bodyBox);
    bodyBox.appendChild(container);

    const toggleBtn = document.getElementById("toggleAlertsLogBtn");
    toggleBtn.addEventListener("click", () => {
      const isHidden = bodyBox.style.display === "none";
      bodyBox.style.display = isHidden ? "" : "none";
      toggleBtn.textContent = isHidden ? "Collapse" : "Expand";
    });

    const fullViewBtn = document.getElementById("openAlertsFullViewBtn");
    fullViewBtn.addEventListener("click", () => {
      const modal = document.getElementById("alertsFullViewModal");
      const modalBody = document.getElementById("alertsFullViewBody");
      if (!modal || !modalBody) return;
      modalBody.innerHTML = "";
      const clonedTable = tbl.cloneNode(true);
      modalBody.appendChild(clonedTable);
      modal.classList.add("is-open");
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", enhanceLog);
  } else {
    enhanceLog();
  }
})();
