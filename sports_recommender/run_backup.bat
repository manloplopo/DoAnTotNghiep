@echo off
cd /d "%~dp0"
"%~dp0..\venv\Scripts\python.exe" manage.py backup_data --keep 7