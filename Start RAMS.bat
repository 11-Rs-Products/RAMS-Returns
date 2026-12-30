@echo off
rem Double-click to start RAMS on Windows.
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (python start.py) else (py -3 start.py)
if errorlevel 1 pause
