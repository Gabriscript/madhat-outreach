@echo off
rem Opens the terminal menu (madhat_outreach.py) from this folder, so the relative paths resolve
cd /d "%~dp0"
venv\Scripts\python.exe madhat_outreach.py
rem keeps the window open on a crash, so the error can be read
if errorlevel 1 pause
