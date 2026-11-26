@echo off
cd /d "%~dp0..\.."
python mobile_remote\android\emulator.py stop
if errorlevel 1 pause
