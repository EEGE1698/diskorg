@echo off
rem ==========================================================================
rem  diskorg (multi-disk organizer): double-click this file to start.
rem  The first time, it prepares a private Python environment (.venv) in
rem  this folder, then opens the program window. The work is done in
rem  scripts\start.cmd.
rem
rem  Keep this file PURE ASCII with CRLF line endings. cmd.exe cannot show
rem  Chinese text from a .bat file reliably (that is what made setup.bat
rem  print garbage up to v0.9.3). Every message is printed by Python.
rem ==========================================================================
if not exist "%~dp0scripts\start.cmd" goto notextracted
call "%~dp0scripts\start.cmd" %*
exit /b %errorlevel%

:notextracted
powershell -NoProfile -NonInteractive -Command "Write-Host ([regex]::Unescape('\n  \u627e\u4e0d\u5230 scripts \u8cc7\u6599\u593e\u3002\n\n  \u591a\u534a\u662f\u9084\u6c92\u89e3\u58d3\u7e2e\uff0c\u5c31\u76f4\u63a5\u5728\u58d3\u7e2e\u6a94\u88e1\u96d9\u64ca\u4e86\u300c\u958b\u59cb\u300d\u3002\n  \u8acb\u5148\u5728\u58d3\u7e2e\u6a94\u4e0a\u6309\u53f3\u9375 \u2192\u300c\u5168\u90e8\u89e3\u58d3\u7e2e\u300d\uff0c\n  \u518d\u5230\u89e3\u58d3\u51fa\u4f86\u7684\u8cc7\u6599\u593e\u88e1\u96d9\u64ca\u300c\u958b\u59cb\u300d\u3002\n'))"
echo   (English) The scripts folder is missing. Extract the whole zip file first, then double-click the start file in the extracted folder.
pause
exit /b 1
