@echo off
rem ==========================================================================
rem  diskorg: launcher logic shared by the two start files in the program
rem  folder.
rem
rem  Rules for this file (v0.9.4, after setup.bat showed only garbage):
rem   * PURE ASCII, CRLF line endings. cmd.exe cannot show non-ASCII text
rem     from a batch file reliably. Everything a person reads is printed
rem     by Python, or - when there is no Python yet - by PowerShell from
rem     the UTF-8 text files next to this one.
rem   * No parenthesised blocks: a folder name with ( or ) in it, such as
rem     D:\tools (2)\diskorg, would break them.
rem   * Never trust the working directory (an elevated window starts in
rem     System32): go to the program folder first, use absolute paths.
rem   * Compare the exit code with 0 exactly. Never use the form that
rem     means 1 or more: a crash (for example a missing DLL) gives a
rem     NEGATIVE code such as -1073741515, which that form treats as
rem     success, and the window would just close.
rem ==========================================================================
setlocal
cd /d "%~dp0.."
set "DISKORG_HOME=%CD%"
set "VPY=%CD%\.venv\Scripts\python.exe"

if not exist "%VPY%" goto setup
"%VPY%" -c "import sys" >nul 2>&1
if not "%errorlevel%"=="0" goto brokenvenv
goto run

rem ---- first run: find a Python 3.10+ on this computer, let it build .venv
:setup
set "SYSPY="
set "OLDPY="
call :probe py -3
if not defined SYSPY call :probe python
if not defined SYSPY call :probe python3
if not defined SYSPY for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*" "%ProgramFiles%\Python3*" "%ProgramFiles(x86)%\Python3*") do if not defined SYSPY if exist "%%~D\python.exe" call :probe "%%~D\python.exe"
if not defined SYSPY if defined OLDPY set "SYSPY=%OLDPY%"
if not defined SYSPY goto nopython
%SYSPY% "%DISKORG_HOME%\scripts\setup_env.py" %*
if not "%errorlevel%"=="0" goto failed
if not exist "%VPY%" goto failed

:run
"%VPY%" -X utf8 "%DISKORG_HOME%\scripts\launch.py" %*
if not "%errorlevel%"=="0" goto failed
exit /b 0

:failed
echo.
pause
exit /b 1

rem ---- :probe COMMAND  sets SYSPY if COMMAND is Python 3.10 or newer,
rem      or OLDPY if it is an older Python (setup_env.py then explains).
rem      Running it (not just finding it) skips the Microsoft Store
rem      'python' shortcut, which exists even when Python does not.
:probe
%* -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 3)" >nul 2>&1
if "%errorlevel%"=="0" set "SYSPY=%*"
if "%errorlevel%"=="3" if not defined OLDPY set "OLDPY=%*"
exit /b 0

:nopython
call :say no_python
goto failed

:brokenvenv
call :say broken_venv
goto failed

rem ---- :say NAME  prints scripts\msg_NAME.txt (UTF-8) through
rem      PowerShell, which shows Chinese correctly, then the English
rem      version too, in case PowerShell is blocked or prints nothing.
:say
powershell -NoProfile -NonInteractive -Command "Get-Content -Encoding UTF8 -LiteralPath 'scripts\msg_%~1.txt' | ForEach-Object { Write-Host $_ }"
type "scripts\msg_%~1_en.txt"
exit /b 0
