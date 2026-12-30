@echo off
rem Testa o programa neste computador, do começo ao fim, em menos de um minuto.
cd /d "%~dp0"
if exist "DubVolta.exe" start "" "DubVolta.exe" --conferir & exit /b
if not exist ".venv\Scripts\pythonw.exe" call instalar.bat direto
if exist ".venv\Scripts\pythonw.exe" start "" ".venv\Scripts\pythonw.exe" codigo\dubvolta.py --conferir
