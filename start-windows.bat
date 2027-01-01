@echo off
cd /d "%~dp0"
where py >nul 2>&1
if %errorlevel% equ 0 (
    py -3 sony_gallery.py --desktop
) else (
    python sony_gallery.py --desktop
)
if errorlevel 1 pause
