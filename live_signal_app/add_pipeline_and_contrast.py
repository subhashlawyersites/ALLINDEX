import datetime
import re
import shutil
from pathlib import Path

APP_PY = Path(r"C:\AllIndicesBacktest\live_signal_app\app.py")
BASE_HTML = Path(r"C:\AllIndicesBacktest\live_signal_app\templates\base.html")


def detect_live_pipeline_route() -> str:
    if APP_PY.exists():
        src = APP_PY.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r'@app\.route\(\s*["\']([^"\']+)["\'][^\)]*\)\s*(?:def\s+\w+\([^\)]*\):.*?)?live_pipeline\.html', src, re.DOTALL)
        if m:
            return m.group(1)
    return "/live-pipeline"


def main() -> None:
    if not BASE_HTML.exists():
        raise FileNotFoundError(f"Template not found: {BASE_HTML}")

    content = BASE_HTML.read_text(encoding="utf-8")
    route = detect_live_pipeline_route()

    contrast_fix_css = """
    /* High-contrast fix for meter buttons in both dark and light themes */
    .app-sidebar .live-meter-btn {
      color: #f8fafc;
      background: rgba(15, 23, 42, 0.72);
      border-color: rgba(226, 232, 240, 0.75);
    }
    html[data-theme="light"] .app-sidebar .live-meter-btn {
      color: #0f172a;
      background: rgba(255, 255, 255, 0.88);
      border-color: #334155;
      box-shadow: 0 2px 6px rgba(15, 23, 42, 0.16);
    }
    html[data-theme="light"] .app-sidebar .live-meter-btn:hover {
      color: #020617;
      background: #ffffff;
    }
    html[data-theme="light"] .app-sidebar .live-meter-dot {
      background: #0284c7;
      box-shadow: 0 0 6px rgba(2, 132, 199, 0.65);
    }
"""

    if "/* High-contrast fix for meter buttons in both dark and light themes */" not in content:
        idx = content.rfind("</style>")
        if idx == -1:
            raise RuntimeError("Could not find closing </style> tag in base.html")
        content = content[:idx] + contrast_fix_css + content[idx:]

    target_btn = '<a class="live-meter-btn" id="openRealPnlBtn" href="/real-pnl"><span class="live-meter-dot" aria-hidden="true"></span>Real P&amp;L</a>'
    pipeline_btn = f'<a class="live-meter-btn" id="openLivePipelineBtn" href="{route}"><span class="live-meter-dot" aria-hidden="true"></span>Live Pipeline</a>'

    if target_btn not in content:
        raise RuntimeError("Could not find openRealPnlBtn anchor in base.html")

    if 'id="openLivePipelineBtn"' not in content:
        content = content.replace(target_btn, target_btn + "\n                " + pipeline_btn, 1)

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = BASE_HTML.with_name(f"base.html.bak_{stamp}")
    shutil.copy2(BASE_HTML, backup_path)
    BASE_HTML.write_text(content, encoding="utf-8")

    print(f"Backup created: {backup_path}")
    print(f"Live Pipeline route used: {route}")
    print(f"Updated successfully: {BASE_HTML}")


if __name__ == "__main__":
    main()
