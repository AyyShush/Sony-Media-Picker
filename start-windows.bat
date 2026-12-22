@echo off
cd /d "%~dp0"
where py >nul 2>&1
if %errorlevel% equ 0 (
    py -3 sony_gallery.py
) else (
    python sony_gallery.py
)
if errorlevel 1 pause
