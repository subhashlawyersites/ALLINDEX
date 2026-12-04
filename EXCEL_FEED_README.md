# Excel Feed Guide

Workbook: D:\Fyers one book.xlsm (Sheet2)
Headers (Row 1): Exch (A), Symbol (B), LTP (J), NetChange (K), %Change (L), Open (M), High (N), Low (O), Previous Close (P)
Symbols: NIFTY, BANKNIFTY, FINNIFTY, GOLDPETAL (+ SENSEX when added to next row)

## Start Steps
1. Start FYERS Next and open D:\Fyers one book.xlsm on Sheet2 (paste/verify live rows if blank).
2. Terminal 1 (Flask): cd C:\AllIndicesBacktest\live_signal_app ; ..\.venv\Scripts\python.exe app.py
3. Terminal 2 (Feeder): cd C:\AllIndicesBacktest ; .\.venv\Scripts\python.exe excel_live_feeder.py
4. Browser (http://127.0.0.1:5055): Click Excel Feed under Connection, and pick Feed Slot if needed.

## Confirm Live
- Feeder prints: HTTP 200 | LIVE | {...}
- Flask logs: POST /api/excel-live/push HTTP/1.1 200 -

to restart everytime...

Open FYERS Next and D:\Fyers one book.xlsm (Sheet2) so live numbers are showing in Excel.

Paste this single line into your PowerShell terminal and press Enter:

PowerShell
cd C:\AllIndicesBacktest; .\start_all.ps1
(Notice there is no dot before start_all.ps1—it is .\start_all.ps1.)

Open [http://127.0.0.1:5055](http://127.0.0.1:5055) in your browser and click Excel Feed.

If you want to restart only Flask after a code change (without opening new windows), press Ctrl+C in the Flask window and run:

PowerShell
cd C:\AllIndicesBacktest\live_signal_app; ..\.venv\Scripts\python.exe app.py

To start  use command below after excel file prepared.


 cd C:\AllIndicesBacktest
Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd C:\AllIndicesBacktest; .\run_app.ps1"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd C:\AllIndicesBacktest; .\.venv\Scripts\python.exe excel_live_feeder.py"
