@echo off
REM === CHE DO TRUC TUYEN: website ghi thang vao SQL Server 2025 (nhieu nguoi dung) ===
cd /d "%~dp0"
set PY="%~dp0venv\Scripts\python.exe"
if not exist %PY% set PY="%~dp0..\venv\Scripts\python.exe"
set DJANGO_DB_ENGINE=mssql
set ONLINE_DB_ENGINE=mssql
set MSSQL_HOST=LAPTOP-60CBNUOR\SQL2025
set MSSQL_DB=sports_recommender_db
REM De trong USER/PASSWORD = dung Windows Authentication (giong SSMS cua ban)
set MSSQL_USER=
set MSSQL_PASSWORD=

set DJANGO_DEBUG=False
set DJANGO_SECRET_KEY=abc123xyz789kqwertyuiop456
set DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,172.20.10.3
set IOT_DEVICE_TOKEN=maytoken2026

%PY% manage.py collectstatic --noinput
%PY% manage.py check_ops
echo.
echo Mo tren dien thoai (cung WiFi): http://172.20.10.3:8000
echo.
%PY% -m waitress --listen=0.0.0.0:8000 --threads=8 config.wsgi:application
pause