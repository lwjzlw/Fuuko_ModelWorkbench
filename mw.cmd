@echo off
rem Model Workbench command line; see mw.py for commands and exit codes.
python "%~dp0mw.py" %*
exit /b %ERRORLEVEL%
