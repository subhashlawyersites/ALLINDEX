import json
import time
from urllib import request

import pythoncom
import win32com.client

ENDPOINT = "http://127.0.0.1:5055/api/excel-live/push"
BOOK_NAME = "Fyers one book.xlsm"
WORKBOOK_PATH = r"D:\Fyers one book.xlsm"
SHEET_NAME = "Sheet2"

SYMBOL_META = {
    "NIFTY": ("NIFTY50", "INDEX", "NSE:NIFTY50-INDEX"),
    "NIFTY 50": ("NIFTY50", "INDEX", "NSE:NIFTY50-INDEX"),
    "NIFTY50": ("NIFTY50", "INDEX", "NSE:NIFTY50-INDEX"),
    "BANKNIFTY": ("BANKNIFTY", "INDEX", "NSE:NIFTYBANK-INDEX"),
    "FINNIFTY": ("FINNIFTY", "INDEX", "NSE:FINNIFTY-INDEX"),
    "SENSEX": ("SENSEX", "INDEX", "BSE:SENSEX-INDEX"),
    "GOLDPETAL": ("GOLDPETAL", "NEAR_FUTURE", "MCX:GOLDPETAL"),
}

_PREV = {}
_TICKS = {}
_EXCEL = None


def _num(v):
    try:
        if v is None or v == "" or str(v).strip() in ("#N/A", "N/A", "nan", "NaN"):
            return 0.0
        return float(str(v).replace(",", "").strip())
    except Exception:
        return 0.0


def _text(v):
    return "" if v is None else str(v).strip()


def _get_sheet():
    global _EXCEL
    pythoncom.CoInitialize()
    try:
        if _EXCEL is None:
            _EXCEL = win32com.client.GetActiveObject("Excel.Application")
        for wb in _EXCEL.Workbooks:
            if str(wb.Name or "").lower() == BOOK_NAME.lower():
                return wb.Worksheets(SHEET_NAME)
        raise RuntimeError(f"Workbook '{BOOK_NAME}' is not open in Excel")
    except Exception:
        _EXCEL = None
        raise


def _read_table(ws, retries=4):
    last = None
    for i in range(retries):
        try:
            used = ws.UsedRange
            max_r = max(int(used.Row + used.Rows.Count - 1), 6)
            max_c = max(int(used.Column + used.Columns.Count - 1), 20)
            vals = ws.Range(ws.Cells(1, 1), ws.Cells(max_r, max_c)).Value
            return vals or ()
        except Exception as exc:
            last = exc
            time.sleep(0.08 * (i + 1))
    raise last


def _item(sym_key, category, segment, cell_ref, row_map):
    ltp = _num(row_map.get("ltp"))
    prev_close = _num(row_map.get("previous close")) or ltp
    open_p = _num(row_map.get("open")) or ltp
    high_p = _num(row_map.get("high")) or ltp
    low_p = _num(row_map.get("low")) or ltp
    net_chg = _num(row_map.get("netchange"))
    pct_chg = _num(row_map.get("%change"))

    prev = _PREV.get(sym_key, ltp)
    delta = round(ltp - prev, 2) if (ltp > 0 and prev > 0) else 0.0
    if ltp > 0 and prev > 0 and ltp != prev:
        _TICKS[sym_key] = _TICKS.get(sym_key, 0) + 1
    _PREV[sym_key] = ltp

    return {
        "category": category,
        "symbol": sym_key,
        "segment": segment,
        "cell_ref": cell_ref,
        "ltp": ltp,
        "open": open_p,
        "high": high_p,
        "low": low_p,
        "prev_close": prev_close,
        "net_change": net_chg,
        "pct_change": pct_chg,
        "prev_ltp": prev,
        "tick_delta": delta,
        "tick_count": _TICKS.get(sym_key, 0),
        "vwap": ltp,
    }


def push_once():
    ws = _get_sheet()
    grid = _read_table(ws)
    if not grid or len(grid) < 2:
        raise RuntimeError("No data rows found in sheet")

    headers = [_text(h).lower() for h in grid[0]]
    col_idx = {h: idx for idx, h in enumerate(headers) if h}
    sym_col = col_idx.get("symbol", 1)
    exch_col = col_idx.get("exch", 0)
    ltp_col = col_idx.get("ltp", 9)

    items = []
    summary = {}

    for r_offset, row in enumerate(grid[1:], start=2):
        if not row or len(row) <= sym_col:
            continue
        raw_sym = _text(row[sym_col]).upper()
        if not raw_sym:
            continue

        row_map = {
            h: row[c_i]
            for h, c_i in col_idx.items()
            if c_i < len(row)
        }
        ltp = _num(row[ltp_col] if ltp_col < len(row) else 0)
        exch = _text(row[exch_col] if exch_col < len(row) else "").upper()
        strike_val = _num(row_map.get("strikeprice") or row_map.get("strike"))
        op_type = _text(row_map.get("optype") or row_map.get("option_type")).upper()
        is_option_or_nfo = (exch == "NFO") or (strike_val > 0) or (op_type in ("CE", "PE"))

        base_sym = raw_sym.replace(" ", "")
        if base_sym in ("NIFTY", "NIFTY50") and is_option_or_nfo:
            strike_part = str(int(strike_val)) if strike_val > 0 and strike_val.is_integer() else (str(strike_val) if strike_val > 0 else "")
            opt_part = op_type if op_type in ("CE", "PE") else ""
            suffix = "_".join(p for p in (strike_part, opt_part, f"R{r_offset}") if p)
            sym_key = f"NIFTY_OPT_{suffix}"
            meta_cat = "OPTION"
            meta_seg = f"{exch or 'NFO'}:{base_sym} {strike_part} {opt_part}".strip()
        else:
            meta_cat, meta_seg = ("INDEX", f"{exch}:{base_sym}" if exch else base_sym)
            sym_key = base_sym
            if raw_sym in SYMBOL_META:
                sym_key, meta_cat, meta_seg = SYMBOL_META[raw_sym]

        if ltp <= 0:
            continue

        items.append(_item(sym_key, meta_cat, f"{meta_seg} (Row {r_offset})", f"Row {r_offset}", row_map))
        summary[sym_key] = ltp

    if not items:
        raise RuntimeError("No positive LTP rows found yet in Excel")

    payload = {
        "source": "EXCEL",
        "workbook": WORKBOOK_PATH,
        "sheet": SHEET_NAME,
        "heartbeat": time.strftime("%H:%M:%S"),
        "live_status": "LIVE",
        "items": items,
    }

    req = request.Request(
        ENDPOINT,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with request.urlopen(req, timeout=5) as resp:
        return resp.status, summary


if __name__ == "__main__":
    print(f"Feeder -> {ENDPOINT} | {WORKBOOK_PATH} [{SHEET_NAME}]", flush=True)
    while True:
        try:
            st, summary = push_once()
            print(f"HTTP {st} | LIVE | {summary}", flush=True)
        except Exception as exc:
            print(f"Waiting/COM retry: {exc}", flush=True)
        time.sleep(0.5)

