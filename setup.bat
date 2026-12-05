@echo off
setlocal
cd /d "%~dp0"
title RaXa Downloader setup
echo === RaXa Downloader setup ===
echo.

rem ---- 1. Python ----
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY ( where python >nul 2>nul && set "PY=python" )
if not defined PY (
  echo Python was not found. Installing Python 3.12 with winget...
  winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
  set "PY=py -3"
  where py >nul 2>nul || (
    echo.
    echo Python was installed, but this window can't see it yet.
    echo Close this window and run setup.bat again.
    pause & exit /b 1
  )
)

rem ---- 2. Private Python environment + packages ----
if not exist ".venv\Scripts\python.exe" (
  echo Creating the app's Python environment...
  %PY% -m venv .venv || ( echo Could not create the environment. & pause & exit /b 1 )
)
echo Installing yt-dlp and the app window...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install --upgrade -r requirements.txt || ( echo Package install failed. & pause & exit /b 1 )

rem ---- 3. ffmpeg (joins video+audio, converts to mp3) ----
if not exist "ffmpeg\bin\ffmpeg.exe" (
  where ffmpeg >nul 2>nul && goto :ffmpeg_done
  echo Downloading ffmpeg...
  powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$ErrorActionPreference='Stop'; $u='https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip';" ^
    "Invoke-WebRequest $u -OutFile ffmpeg.zip -UseBasicParsing; Expand-Archive ffmpeg.zip -DestinationPath ffmpeg_tmp -Force;" ^
    "$d=Get-ChildItem ffmpeg_tmp -Directory | Select-Object -First 1; if(Test-Path ffmpeg){Remove-Item ffmpeg -Recurse -Force}; Move-Item $d.FullName ffmpeg;" ^
    "Remove-Item ffmpeg.zip, ffmpeg_tmp -Recurse -Force"
  if not exist "ffmpeg\bin\ffmpeg.exe" echo WARNING: ffmpeg download failed. Simple downloads still work; merging HD video and mp3 conversion need ffmpeg.
)
:ffmpeg_done

rem ---- 4. Desktop shortcut ----
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\RaXa Downloader.lnk');" ^
  "$s.TargetPath='%~dp0.venv\Scripts\pythonw.exe'; $s.Arguments='\"%~dp0app\main.py\"'; $s.WorkingDirectory='%~dp0app'; $s.IconLocation='%~dp0app\icon.ico'; $s.Save()"

echo.
echo Done! Start the app with the "RaXa Downloader" shortcut on your desktop
echo (or double-click "Start Media Downloader.bat").
echo Then load the Chrome extension: see README.md, step 2.
pause
