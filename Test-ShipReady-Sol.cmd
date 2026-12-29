@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0"
if errorlevel 1 exit /b 1
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0Start-ShipReady-Sol.ps1" -Verify %*
set "SHIPREADY_EXIT=%errorlevel%"
popd
if "%SHIPREADY_EXIT%"=="0" exit /b 0
if "%SHIPREADY_EXIT%"=="130" exit /b 130
if not "%SHIPREADY_NO_PAUSE%"=="1" pause
exit /b %SHIPREADY_EXIT%
