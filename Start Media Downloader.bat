@echo off
cd /d "%~dp0app"
if not exist "..\.venv\Scripts\pythonw.exe" ( echo Run setup.bat first. & pause & exit /b 1 )
start "" "..\.venv\Scripts\pythonw.exe" main.py
