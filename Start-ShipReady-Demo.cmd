@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0"
if errorlevel 1 exit /b 1
call "%~dp0Start-ShipReady.cmd" --demo %*
set "SHIPREADY_EXIT=%errorlevel%"
popd
exit /b %SHIPREADY_EXIT%
