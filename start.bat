@echo off
rem  start.bat            -> run with a console log window
rem  start.bat --hidden   -> run in the background (quit: Ctrl+Alt+Shift+F12)
cd /d "%~dp0"
if /i "%~1"=="--hidden" (
    start "" ".venv\Scripts\pythonw.exe" app.py
) else (
    ".venv\Scripts\python.exe" app.py %*
)
