@echo off
REM === CHE DO CONG KHAI QUA TUNNEL (Cloudflare/ngrok): web chay tren laptop, SQL Server 2025 ===
REM Chay file nay TRUOC, sau do mo cua so khac chay:  cloudflared tunnel --url http://localhost:8000
cd /d "%~dp0"
set PY="%~dp0venv\Scripts\python.exe"
if not exist %PY% set PY="%~dp0..\venv\Scripts\python.exe"

set DJANGO_DB_ENGINE=mssql
set ONLINE_DB_ENGINE=mssql
set MSSQL_HOST=LAPTOP-60CBNUOR\SQL2025
set MSSQL_DB=sports_recommender_db
set MSSQL_USER=
set MSSQL_PASSWORD=

set DJANGO_DEBUG=False
set DJANGO_SECRET_KEY=YHgnTFP8CflJPFz_2n74ihmCavxwXwSb8r64Xk_dwEoTgOeKg1VYM7spt3CJQQ7oZNM
set IOT_DEVICE_TOKEN=7Qmu3Zt2P03hoIA0NrHTFompKyiUjoLP9irZ0oxQxKubffzzzkMiSmcL1ffNLpw9sJE
REM Cho phep ten mien cua tunnel (ngrok: them .ngrok-free.app / .ngrok-free.dev)
set DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,192.168.11.118,.trycloudflare.com
set DJANGO_CSRF_TRUSTED_ORIGINS=https://*.trycloudflare.com

%PY% manage.py collectstatic --noinput
echo.
echo Web dang chay cuc bo tai http://localhost:8000
echo Mo cua so khac, chay: cloudflared tunnel --url http://localhost:8000
echo.
%PY% -m waitress --listen=127.0.0.1:8000 --threads=8 config.wsgi:application
pause