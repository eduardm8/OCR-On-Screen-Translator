@echo off
setlocal
title CET4973 Screen Translator
cd /d "%~dp0"

rem ------------------------------------------------------------------
rem  First run: creates a virtual environment in the .venv folder and
rem  installs everything needed. Later runs go straight to the app.
rem
rem  Keep this file next to app.py, screen_translator.py and requirements.txt.
rem  The NRP key is pasted into the app window. It is never saved.
rem ------------------------------------------------------------------

if not exist "app.py" goto missing_script
if not exist "screen_translator.py" goto missing_script
if not exist "requirements.txt" goto missing_script

rem ---- find Python 3 ------------------------------------------------
set "PY="
py -3 --version >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if defined PY goto have_py
python --version >nul 2>&1
if not errorlevel 1 set "PY=python"
:have_py
if not defined PY goto no_python

rem ---- create the virtual environment -------------------------------
if exist ".venv\Scripts\python.exe" goto have_venv
echo Creating virtual environment in .venv ...
%PY% -m venv .venv
if errorlevel 1 goto venv_fail
:have_venv
set "VPY=%CD%\.venv\Scripts\python.exe"

rem ---- install dependencies (first run only) ------------------------
if exist ".venv\.deps_m3" goto deps_done
echo.
echo Installing packages. This takes several minutes the first time
echo because EasyOCR needs PyTorch. Please wait...
echo.
"%VPY%" -m pip install --upgrade pip
"%VPY%" -m pip install -r requirements.txt
if errorlevel 1 goto pip_fail
echo ok>".venv\.deps_m3"
:deps_done

rem ---- sanity check: tkinter is needed for the selector and window --
"%VPY%" -c "import tkinter" >nul 2>&1
if errorlevel 1 goto no_tk

rem ---- run ----------------------------------------------------------
echo.
"%VPY%" app.py
set "RC=%errorlevel%"
if "%RC%"=="0" goto end
echo.
echo The program stopped with an error ^(code %RC%^).
pause
goto end

:missing_script
echo app.py, screen_translator.py or requirements.txt was not found. Keep all project files in one folder.
pause
goto end

:no_python
echo Python 3 was not found.
echo Install Python 3.11 or 3.12 from https://www.python.org/downloads/
echo and tick the option to add Python to PATH, then run this file again.
pause
goto end

:venv_fail
echo Could not create the virtual environment. Delete the .venv folder and try again.
pause
goto end

:pip_fail
echo.
echo Installing the packages failed. If the error mentions torch, your
echo Python version may be too new. Install Python 3.11 or 3.12, delete
echo the .venv folder, and run this file again.
pause
goto end

:no_tk
echo tkinter is missing from this Python install. Reinstall Python from
echo python.org and keep the tcl/tk option ticked, then delete .venv and retry.
pause
goto end

:end
endlocal
