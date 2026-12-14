@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Start-App.ps1"
if errorlevel 1 (
    echo.
    echo Failed to start the application. Please check the error above.
    pause
)
