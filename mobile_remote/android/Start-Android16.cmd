@echo off
cd /d "%~dp0..\.."
python mobile_remote\android\emulator.py start --show
if errorlevel 1 pause
