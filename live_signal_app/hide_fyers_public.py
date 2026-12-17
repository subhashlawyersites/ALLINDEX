import datetime
import re
import shutil
from pathlib import Path

APP_ROOT = Path(r"C:\AllIndicesBacktest\live_signal_app")
SKIP_DIRS = {"__pycache__", ".git", ".venv", "venv", "node_modules"}

REPLACEMENT_LABEL = "FAPI"
FYERS_WORD_RE = re.compile(r"\bFyers\b", re.IGNORECASE)
SKIP_TOKEN_RE = re.compile(r"(fyers_apiv3|https?://|/fyers|/auth|fyers_)", re.IGNORECASE)


def replace_outside_tags_html(html: str) -> tuple[str, int]:
    changes = 0

    def repl_attr(match: re.Match) -> str:
        nonlocal changes
        prefix = match.group(1)
        val = match.group(2)
        quote = match.group(3)
        if SKIP_TOKEN_RE.search(val):
            return match.group(0)
        new_val, n = FYERS_WORD_RE.subn(REPLACEMENT_LABEL, val)
        changes += n
        return f"{prefix}{quote}{new_val}{quote}"

    html = re.sub(
        r'\b(title|placeholder|aria-label|alt)\s*=\s*(["\'])(.*?)\2',
        repl_attr,
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )

    parts = re.split(
        r"(<script\b[^>]*>.*?</script>|<style\b[^>]*>.*?</style>)",
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    for i, part in enumerate(parts):
        if i % 2 == 1:
            continue
        tokens = re.split(r"(<[^>]+>)", part)
        for j, tok in enumerate(tokens):
            if not tok or tok.startswith("<"):
                continue
            new_tok, n = FYERS_WORD_RE.subn(REPLACEMENT_LABEL, tok)
            if n:
                tokens[j] = new_tok
                changes += n
        parts[i] = "".join(tokens)

    return "".join(parts), changes


def replace_js_ui_strings(js: str) -> tuple[str, int]:
    changes = 0

    def repl_str(match: re.Match) -> str:
        nonlocal changes
        quote = match.group(1)
        body = match.group(2)
        if SKIP_TOKEN_RE.search(body):
            return match.group(0)
        if re.search(r"[A-Za-z0-9_]*fyers[A-Za-z0-9_]*", body) and not re.search(
            r"\bFyers\b", body, re.IGNORECASE
        ):
            return match.group(0)
        new_body, n = FYERS_WORD_RE.subn(REPLACEMENT_LABEL, body)
        changes += n
        return f"{quote}{new_body}{quote}"

    js = re.sub(r'(["\'])((?:\\.|(?!\1)[^\\\r\n])*)\1', repl_str, js)
    return js, changes


def iter_target_files() -> list[Path]:
    files: list[Path] = []
    for sub in ("templates", "static"):
        base = APP_ROOT / sub
        if not base.exists():
            continue
        for p in base.rglob("*"):
            if not p.is_file():
                continue
            if any(part in SKIP_DIRS for part in p.parts):
                continue
            if ".bak_" in p.name:
                continue
            if p.suffix.lower() in {".html", ".js"}:
                files.append(p)
    return sorted(files)


def main() -> None:
    if not APP_ROOT.exists():
        raise FileNotFoundError(f"App root not found: {APP_ROOT}")

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    updated_count = 0
    total_replacements = 0

    for path in iter_target_files():
        original = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".html":
            updated, n = replace_outside_tags_html(original)
        else:
            updated, n = replace_js_ui_strings(original)

        if n > 0 and updated != original:
            bak = path.with_name(f"{path.name}.bak_{stamp}")
            shutil.copy2(path, bak)
            path.write_text(updated, encoding="utf-8")
            updated_count += 1
            total_replacements += n
            print(f"Updated {path.relative_to(APP_ROOT)} ({n} replacements) -> backup: {bak.name}")

    print(f"Done. Modified {updated_count} file(s), {total_replacements} total replacement(s).")


if __name__ == "__main__":
    main()
