import datetime
import re
import shutil
from pathlib import Path

BASE_HTML = Path(r"C:\AllIndicesBacktest\live_signal_app\templates\base.html")

NEW_SIDEBAR_CSS = """    :root {
      --sidebar-w: 276px;
      --sidebar-collapsed-w: 54px;
      --ease-smooth: cubic-bezier(0.2, 0, 0, 1);
    }
    .sidebar-top-bar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 6px 14px;
      background: color-mix(in srgb, var(--panel) 84%, transparent);
      border-bottom: 1px solid color-mix(in srgb, var(--border) 75%, rgba(186, 230, 253, 0.25));
    }
    .sidebar-open-btn {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 5px 11px;
      border-radius: 9px;
      border: 1px solid rgba(125, 211, 252, 0.45);
      background: linear-gradient(145deg, #38bdf8, #0284c7);
      color: #ffffff;
      font-weight: 800;
      font-size: 0.8rem;
      cursor: pointer;
    }
    .app-sidebar {
      position: fixed;
      top: 0;
      left: 0;
      bottom: 0;
      width: var(--sidebar-w);
      z-index: 960;
      display: flex;
      flex-direction: column;
      background: color-mix(in srgb, var(--panel) 95%, var(--panel-2) 5%);
      backdrop-filter: blur(14px) saturate(135%);
      -webkit-backdrop-filter: blur(14px) saturate(135%);
      border-right: 1px solid var(--border);
      box-shadow: 8px 0 24px rgba(2, 6, 23, 0.35);
      transition: width 0.22s var(--ease-smooth), transform 0.22s var(--ease-smooth);
      will-change: width, transform;
    }
    .app-sidebar.is-collapsed {
      width: var(--sidebar-collapsed-w);
    }
    .sidebar-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 10px 12px;
      border-bottom: 1px solid var(--border);
      flex: 0 0 auto;
    }
    .sidebar-heading {
      font-size: 0.78rem;
      font-weight: 800;
      letter-spacing: 0.05em;
      text-transform: uppercase;
      color: var(--accent);
      white-space: nowrap;
      overflow: hidden;
    }
    .app-sidebar.is-collapsed .sidebar-heading,
    .app-sidebar.is-collapsed .sidebar-scroll {
      display: none;
    }
    .sidebar-scroll {
      flex: 1 1 auto;
      overflow-y: auto;
      overflow-x: hidden;
      -webkit-overflow-scrolling: touch;
      padding: 10px;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }
    .app-sidebar .nav-groups-wrap {
      display: flex;
      flex-direction: column;
      align-items: stretch;
      gap: 8px;
    }
    .app-sidebar .nav-group-box {
      display: flex;
      flex-direction: column;
      align-items: stretch;
      border-radius: 12px;
      padding: 6px;
    }
    .app-sidebar .nav-group-toggle {
      width: 100%;
      justify-content: space-between;
    }
    .app-sidebar .nav-group-box .grp-chev {
      transition: transform 0.2s var(--ease-smooth);
    }
    .app-sidebar .nav-group-box.is-group-collapsed .grp-chev {
      transform: rotate(-90deg);
    }
    .app-sidebar .nav-group-items {
      display: grid;
      grid-template-rows: 1fr;
      opacity: 1;
      transition: grid-template-rows 0.22s var(--ease-smooth), opacity 0.18s var(--ease-smooth);
    }
    .app-sidebar .nav-group-box.is-group-collapsed .nav-group-items {
      grid-template-rows: 0fr;
      opacity: 0;
    }
    .app-sidebar .nav-group-inner {
      min-height: 0;
      overflow: hidden;
      display: flex;
      flex-direction: column;
      gap: 6px;
      padding-top: 6px;
    }
    .app-sidebar .nav-group-box.is-group-collapsed .nav-group-inner {
      padding-top: 0;
      pointer-events: none;
    }
    .app-sidebar .nav {
      flex-direction: column;
      align-items: stretch;
      gap: 5px;
    }
    .app-sidebar .nav a,
    .app-sidebar .live-meter-btn,
    .app-sidebar .custom-odo-saffron-btn {
      width: 100%;
      justify-content: flex-start;
    }
    .app-sidebar .meta {
      flex-direction: column;
      align-items: stretch;
      gap: 6px;
    }
    .app-sidebar .meta .btn {
      width: 100%;
      text-align: left;
    }
    body.has-sidebar-desktop main,
    body.has-sidebar-desktop #morphStickyShell {
      margin-left: var(--sidebar-w);
      transition: margin-left 0.22s var(--ease-smooth);
    }
    body.has-sidebar-desktop.sidebar-is-collapsed main,
    body.has-sidebar-desktop.sidebar-is-collapsed #morphStickyShell {
      margin-left: var(--sidebar-collapsed-w);
    }
    @media (max-width: 900px) {
      body.has-sidebar-desktop main,
      body.has-sidebar-desktop #morphStickyShell,
      body.has-sidebar-desktop.sidebar-is-collapsed main,
      body.has-sidebar-desktop.sidebar-is-collapsed #morphStickyShell {
        margin-left: 0;
      }
      .app-sidebar {
        transform: translateX(-100%);
        width: min(290px, 86vw);
      }
      .app-sidebar.is-collapsed {
        width: min(290px, 86vw);
      }
      .app-sidebar.is-mobile-open {
        transform: translateX(0);
      }
    }"""

NEW_SIDEBAR_BLOCK = """  <div class="sidebar-top-bar">
    <button type="button" class="sidebar-open-btn" id="sidebarToggleBtn" aria-expanded="true" aria-controls="appSidebar">
      <span aria-hidden="true">&#9776;</span>
      <span id="sidebarToggleLabel">Sidebar</span>
    </button>
    <span class="muted" style="font-size:0.78rem;">{{ now_str }}</span>
  </div>
  </div>

  <aside id="appSidebar" class="app-sidebar is-collapsed" aria-label="Navigation and controls sidebar">
    <div class="sidebar-header">
      <span class="sidebar-heading">Controls &amp; Views</span>
      <button type="button" class="btn" id="sidebarCollapseBtn" title="Collapse/Expand sidebar" style="padding:3px 8px;font-size:0.76rem;">&#10095;</button>
    </div>

    <div class="sidebar-scroll" id="morphDrawerPanel">
      <div class="nav-groups-wrap">
        <div class="nav-group-box is-group-collapsed" data-nav-group="indices">
          <button type="button" class="nav-group-toggle" data-group-toggle="indices">
            <span>Indices</span>
            <span class="grp-chev">&#9662;</span>
          </button>
          <div class="nav-group-items">
            <div class="nav-group-inner">
              <nav class="nav" aria-label="Index and page views">
                <a href="/" class="{{ 'active' if active_nav == 'combined' else '' }}">Combined</a>
                <a href="/nifty50" class="{{ 'active' if active_nav == 'nifty50' else '' }}">NIFTY 50</a>
                <a href="/sensex" class="{{ 'active' if active_nav == 'sensex' else '' }}">SENSEX</a>
                <a href="/banknifty" class="{{ 'active' if active_nav == 'banknifty' else '' }}">BANKNIFTY</a>
                <a href="/finnifty" class="{{ 'active' if active_nav == 'finnifty' else '' }}">FINNIFTY</a>
              </nav>
            </div>
          </div>
        </div>

        <div class="nav-group-box is-group-collapsed" data-nav-group="account">
          <button type="button" class="nav-group-toggle" data-group-toggle="account">
            <span>Watch &amp; Auth</span>
            <span class="grp-chev">&#9662;</span>
          </button>
          <div class="nav-group-items">
            <div class="nav-group-inner">
              <nav class="nav" aria-label="Watchlist and authentication">
                <a href="/watchlist" class="{{ 'active' if active_nav == 'watchlist' else '' }}">Watchlist</a>
                <a href="/auth" class="{{ 'active' if active_nav == 'auth' else '' }}">Fyers Auth</a>
                <button id="sigDiagBtn" type="button" title="Test Fyers Auth, Live Feed, Supabase & Signal Engine" style="padding:6px 11px;border-radius:8px;border:1px solid rgba(148,163,184,.45);background:#0f172a;color:#f8fafc;font-weight:600;font-size:12.5px;cursor:pointer;white-space:nowrap;">&#128225; Signal Check</button>
              </nav>
            </div>
          </div>
        </div>

        <div class="nav-group-box is-group-collapsed" data-nav-group="meters">
          <button type="button" class="nav-group-toggle" data-group-toggle="meters">
            <span>Meters &amp; P&amp;L</span>
            <span class="grp-chev">&#9662;</span>
          </button>
          <div class="nav-group-items">
            <div class="nav-group-inner">
              <div class="meta">
                <a class="live-meter-btn charts-blink-btn" id="openChartsBtn" href="/odometer-charts" style="text-decoration:none;">Charts</a>
                <a class="live-meter-btn" id="openOdometerBtn" href="/odometer"><span class="live-meter-dot" aria-hidden="true"></span>Odometer</a>
                <a class="live-meter-btn" id="openManualOdometerBtn" href="/manual-odometer"><span class="live-meter-dot" aria-hidden="true"></span>Manual Odometer</a>
                <a class="custom-odo-saffron-btn" id="openCustomOdometerBtn" href="/custom-odometer"><span class="custom-odo-saffron-dot" aria-hidden="true"></span>Custom Odometer</a>
                <a class="live-meter-btn" id="openRealPnlBtn" href="/real-pnl"><span class="live-meter-dot" aria-hidden="true"></span>Real P&amp;L</a>
              </div>
            </div>
          </div>
        </div>

        <div class="nav-group-box is-group-collapsed" data-nav-group="session">
          <button type="button" class="nav-group-toggle" data-group-toggle="session">
            <span>Feed &amp; Alerts</span>
            <span class="grp-chev">&#9662;</span>
          </button>
          <div class="nav-group-items">
            <div class="nav-group-inner">
              <div class="meta">
                <span class="badge {{ 'good' if fyers_status and fyers_status.connected else 'warn' }}" id="fyersBadge">
                  Fyers: {{ 'CONNECTED' if fyers_status and fyers_status.connected else 'OFFLINE/CSV' }}
                </span>
                <span class="badge good" id="liveStreamBadge">STREAM: LIVE</span>
                <span>{{ now_str }}</span>
                <button class="btn" type="button" onclick="reconnectFyers()">Connect / Reconnect</button>
                <button class="btn" type="button" id="manualRefreshBtn" onclick="window.triggerLivePoll && window.triggerLivePoll()">Refresh Now</button>
                <button class="btn" type="button" id="soundBtn" onclick="toggleSound()">Sound: ON</button>
                <button class="btn" type="button" id="popupBtn" onclick="requestPopupPermission()">Popups: CHECK</button>
                <button class="btn" type="button" onclick="triggerTestAlert()">Test Alert</button>
                <button class="btn" type="button" onclick="toggleTheme()">Theme</button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </aside>

  <script>
    (() => {
      if (window.__sidebarNavInit) return;
      window.__sidebarNavInit = true;

      const body = document.body;
      const sidebar = document.getElementById("appSidebar");
      const toggleBtn = document.getElementById("sidebarToggleBtn");
      const collapseBtn = document.getElementById("sidebarCollapseBtn");
      const backdrop = document.getElementById("morphDrawerBackdrop");

      body.classList.add("has-sidebar-desktop");

      // Default collapsed on page load so page/screen visibility stays clean
      let collapsed = true;
      let mobileOpen = false;

      function isMobile() {
        return window.innerWidth <= 900;
      }

      function applySidebarState() {
        if (!sidebar) return;
        if (isMobile()) {
          sidebar.classList.remove("is-collapsed");
          body.classList.remove("sidebar-is-collapsed");
          sidebar.classList.toggle("is-mobile-open", mobileOpen);
          if (backdrop) backdrop.classList.toggle("is-open", mobileOpen);
          if (toggleBtn) toggleBtn.setAttribute("aria-expanded", mobileOpen ? "true" : "false");
        } else {
          mobileOpen = false;
          sidebar.classList.remove("is-mobile-open");
          if (backdrop) backdrop.classList.remove("is-open");
          sidebar.classList.toggle("is-collapsed", collapsed);
          body.classList.toggle("sidebar-is-collapsed", collapsed);
          if (collapseBtn) collapseBtn.innerHTML = collapsed ? "&#10095;" : "&#10094;";
          if (toggleBtn) toggleBtn.setAttribute("aria-expanded", collapsed ? "false" : "true");
        }
      }

      function setCollapsed(nextCollapsed) {
        if (isMobile()) {
          mobileOpen = !nextCollapsed;
        } else {
          collapsed = Boolean(nextCollapsed);
        }
        applySidebarState();
      }

      function toggleSidebar() {
        if (isMobile()) {
          mobileOpen = !mobileOpen;
        } else {
          collapsed = !collapsed;
        }
        applySidebarState();
      }

      if (toggleBtn) {
        toggleBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          toggleSidebar();
        });
      }

      if (collapseBtn) {
        collapseBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          collapsed = !collapsed;
          applySidebarState();
        });
      }

      // Collapse sidebar when touching/clicking outside sidebar and toggle button
      document.addEventListener("pointerdown", (e) => {
        const target = e.target;
        if (!target) return;
        if (sidebar && sidebar.contains(target)) return;
        if (toggleBtn && toggleBtn.contains(target)) return;
        if (isMobile()) {
          if (mobileOpen) setCollapsed(true);
        } else {
          if (!collapsed) setCollapsed(true);
        }
      }, { passive: true });

      if (backdrop) {
        backdrop.addEventListener("click", () => {
          mobileOpen = false;
          applySidebarState();
        });
      }

      // Accordion behavior: all groups start collapsed; opening one collapses other groups
      const groupBoxes = Array.from(document.querySelectorAll("[data-nav-group] .nav-group-box")).length
        ? Array.from(document.querySelectorAll(".nav-group-box"))
        : Array.from(document.querySelectorAll("[data-nav-group]"));

      groupBoxes.forEach((box) => box.classList.add("is-group-collapsed"));

      document.querySelectorAll("[data-group-toggle]").forEach((btn) => {
        btn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          const box = btn.closest(".nav-group-box");
          if (!box) return;
          const willOpen = box.classList.contains("is-group-collapsed");
          groupBoxes.forEach((other) => {
            if (other !== box) other.classList.add("is-group-collapsed");
          });
          box.classList.toggle("is-group-collapsed", !willOpen);
        });
      });

      window.addEventListener("resize", applySidebarState, { passive: true });
      applySidebarState();
    })();
  </script>"""


def main() -> None:
    if not BASE_HTML.exists():
        raise FileNotFoundError(f"Template not found: {BASE_HTML}")

    content = BASE_HTML.read_text(encoding="utf-8")

    css_pattern = re.compile(
        r"[ \t]*:root\s*\{\s*--sidebar-w:.*?\n[ \t]*\}[ \t]*\n",
        re.DOTALL,
    )
    body_pattern = re.compile(
        r'[ \t]*<div class="sidebar-top-bar">.*?<script>\s*\(\(\)\s*=>\s*\{\s*if\s*\(window\.__sidebarNavInit\).*?</script>',
        re.DOTALL,
    )

    css_matches = list(css_pattern.finditer(content))
    body_matches = list(body_pattern.finditer(content))

    if len(css_matches) != 1 or len(body_matches) != 1:
        raise RuntimeError(
            f"Expected 1 CSS block and 1 sidebar block, found css={len(css_matches)}, body={len(body_matches)}. "
            "No file was modified."
        )

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = BASE_HTML.with_name(f"base.html.bak_{stamp}")
    shutil.copy2(BASE_HTML, backup_path)

    updated = css_pattern.sub(NEW_SIDEBAR_CSS + "\n", content, count=1)
    updated = body_pattern.sub(NEW_SIDEBAR_BLOCK, updated, count=1)
    BASE_HTML.write_text(updated, encoding="utf-8")

    print(f"Backup created: {backup_path}")
    print(f"Updated successfully: {BASE_HTML}")


if __name__ == "__main__":
    main()
