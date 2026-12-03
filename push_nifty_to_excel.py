import os
import time
from pathlib import Path
from datetime import datetime
import win32com.client
from fyers_apiv3 import fyersModel

# 1. Load all .env files in C:\AllIndicesBacktest
for env_path in [Path("C:/AllIndicesBacktest/.env"), Path("C:/AllIndicesBacktest/live_signal_app/.env")]:
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                k, v = s.split("=", 1)
                os.environ[k.strip()] = v.strip().strip('"').strip("'")

client_id = (
    os.environ.get("FYERS_CLIENT_ID")
    or os.environ.get("FYERS_APP_ID")
    or ""
).strip()

raw_token = (
    os.environ.get("FYERS_ACCESS_TOKEN")
    or os.environ.get("FYERS_TOKEN")
    or ""
).strip()

# Strip "CLIENT_ID:" prefix if present, since fyers_apiv3 v3 takes raw JWT access_token
if ":" in raw_token:
    raw_token = raw_token.split(":", 1)[1].strip()

fyers = fyersModel.FyersModel(
    client_id=client_id,
    token=raw_token,
    is_async=False,
    log_path=""
)

EXCEL_PATH = r"D:\Fyers one book.xlsm"
SHEET_NAME = "Sheet1"
TARGET_CELL = "A2"  # Change to your desired cell

wb = win32com.client.GetObject(EXCEL_PATH)
sheet = wb.Worksheets(SHEET_NAME)

print(f"Streaming NIFTY 50 Spot LTP to '{EXCEL_PATH}' [{SHEET_NAME}!{TARGET_CELL}]. Press Ctrl+C to stop.")

while True:
    try:
        resp = fyers.quotes({"symbols": "NSE:NIFTY50-INDEX"})
        if resp.get("s") == "ok" and resp.get("d"):
            d0 = resp["d"][0] if isinstance(resp["d"], list) else resp["d"]
            ltp = d0.get("v", {}).get("lp")
            sheet.Range(TARGET_CELL).Value = ltp
            print(f"[{datetime.now().strftime('%H:%M:%S')}] NIFTY 50 Spot = {ltp}   ", end="\r")
        else:
            print("\nAPI Response:", resp)
    except Exception as e:
        print("\nError:", e)

    time.sleep(1)
