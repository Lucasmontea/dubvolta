@echo off
rem Testa o programa neste computador, do começo ao fim, em menos de um minuto.
cd /d "%~dp0"
if exist "Comparador de Novelas.exe" start "" "Comparador de Novelas.exe" --conferir & exit /b
if not exist ".venv\Scripts\pythonw.exe" call instalar.bat direto
if exist ".venv\Scripts\pythonw.exe" start "" ".venv\Scripts\pythonw.exe" codigo\comparador.py --conferir
