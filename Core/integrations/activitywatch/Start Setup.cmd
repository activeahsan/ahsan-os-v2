@echo off
setlocal
rem Resolve beside this launcher, never relative to System32 or the current directory.
if not exist "%~dp0Setup.ps1" (
  echo Extract the entire Ahsan OS setup ZIP first, then double-click Start Setup.cmd.
  pause
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Setup.ps1"
set "setupResult=%errorlevel%"
if not "%setupResult%"=="0" echo Setup did not finish. Read the message above before retrying.
pause
exit /b %setupResult%
