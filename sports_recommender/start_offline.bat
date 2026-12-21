@echo off
REM === CHE DO DU PHONG: website chay tren SQLite khi SQL Server loi / mat mang ===
REM Khi SQL Server tro lai, chay:  python manage.py sync_data --direction both
cd /d "%~dp0"
set PY="%~dp0venv\Scripts\python.exe"
if not exist %PY% set PY="%~dp0..\venv\Scripts\python.exe"

set DJANGO_DB_ENGINE=sqlite
set ONLINE_DB_ENGINE=mssql
set MSSQL_HOST=LAPTOP-60CBNUOR\SQL2025
set MSSQL_DB=sports_recommender_db
set MSSQL_USER=
set MSSQL_PASSWORD=

set DJANGO_DEBUG=False
set DJANGO_SECRET_KEY=abc123xyz789kqwertyuiop456
set DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,192.168.11.118
set IOT_DEVICE_TOKEN=maytoken2026

echo Dang chay tren SQLite (che do du phong)
echo Mo tren dien thoai (cung WiFi): http://192.168.11.118:8000
echo.
%PY% -m waitress --listen=0.0.0.0:8000 --threads=8 config.wsgi:application
pause