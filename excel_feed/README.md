# Excel Live Feed Setup (`D:\Fyers one book.xlsm`)

## 1. Download & Place the Workbook
1. Download `excel_feed/Fyers_one_book_template.xlsm` from the repository and place it on your Windows machine at `D:\Fyers one book.xlsm` (keep the name `Fyers one book.xlsm` to match open-workbook checks).
2. Open Excel and ensure `Sheet1` is present (and enable macros/content if prompted).

## 2. Terminal Watchlist Order (Tab `A`)
Keep or copy the scripts in this exact order:
1. `NSE` | `NIFTY`
2. `NSE` | `BANKNIFTY`
3. `NSE` | `FINNIFTY`
4. `MCX` | `GOLDPETAL`
5. `MCX` | `GOLDM` (`05-JAN-2027`)
6. `MCX` | `GOLD` (`05-FEB-2027`)
7. `MCX` | `CRUDEOILM` (`18-DEC-2026`)
8. `MCX` | `CRUDEOIL` (`18-DEC-2026`)

## 3. Authenticate, Run WebSocket & Push to Render
1. Authenticate FYERS v3 via `https://allindex.onrender.com/fyers/login` so Supabase (`fyers_tokens`) holds a valid token for the current session (post `06:30 AM IST`).
2. Start your trading terminal/session, inspect or update the watchlist in the order above, copy/paste into Excel as needed, and keep `Sheet1!A2`, `Sheet1!D2`, and `Sheet1!A3` aligned for `nifty_spot_ws.py`.
3. Run `nifty_spot_ws.py` locally to update `D:\Fyers one book.xlsm`, and push updates to `POST /api/excel-live/push` so `/api/excel-live/state` reports `"LIVE"`.
4. Switch the dashboard feed source between `EXCEL_FEED`, `FYERS_API`, and `LOCAL_CACHED` via the UI or `/api/feed/source`.
