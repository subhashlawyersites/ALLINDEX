# Excel Live Feed Setup (`D:\Fyers one book.xlsm`)

## 1. Download & Place the Workbook
1. Download `excel_feed/Fyers_one_book_template.xlsm` from the repository.
2. Place it on your Windows machine at `D:\Fyers one book.xlsm` (or update the workbook path in your script/config if placed elsewhere, and keep the exact filename `Fyers one book.xlsm` if your script checks open workbooks by name).
3. Ensure `Sheet1` exists with the expected cells (`A2` for `NSE:NIFTY50-INDEX`, `D2` for `NIFTY_2ND`, `A3` for `MCX:GOLDPETAL26DECFUT`).
4. If Excel prompts about macros or external links, enable content for trusted local files.

## 2. FYERS Authentication & Watchlist Alignment
1. Authenticate FYERS v3 via `https://allindex.onrender.com/fyers/login` so Supabase (`fyers_tokens`) holds a valid token for the current session (post `06:30 AM IST`).
2. Start your FYERS Trade application/session and verify the symbols/watchlist match the active instruments (`NSE:NIFTY50-INDEX`, `MCX:GOLDPETAL26DECFUT`, and any index/future symbols used).
3. If using a watchlist or script snippet, copy it to the clipboard and paste into the target sheet/cells in `D:\Fyers one book.xlsm` without altering target cell positions (`A2`, `D2`, `A3`).

## 3. Start WebSocket Writer & Push Live Excel State
1. Open PowerShell in `C:\AllIndicesBacktest` with `.venv` active.
2. Run `.\.venv\Scripts\python.exe nifty_spot_ws.py` so ticks write into `Sheet1` of `D:\Fyers one book.xlsm`.
3. Push/sync live sheet values to Render (`POST /api/excel-live/push`) so `/api/excel-live/state` shows `"live_status": "LIVE"` with non-zero prices.

## 4. Switch Feed Source on the Dashboard
- **Live Excel Feed (`EXCEL_FEED`):** Reads live Excel values pushed from `D:\Fyers one book.xlsm`.
- **Fyers API (`FYERS_API`):** Pulls live data directly through the authenticated FYERS session.
- **Local Cached (`LOCAL_CACHED`):** Uses cached/local 15m session data.