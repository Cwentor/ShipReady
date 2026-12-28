@echo off
setlocal DisableDelayedExpansion
call "%~dp0Start-ShipReady.cmd" --personal %*
exit /b %errorlevel%
