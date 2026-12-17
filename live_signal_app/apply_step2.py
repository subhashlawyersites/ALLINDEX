import datetime
import re
import shutil
from pathlib import Path

BASE_HTML = Path(r"C:\AllIndicesBacktest\live_signal_app\templates\base.html")

REPLACEMENT_BLOCK = """  <div class="sidebar-top-bar">
    <button type="button" class="sidebar-open-btn" id="sidebarToggleBtn" aria-expanded="true" aria-controls="appSidebar">
      <span aria-hidden="true">&#9776;</span>
      <span id="sidebarToggleLabel">Sidebar</span>
    </button>
    <span class="muted" style="font-size:0.78rem;">{{ now_str }}</span>
  </div>
  </div>

  <aside id="appSidebar" class="app-sidebar" aria-label="Navigation and controls sidebar">
    <div class="sidebar-header">
      <span class="sidebar-heading">Controls &amp; Views</span>
      <button type="button" class="btn" id="sidebarCollapseBtn" title="Collapse/Expand sidebar" style="padding:3px 8px;font-size:0.76rem;">&#10094;</button>
    </div>

    <div class="sidebar-scroll" id="morphDrawerPanel">
      <div class="nav-groups-wrap">
        <div class="nav-group-box" data-nav-group="indices">
          <button type="button" class="nav-group-toggle" data-group-toggle="indices">
            <span>Indices</span>
            <span class="grp-chev">&#9662;</span>
          </button>
          <div class="nav-group-items">
            <nav class="nav" aria-label="Index and page views">
              <a href="/" class="{{ 'active' if active_nav == 'combined' else '' }}">Combined</a>
              <a href="/nifty50" class="{{ 'active' if active_nav == 'nifty50' else '' }}">NIFTY 50</a>
              <a href="/sensex" class="{{ 'active' if active_nav == 'sensex' else '' }}">SENSEX</a>
              <a href="/banknifty" class="{{ 'active' if active_nav == 'banknifty' else '' }}">BANKNIFTY</a>
              <a href="/finnifty" class="{{ 'active' if active_nav == 'finnifty' else '' }}">FINNIFTY</a>
            </nav>
          </div>
        </div>

        <div class="nav-group-box" data-nav-group="account">
          <button type="button" class="nav-group-toggle" data-group-toggle="account">
            <span>Watch &amp; Auth</span>
            <span class="grp-chev">&#9662;</span>
          </button>
          <div class="nav-group-items">
            <nav class="nav" aria-label="Watchlist and authentication">
              <a href="/watchlist" class="{{ 'active' if active_nav == 'watchlist' else '' }}">Watchlist</a>
              <a href="/auth" class="{{ 'active' if active_nav == 'auth' else '' }}">Fyers Auth</a>
              <button id="sigDiagBtn" type="button" title="Test Fyers Auth, Live Feed, Supabase & Signal Engine" style="padding:6px 11px;border-radius:8px;border:1px solid rgba(148,163,184,.45);background:#0f172a;color:#f8fafc;font-weight:600;font-size:12.5px;cursor:pointer;white-space:nowrap;">&#128225; Signal Check</button>
            </nav>
          </div>
        </div>

        <div class="nav-group-box" data-nav-group="meters">
          <button type="button" class="nav-group-toggle" data-group-toggle="meters">
            <span>Meters &amp; P&amp;L</span>
            <span class="grp-chev">&#9662;</span>
          </button>
          <div class="nav-group-items">
            <div class="meta">
              <a class="live-meter-btn charts-blink-btn" id="openChartsBtn" href="/odometer-charts" style="text-decoration:none;">Charts</a>
              <a class="live-meter-btn" id="openOdometerBtn" href="/odometer"><span class="live-meter-dot" aria-hidden="true"></span>Odometer</a>
              <a class="live-meter-btn" id="openManualOdometerBtn" href="/manual-odometer"><span class="live-meter-dot" aria-hidden="true"></span>Manual Odometer</a>
              <a class="custom-odo-saffron-btn" id="openCustomOdometerBtn" href="/custom-odometer"><span class="custom-odo-saffron-dot" aria-hidden="true"></span>Custom Odometer</a>
              <a class="live-meter-btn" id="openRealPnlBtn" href="/real-pnl"><span class="live-meter-dot" aria-hidden="true"></span>Real P&amp;L</a>
            </div>
          </div>
        </div>

        <div class="nav-group-box" data-nav-group="session">
          <button type="button" class="nav-group-toggle" data-group-toggle="session">
            <span>Feed &amp; Alerts</span>
            <span class="grp-chev">&#9662;</span>
          </button>
          <div class="nav-group-items">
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

      const COLLAPSE_KEY = "allindex_sidebar_collapsed";
      let collapsed = localStorage.getItem(COLLAPSE_KEY) === "1";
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

      function toggleSidebar() {
        if (isMobile()) {
          mobileOpen = !mobileOpen;
        } else {
          collapsed = !collapsed;
          localStorage.setItem(COLLAPSE_KEY, collapsed ? "1" : "0");
        }
        applySidebarState();
      }

      if (toggleBtn) toggleBtn.addEventListener("click", (e) => { e.stopPropagation(); toggleSidebar(); });
      if (collapseBtn) collapseBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        collapsed = !collapsed;
        localStorage.setItem(COLLAPSE_KEY, collapsed ? "1" : "0");
        applySidebarState();
      });

      if (backdrop) {
        backdrop.addEventListener("click", () => {
          mobileOpen = false;
          applySidebarState();
        });
      }

      document.querySelectorAll("[data-group-toggle]").forEach((btn) => {
        const grp = btn.getAttribute("data-group-toggle") || "";
        const box = btn.closest(".nav-group-box");
        const savedGrp = grp ? localStorage.getItem("nav_grp_" + grp) : null;
        if (box && savedGrp === "1") box.classList.add("is-group-collapsed");

        btn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          if (!box) return;
          const next = !box.classList.contains("is-group-collapsed");
          box.classList.toggle("is-group-collapsed", next);
          if (grp) localStorage.setItem("nav_grp_" + grp, next ? "1" : "0");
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

    pattern = re.compile(
        r'[ \t]*<header\b[^>]*\bid=["\']morphMainHeader["\'][^>]*>.*?</header>\s*</div>\s*<script>\s*\(\(\)\s*=>\s*\{\s*if\s*\(window\.__morphNavInit\).*?</script>',
        re.DOTALL,
    )

    matches = list(pattern.finditer(content))
    if len(matches) != 1:
        raise RuntimeError(
            f"Expected exactly 1 target block in {BASE_HTML}, found {len(matches)}. "
            "No file was modified."
        )

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = BASE_HTML.with_name(f"base.html.bak_{stamp}")
    shutil.copy2(BASE_HTML, backup_path)

    updated = pattern.sub(REPLACEMENT_BLOCK, content, count=1)
    BASE_HTML.write_text(updated, encoding="utf-8")

    print(f"Backup created: {backup_path}")
    print(f"Updated successfully: {BASE_HTML}")


if __name__ == "__main__":
    main()
