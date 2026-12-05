@echo off
cd /d "%~dp0"
echo Sluit zoyi_gui voordat je deze opname start.
echo CH2, COM3, 20 opnamen; de scope-instellingen worden daarna hersteld.
python "%~dp0plc_poc\run_session.py"
echo.
pause
