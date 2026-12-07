@echo off
rem BuzzPlan launcher for Windows.
rem
rem   run.bat                 set up (first run only) and open the app at http://127.0.0.1:8000
rem   run.bat --port 8080     any `serve` option: --port, --no-oscar, --no-llm, --prereqs FILE
rem   run.bat test            run the test suite (no network or API key needed)
rem   run.bat check "CS 3510" --completed CS1332    any other `python -m buzzplan` command
setlocal
cd /d "%~dp0"
set "VENV=.venv"
set "STAMP=%VENV%\.buzzplan-requirements"

if exist "%VENV%\Scripts\python.exe" goto deps
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY goto nopython
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" || goto nopython
echo Creating a virtual environment ...
%PY% -m venv "%VENV%" || exit /b 1

:deps
set "PYBIN=%VENV%\Scripts\python.exe"
if not exist "%STAMP%" goto install
fc /b requirements.txt "%STAMP%" >nul 2>nul || goto install
goto run

:install
echo Installing dependencies (first run only) ...
"%PYBIN%" -m pip install --disable-pip-version-check -q --upgrade pip || exit /b 1
"%PYBIN%" -m pip install --disable-pip-version-check -q -r requirements.txt || exit /b 1
copy /y requirements.txt "%STAMP%" >nul

:run
if /i "%~1"=="test" goto test
set "FIRST=%~1"
if "%FIRST%"=="" goto serve
if "%FIRST:~0,1%"=="-" goto serve
"%PYBIN%" -m buzzplan %*
exit /b %errorlevel%

:serve
"%PYBIN%" -m buzzplan serve --open %*
exit /b %errorlevel%

:test
shift
"%PYBIN%" -m pytest -q %1 %2 %3 %4 %5 %6 %7 %8 %9
exit /b %errorlevel%

:nopython
echo BuzzPlan needs Python 3.9 or newer. Install it from https://www.python.org/downloads/ and run run.bat again.
exit /b 1
