@echo off
rem Ultimate UBE Conversion Tool - pick a conversion pipeline (male: vanilla/SOS/SAM/HIMBO -> UBE male, female: vanilla/CBBE -> UBE).
rem Starts with the Python that ships in this folder (python\pythonw.exe), or with an installed Python.
cd /d "%~dp0"
if exist "%~dp0python\pythonw.exe" (
    start "" "%~dp0python\pythonw.exe" -s -E "%~dp0aio_loader.py"
    exit /b 0
)
where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw -s -E "%~dp0aio_loader.py"
    exit /b 0
)
echo Python was not found. Use the full download (it has Python inside), or install Python 3 from python.org.
pause
exit /b 1
