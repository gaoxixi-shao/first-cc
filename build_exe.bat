@echo off
setlocal
cd /d "%~dp0"

echo [1/2] Installing PyInstaller...
python -m pip install -r requirements-build.txt
if errorlevel 1 (
    echo.
    echo ERROR: python or pip failed. Install Python and check "Add python.exe to PATH".
    pause
    exit /b 1
)

echo.
echo [2/2] Building PomodoroClock.exe ^(folder bundle^)...
python -m PyInstaller --noconfirm pomodoro.spec
if errorlevel 1 (
    echo ERROR: PyInstaller failed. Read messages above.
    pause
    exit /b 1
)

echo.
echo ============================================================
echo DONE.
echo Zip this entire folder and share it:
echo   %~dp0dist\PomodoroClock
echo Run: PomodoroClock.exe  ^(keep all files in that folder together^)
echo ============================================================
pause
