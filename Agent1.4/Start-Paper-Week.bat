@echo off
cd /d "%~dp0"
echo Agent 1.4 paper week
echo.
python tools\install_watchdog.py
echo.
start "" "http://127.0.0.1:8787/"
python main.py --config config.paper.yaml --no-browser
