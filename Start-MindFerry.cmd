@echo off
setlocal
set "app=%~dp0src-tauri\target\release"
if not exist "%app%\mindferry.exe" goto missing
if not exist "%app%\MindFerry.pyz" goto missing
start "" "%app%\mindferry.exe"
exit /b 0
:missing
echo Build MindFerry with npm ci and npm run desktop first.
pause
exit /b 1
