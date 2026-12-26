@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0runtime\python.exe" (
  "%~dp0runtime\python.exe" -I -B -X utf8 "%~dp0desk_cli.py" %*
) else (
  where py.exe >nul 2>&1
  if errorlevel 1 (
    python.exe -I -B -X utf8 "%~dp0desk_cli.py" %*
  ) else (
    py.exe -3 -I -B -X utf8 "%~dp0desk_cli.py" %*
  )
)
if errorlevel 1 pause
endlocal
