import datetime
import re
import shutil
from pathlib import Path

INDEX_HTML = Path(r"C:\AllIndicesBacktest\live_signal_app\templates\index_page.html")


def remove_block(text: str, start_marker: str, end_marker: str) -> str:
    while True:
        s_idx = text.find(start_marker)
        if s_idx == -1:
            break
        e_idx = text.find(end_marker, s_idx + len(start_marker))
        if e_idx == -1:
            break
        end_pos = e_idx + len(end_marker)
        if text[end_pos:end_pos + 2] == "\r\n":
            end_pos += 2
        elif text[end_pos:end_pos + 1] == "\n":
            end_pos += 1
        text = text[:s_idx] + text[end_pos:]
    return text


def remove_section_by_id(text: str, section_id: str) -> str:
    pattern = re.compile(
        r'\s*<section\b[^>]*\bid=["\']' + re.escape(section_id) + r'["\'][^>]*>.*?</section>\s*',
        re.DOTALL,
    )
    return pattern.sub("\n", text)


def remove_script_by_id(text: str, script_id: str) -> str:
    pattern = re.compile(
        r'\s*<script\b[^>]*\bid=["\']' + re.escape(script_id) + r'["\'][^>]*>.*?</script>\s*',
        re.DOTALL,
    )
    return pattern.sub("\n", text)


def remove_style_by_id(text: str, style_id: str) -> str:
    pattern = re.compile(
        r'\s*<style\b[^>]*\bid=["\']' + re.escape(style_id) + r'["\'][^>]*>.*?</style>\s*',
        re.DOTALL,
    )
    return pattern.sub("\n", text)


def add_animation_false(text: str) -> str:
    def repl(match: re.Match) -> str:
        opts = match.group(1)
        if re.search(r'\banimation\s*:', opts):
            return match.group(0)
        stripped = opts.strip()
        if not stripped:
            return "{ animation: false }"
        return "{ animation: false, " + stripped.lstrip()

    return re.sub(
        r'options\s*:\s*\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}',
        lambda m: "options: " + repl(m),
        text,
    )


def main() -> None:
    if not INDEX_HTML.exists():
        raise FileNotFoundError(f"Template not found: {INDEX_HTML}")

    content = INDEX_HTML.read_text(encoding="utf-8")

    # 1. Remove glass telemetry cards, styles, and telemetry/observer scripts
    content = remove_block(content, "<!-- GLASS_MOVABLE_CARD_START -->", "<!-- GLASS_MOVABLE_CARD_END -->")
    content = remove_block(content, "<!-- CLEAN_SINGLE_METER_LOOP_START -->", "<!-- CLEAN_SINGLE_METER_LOOP_END -->")
    content = remove_section_by_id(content, "glassTelemetryCard")

    for sid in [
        "glassLiveBarReadoutStyle",
        "glassTelemetryMultiSyncStyle",
        "glassAirportBoardStyle",
    ]:
        content = remove_style_by_id(content, sid)

    for sc_id in [
        "glassTelemetryDefaultCollapsedScript",
        "glassDialEmbossMotionScript",
        "dialBlockStepCounterScript",
        "glassSignalFlapBoardScript",
        "glassTelemetryMultiSyncScript",
        "glassLiveBarReadoutScript",
        "glassLiveSpotBridgeScript",
    ]:
        content = remove_script_by_id(content, sc_id)

    # Remove standalone updateTradeSideMeters IIFE block if present
    content = re.sub(
        r'\s*<script>\s*\(\s*function\(\)\s*\{\s*const EXT_SCALE_MAX = 50;.*?</script>\s*',
        "\n",
        content,
        flags=re.DOTALL,
    )

    # Remove broad document-level MutationObserver that strips buttons on every mutation
    content = re.sub(
        r'\s*<script>\s*\(\s*function\s*\(\)\s*\{\s*if\s*\(window\.__stripCardButtonsForever\).*?</script>\s*',
        "\n",
        content,
        flags=re.DOTALL,
    )

    # 2. Disable Chart.js startup animations for faster single-pass rendering
    content = add_animation_false(content)

    # 3. Stagger secondary chart/analytics loads slightly after first paint
    startup_block = """  renderTargetProgressChart();
  loadSmaChart();
  reloadIndexAnalytics(1);"""
    staggered_block = """  renderTargetProgressChart();
  window.requestAnimationFrame(function() {
    window.setTimeout(function() {
      loadSmaChart();
      reloadIndexAnalytics(1);
    }, 60);
  });"""
    if startup_block in content:
        content = content.replace(startup_block, staggered_block, 1)

    # Collapse extra blank lines
    content = re.sub(r"\n{3,}", "\n\n", content)

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = INDEX_HTML.with_name(f"index_page.html.bak_{stamp}")
    shutil.copy2(INDEX_HTML, backup_path)
    INDEX_HTML.write_text(content, encoding="utf-8")

    print(f"Backup created: {backup_path}")
    print(f"Updated successfully: {INDEX_HTML}")


if __name__ == "__main__":
    main()
