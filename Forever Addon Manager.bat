@echo off
rem Starts Forever Addon Manager (needs Python 3 from python.org).
cd /d "%~dp0"
where pyw >nul 2>&1 && (start "" pyw "%~dp0forever_addon_manager.py" & exit /b)
where pythonw >nul 2>&1 && (start "" pythonw "%~dp0forever_addon_manager.py" & exit /b)
where py >nul 2>&1 && (py "%~dp0forever_addon_manager.py" & exit /b)
python "%~dp0forever_addon_manager.py"
if errorlevel 1 pause
