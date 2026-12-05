@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Merge-Package.ps1"
set "CIDAREN_MERGE_EXIT=%ERRORLEVEL%"
if /i not "%~1"=="--no-pause" pause
exit /b %CIDAREN_MERGE_EXIT%
