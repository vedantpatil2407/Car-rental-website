@echo off
cd /d "%~dp0"
echo Starting Car Rental website...
start "" cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:8000/"
python manage.py runserver 127.0.0.1:8000
pause

