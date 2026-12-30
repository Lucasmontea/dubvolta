@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title Comparador de Novelas - instalar

set "PY="
for %%v in (3.14 3.13 3.12) do if not defined PY (py -%%v -c "import struct, sys; sys.exit(struct.calcsize('P') != 8)" >nul 2>&1 && set "PY=py -%%v")
if not defined PY (python -c "import struct, sys; sys.exit(sys.version_info < (3, 12) or struct.calcsize('P') != 8)" >nul 2>&1 && set "PY=python")
if not defined PY goto sem_python

echo.
echo [1 de 3] Preparando uma pasta só do programa para o Python...
if not exist ".venv\Scripts\python.exe" %PY% -m venv .venv || goto erro

echo.
echo [2 de 3] Baixando as bibliotecas (uns 90 MB)...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --quiet -r requirements.txt || goto erro

echo.
echo [3 de 3] Baixando o ffmpeg (uns 95 MB)...
".venv\Scripts\python.exe" empacotar\baixar_ffmpeg.py || goto erro

echo.
echo Pronto. Para abrir o programa, dê dois cliques em abrir.bat.
if "%~1"=="" pause
exit /b 0

:sem_python
echo.
echo Não achei o Python 3.12 ou mais novo, de 64 bits, neste computador.
echo Baixe em https://www.python.org/downloads/windows/ e, ao instalar, marque "Add python.exe to PATH".
echo Depois, dê dois cliques aqui de novo.
if "%~1"=="" pause
exit /b 1

:erro
echo.
echo Não deu certo. A mensagem acima diz o motivo.
if "%~1"=="" pause
exit /b 1
