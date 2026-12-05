@echo off
rem Builds RaXa Downloader (standalone, no Python needed) and its installer.
rem Output: ..\Cloud_Upload\RaXa-Downloader-Setup.exe
rem Needs: ..\.venv with requirements + pyinstaller, Inno Setup 6, ffmpeg.exe/ffprobe.exe in DevTool\ffmpeg
setlocal
cd /d "%~dp0.."
set ROOT=%CD%
set OUT=%TEMP%\RaXaDownloaderBuild
set PY=%ROOT%\.venv\Scripts\python.exe

"%PY%" -m pip install -q pyinstaller || goto :err

rmdir /s /q "%OUT%" 2>nul
rem app\config.json holds the licence server URL + public key (not in git; copy app\config.example.json)
set CFG=
if exist "%ROOT%\app\config.json" (set CFG=--add-data "%ROOT%\app\config.json;.") else (echo WARNING: app\config.json missing - licence checks will be off)
"%PY%" -m PyInstaller --noconfirm --clean --onedir --windowed ^
  --name "RaXa Downloader" --icon "%ROOT%\app\icon.ico" ^
  --add-data "%ROOT%\app\static;static" %CFG% --paths "%ROOT%\app" ^
  --collect-all yt_dlp --collect-all webview ^
  --hidden-import browser --hidden-import server --hidden-import manager --hidden-import scan --hidden-import files --hidden-import stream ^
  --hidden-import pillow_heif --hidden-import psd_tools ^
  --distpath "%OUT%\dist" --workpath "%OUT%\work" --specpath "%OUT%" ^
  "%ROOT%\app\main.py" || goto :err

mkdir "%OUT%\dist\RaXa Downloader\ffmpeg" 2>nul
copy /y "%ROOT%\DevTool\ffmpeg\ffmpeg.exe" "%OUT%\dist\RaXa Downloader\ffmpeg\" >nul || goto :err
copy /y "%ROOT%\DevTool\ffmpeg\ffprobe.exe" "%OUT%\dist\RaXa Downloader\ffmpeg\" >nul || goto :err
if exist "%ROOT%\DevTool\ffmpeg\LICENSE.txt" copy /y "%ROOT%\DevTool\ffmpeg\LICENSE.txt" "%OUT%\dist\RaXa Downloader\ffmpeg\" >nul

set ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
"%ISCC%" /Q "/DDistDir=%OUT%\dist\RaXa Downloader" "/DRoot=%ROOT%" "%ROOT%\DevTool\installer.iss" || goto :err

echo Done: %ROOT%\Cloud_Upload\RaXa-Downloader-Setup.exe
exit /b 0
:err
echo BUILD FAILED
exit /b 1
