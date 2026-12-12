# Excel Live Feed Setup (D:\Fyers one book.xlsm)

## 1. Local Machine & Workbook Placement
1. On your local Windows machine, place or keep the workbook at `D:\Fyers one book.xlsm` (using `excel_feed/Fyers_one_book_template.xlsm` from the repo as the reference template, keeping the exact name `Fyers one book.xlsm`).
2. Open `D:\Fyers one book.xlsm` in Microsoft Excel first and enable macros/content if prompted so COM sees the workbook open.

## 2. FYERS Trade & Watchlist Order (Tab A)
1. Start FYERS Trade / your trading terminal and verify or copy the scripts in this exact order on tab `A`:
   1. `NSE` | `NIFTY`
   2. `NSE` | `BANKNIFTY`
   3. `NSE` | `FINNIFTY`
   4. `MCX` | `GOLDPETAL`
   5. `MCX` | `GOLDM` (`05-JAN-2027`)
   6. `MCX` | `GOLD` (`05-FEB-2027`)
   7. `MCX` | `CRUDEOILM` (`18-DEC-2026`)
   8. `MCX` | `CRUDEOIL` (`18-DEC-2026`)
2. Link/copy or paste the scripts/watchlist into Excel as needed while keeping `Sheet1!A2`, `Sheet1!D2`, `Sheet1!A3`, and `[Sheet2]` aligned with your scripts.

## 3. Local Redirect URI & Port Check (:5000 vs :5055)
1. For local authentication against `run_app.ps1`, use `FYERS_REDIRECT_URI=[http://127.0.0.1:5000/fyers/callback](http://127.0.0.1:5000/fyers/callback)` (and update the FYERS app redirect URI to match while testing locally).
2. When switching back to Render (`[https://allindex.onrender.com](https://allindex.onrender.com)`), restore `FYERS_REDIRECT_URI=[https://allindex.onrender.com/fyers/callback](https://allindex.onrender.com/fyers/callback)` and log in via `/fyers/login` so Supabase (`fyers_tokens`) holds a fresh post-06:30 AM IST token.
3. Confirm the push URL in `excel_live_feeder.py` (`[http://127.0.0.1:5055/api/excel-live/push](http://127.0.0.1:5055/api/excel-live/push)` vs `[http://127.0.0.1:5000/api/excel-live/push](http://127.0.0.1:5000/api/excel-live/push)`) matches the port your local Flask app is listening on.

## 4. Start Local App & Excel Feeder
Run these commands in PowerShell from `C:\AllIndicesBacktest`:
- Stop any stale `python.exe` processes.
- Start `run_app.ps1` in its own PowerShell window.
- Start `excel_live_feeder.py` with `.\.venv\Scripts\python.exe` in its own PowerShell window after `D:\Fyers one book.xlsm` is open in Excel.

## 5. Switch Feed Source
- **Live Excel Feed (`EXCEL_FEED`):** Reads live Excel values pushed from `D:\Fyers one book.xlsm`.
- **Fyers API (`FYERS_API`):** Pulls live data directly through the authenticated FYERS session.
- **Local Cached (`LOCAL_CACHED`):** Uses cached/local 15m session data.
