$root = "C:\AllIndicesBacktest"
$appDir = Join-Path $root "live_signal_app"
$venvPy = Join-Path $root ".venv\Scripts\python.exe"

Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$appDir'; & '$venvPy' app.py"
Start-Sleep -Seconds 2
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$root'; & '$venvPy' excel_live_feeder.py"

Write-Host "Started Flask (http://127.0.0.1:5055) and excel_live_feeder.py in separate windows." -ForegroundColor Green
