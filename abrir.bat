@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" call instalar.bat direto
if not exist ".venv\Scripts\pythonw.exe" pause & exit /b 1
start "" ".venv\Scripts\pythonw.exe" codigo\comparador.py
