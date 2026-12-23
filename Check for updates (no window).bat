@echo off
rem Lists which addons have updates, without opening the window.
cd /d "%~dp0"
py "%~dp0forever_addon_manager.py" --check
pause
