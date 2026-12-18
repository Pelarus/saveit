@echo off
chcp 65001 >nul
title SaveIt
cd /d "%~dp0"

if "%PORT%"=="" set PORT=5000

rem Sanal ortam yoksa oluştur
if not exist ".venv\Scripts\python.exe" (
    echo Sanal ortam oluşturuluyor...
    python -m venv .venv
    if errorlevel 1 (
        echo HATA: Python bulunamadı. Python'u kurup PATH'e ekle.
        pause
        exit /b 1
    )
)

rem Bağımlılıklar eksikse kur
".venv\Scripts\python.exe" -c "import flask, requests, yt_dlp, gallery_dl, imageio_ffmpeg, deno" 2>nul
if errorlevel 1 (
    echo Bağımlılıklar kuruluyor...
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo HATA: Bağımlılıklar kurulamadı.
        pause
        exit /b 1
    )
)

rem Sunucu ayağa kalkınca tarayıcıyı aç
start "" /min cmd /c "timeout /t 3 /nobreak >nul & start http://127.0.0.1:%PORT%"

echo.
echo SaveIt çalışıyor: http://127.0.0.1:%PORT%
echo Durdurmak için bu pencereyi kapat ya da Ctrl+C'ye bas.
echo.
".venv\Scripts\python.exe" app.py

echo.
echo Sunucu durdu.
pause
