@echo off
setlocal DisableDelayedExpansion
call "%~dp0Start-ShipReady.cmd" --setup-only %*
set "SHIPREADY_EXIT=%errorlevel%"
if "%SHIPREADY_EXIT%"=="0" if not "%SHIPREADY_NO_PAUSE%"=="1" pause
exit /b %SHIPREADY_EXIT%
