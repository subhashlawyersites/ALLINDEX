import os
import time
import threading
from pathlib import Path
from datetime import datetime
import pythoncom
import win32com.client
from fyers_apiv3.FyersWebsocket import data_ws

# 1. Load Fyers credentials: live_signal_app\.env FIRST, root .env SECOND
for env_path in [Path("C:/AllIndicesBacktest/live_signal_app/.env"), Path("C:/AllIndicesBacktest/.env")]:
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                k, v = s.split("=", 1)
                os.environ[k.strip()] = v.strip().strip('"').strip("'")

import sys
if r"C:\AllIndicesBacktest" not in sys.path:
    sys.path.insert(0, r"C:\AllIndicesBacktest")
if r"C:\AllIndicesBacktest\live_signal_app" not in sys.path:
    sys.path.insert(0, r"C:\AllIndicesBacktest\live_signal_app")
try:
    from live_signal_app.fyers_auth import load_access_token as _load_fyers_token
except Exception:
    _load_fyers_token = None

client_id = (os.environ.get("FYERS_CLIENT_ID") or os.environ.get("FYERS_APP_ID") or "").strip()
raw_token = (_load_fyers_token() if callable(_load_fyers_token) else "").strip() or (
    os.environ.get("FYERS_ACCESS_TOKEN") or os.environ.get("FYERS_TOKEN") or ""
).strip()
clean_token = raw_token.split(":", 1)[-1].strip() if raw_token.startswith(f"{client_id}:") and client_id else raw_token
access_token = f"{client_id}:{clean_token}" if (":" not in clean_token and client_id and clean_token) else clean_token

# 2. Initialize COM on main thread and attach to (or open) D:\Fyers one book.xlsm
pythoncom.CoInitialize()
EXCEL_PATH = r"D:\Fyers one book.xlsm"
BOOK_NAME = "Fyers one book.xlsm"
SHEET_NAME = "Sheet1"

CELL_MAP = {
    "NSE:NIFTY50-INDEX": "A2",       # Column A: NIFTY50 Index LTP
    "MCX:GOLDPETAL26DECFUT": "A3",   # Gold Petal Near Future LTP
}
NIFTY_SECOND_CELL = "D2"             # Column D: Second NIFTY 50 column (rounded spot)


def _second_nifty_value(ltp):
    try:
        return int(round(float(ltp)))
    except Exception:
        return ltp


try:
    xl = win32com.client.GetActiveObject("Excel.Application")
except Exception:
    xl = win32com.client.Dispatch("Excel.Application")
    xl.Visible = True

open_names = [b.Name for b in xl.Workbooks]
if BOOK_NAME in open_names:
    wb = xl.Workbooks(BOOK_NAME)
else:
    print(f"'{BOOK_NAME}' not in open workbooks ({open_names}). Opening {EXCEL_PATH}...", flush=True)
    wb = xl.Workbooks.Open(EXCEL_PATH)

sheet = wb.Worksheets(SHEET_NAME)
print("READY:", wb.Name, CELL_MAP, "NIFTY_2ND:", NIFTY_SECOND_CELL, flush=True)

latest_prices = {}
last_written = {}
ws_status = "CONNECTING..."


def onmessage(message):
    global ws_status
    ws_status = "LIVE"
    if isinstance(message, dict) and "symbol" in message and "ltp" in message:
        latest_prices[message["symbol"]] = message["ltp"]


def onerror(message):
    global ws_status
    ws_status = f"ERROR: {message}"
    print("WS Error:", message, flush=True)


def onclose(message):
    global ws_status
    ws_status = "DISCONNECTED"
    print("WS Closed:", message, flush=True)


def onopen():
    global ws_status
    ws_status = "CONNECTED"
    fyers.subscribe(symbols=list(CELL_MAP.keys()), data_type="SymbolUpdate")


fyers = data_ws.FyersDataSocket(
    access_token=access_token,
    log_path="",
    litemode=True,
    write_to_file=False,
    reconnect=True,
    on_connect=onopen,
    on_close=onclose,
    on_error=onerror,
    on_message=onmessage,
)

# 3. Run WebSocket in background thread and write to Excel on main thread
threading.Thread(target=fyers.connect, daemon=True).start()

while True:
    for sym, ltp in list(latest_prices.items()):
        if ltp is not None and ltp != last_written.get(sym):
            cell = CELL_MAP[sym]
            try:
                sheet.Range(cell).Value = ltp
                second_val = None
                if sym == "NSE:NIFTY50-INDEX":
                    second_val = _second_nifty_value(ltp)
                    sheet.Range(NIFTY_SECOND_CELL).Value = second_val
                last_written[sym] = ltp
                if second_val is not None:
                    print(
                        f"[{datetime.now().strftime('%H:%M:%S')}] {sym} = {ltp} -> {SHEET_NAME}!{cell} | "
                        f"NIFTY_2ND = {second_val} -> {SHEET_NAME}!{NIFTY_SECOND_CELL}",
                        flush=True,
                    )
                else:
                    print(f"[{datetime.now().strftime('%H:%M:%S')}] {sym} = {ltp} -> {SHEET_NAME}!{cell}", flush=True)
            except Exception:
                pass
    try:
        sheet.Range("B2").Value = datetime.now().strftime("%H:%M:%S")
        sheet.Range("C2").Value = ws_status
    except Exception:
        pass
    time.sleep(0.5)
