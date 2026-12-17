import datetime
import re
import shutil
from pathlib import Path

BASE_HTML = Path(r"C:\AllIndicesBacktest\live_signal_app\templates\base.html")

SPOTLIGHT_CSS = """
    /* Connection spotlights & compact labels in #feedSourceGroup */
    @keyframes connSpotlightPulse {
      0%, 100% {
        opacity: 1;
        transform: scale(1);
        box-shadow: 0 0 0 2px rgba(74, 222, 128, 0.35), 0 0 10px #22c55e;
      }
      50% {
        opacity: 0.32;
        transform: scale(0.82);
        box-shadow: 0 0 0 1px rgba(74, 222, 128, 0.15), 0 0 3px #22c55e;
      }
    }
    #feedSourceGroup .feed-src-btn {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 2px 7px !important;
      font-size: 0.74rem !important;
      line-height: 1.15;
    }
    #feedSourceGroup .conn-spotlight {
      width: 7px;
      height: 7px;
      border-radius: 999px;
      background: rgba(148, 163, 184, 0.35);
      box-shadow: none;
      flex: 0 0 auto;
    }
    #feedSourceGroup .feed-src-btn.active .conn-spotlight,
    #feedSourceGroup .feed-src-btn.primary .conn-spotlight {
      background: #4ade80;
      animation: connSpotlightPulse 1.05s ease-in-out infinite;
    }
"""

NEW_FEED_SOURCE_GROUP = """    <div class="feed-group" id="feedSourceGroup">
      <span class="muted" style="font-size:0.76rem;">Connection:</span>
      <button type="button" class="btn feed-src-btn" data-feed-source="LOCAL_CACHED" onclick="window.switchFeedSource('LOCAL_CACHED')"><span class="conn-spotlight" data-spotlight-for="LOCAL_CACHED" aria-hidden="true"></span><span>Cache</span></button>
      <button type="button" class="btn feed-src-btn primary active" data-feed-source="FYERS_API" onclick="window.switchFeedSource('FYERS_API')" data-lock-until="1797519223610"><span class="conn-spotlight" data-spotlight-for="FYERS_API" aria-hidden="true"></span><span>API</span></button>
      <button type="button" class="btn feed-src-btn" data-feed-source="EXCEL_FEED" onclick="window.switchFeedSource('EXCEL_FEED')"><span class="conn-spotlight" data-spotlight-for="EXCEL_FEED" aria-hidden="true"></span><span>RTD</span></button>
    </div>"""

SPOTLIGHT_SYNC_SCRIPT = """
<script>
(function() {
  function syncConnectionSpotlights() {
    var btns = document.querySelectorAll("#feedSourceGroup [data-feed-source]");
    var activeBtn = null;
    btns.forEach(function(b) {
      if (b.classList.contains("active") || b.classList.contains("primary")) {
        activeBtn = b;
      }
    });
    btns.forEach(function(b) {
      var isOn = (b === activeBtn);
      b.classList.toggle("active", isOn);
      b.classList.toggle("primary", isOn);
    });
  }

  document.addEventListener("DOMContentLoaded", function() {
    syncConnectionSpotlights();
    var grp = document.getElementById("feedSourceGroup");
    if (grp && typeof MutationObserver !== "undefined") {
      var obs = new MutationObserver(syncConnectionSpotlights);
      obs.observe(grp, { attributes: true, subtree: true, attributeFilter: ["class"] });
    }
    setInterval(syncConnectionSpotlights, 1000);
  });
})();
</script>
"""


def main() -> None:
    if not BASE_HTML.exists():
        raise FileNotFoundError(f"Template not found: {BASE_HTML}")

    content = BASE_HTML.read_text(encoding="utf-8")

    grp_pattern = re.compile(
        r'[ \t]*<div\b[^>]*\bid=["\']feedSourceGroup["\'][^>]*>.*?</div>',
        re.DOTALL,
    )
    grp_matches = list(grp_pattern.finditer(content))
    if len(grp_matches) != 1:
        raise RuntimeError(f"Expected 1 #feedSourceGroup block, found {len(grp_matches)}. No file modified.")

    if "/* Connection spotlights & compact labels in #feedSourceGroup */" not in content:
        style_end = content.rfind("</style>")
        if style_end == -1:
            raise RuntimeError("Could not find closing </style> tag in base.html.")
        content = content[:style_end] + SPOTLIGHT_CSS + content[style_end:]

    content = grp_pattern.sub(NEW_FEED_SOURCE_GROUP, content, count=1)

    if "syncConnectionSpotlights" not in content:
        body_end = content.rfind("</body>")
        if body_end != -1:
            content = content[:body_end] + SPOTLIGHT_SYNC_SCRIPT + content[body_end:]
        else:
            content = content + SPOTLIGHT_SYNC_SCRIPT

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = BASE_HTML.with_name(f"base.html.bak_{stamp}")
    shutil.copy2(BASE_HTML, backup_path)
    BASE_HTML.write_text(content, encoding="utf-8")

    print(f"Backup created: {backup_path}")
    print(f"Updated successfully: {BASE_HTML}")


if __name__ == "__main__":
    main()
