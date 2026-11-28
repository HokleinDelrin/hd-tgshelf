@echo off
rem tgshelf launcher - pinned to the Python 3.11 that already has telethon
setlocal
set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0tgshelf.py" %*
