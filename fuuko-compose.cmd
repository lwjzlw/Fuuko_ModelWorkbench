@echo off
setlocal
set "PYTHONUTF8=1"
python -X utf8 -B "%~dp0music_compose.py" %*
exit /b %errorlevel%
