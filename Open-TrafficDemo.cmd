@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Start-App.ps1"
if errorlevel 1 (
    echo.
    echo Khong the khoi dong ung dung. Kiem tra lai loi o tren.
    pause
)
