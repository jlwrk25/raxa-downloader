@echo off
rem Sites change often. If a site stops working, run this to get the newest yt-dlp.
cd /d "%~dp0"
".venv\Scripts\python.exe" -m pip install --upgrade "yt-dlp[default]"
pause
