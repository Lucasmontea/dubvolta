"""Gera o executável: a pasta dist\\Comparador de Novelas, que roda sem instalar nada, e o .zip dela.

    .venv\\Scripts\\python.exe -m pip install pyinstaller
    .venv\\Scripts\\python.exe empacotar\\gerar.py
"""
import importlib.metadata
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
CODIGO, OBRA, SAIDA = RAIZ / "codigo", RAIZ / "build", RAIZ / "dist"
NOME = "Comparador de Novelas"
VERSAO = re.search(r'^VERSAO = "([\d.]+)', (CODIGO / "sistema.py").read_text(encoding="utf-8"), re.M)[1]

PROPRIEDADES = """VSVersionInfo(
  ffi=FixedFileInfo(filevers=({v}), prodvers=({v}), mask=0x3f, flags=0, OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
  kids=[StringFileInfo([StringTable("041604B0", [
      StringStruct("FileDescription", "{nome}"), StringStruct("ProductName", "{nome}"),
      StringStruct("FileVersion", "{versao}"), StringStruct("ProductVersion", "{versao}"),
      StringStruct("LegalCopyright", "Licença MIT; veja a pasta licencas")])]),
    VarFileInfo([VarStruct("Translation", [0x0416, 1200])])])
"""


def conferir():
    if sys.platform != "win32":
        sys.exit("O executável de Windows só pode ser gerado no Windows.")
    faltam = [f for f in (CODIGO / "ffmpeg" / "ffmpeg.exe", CODIGO / "ffmpeg" / "ffprobe.exe", CODIGO / "icone.ico") if not f.is_file()]
    if faltam:
        sys.exit("Falta: " + ", ".join(str(f) for f in faltam) + "\n(rode instalar.bat e empacotar\\icone.py)")


def compilar():
    OBRA.mkdir(exist_ok=True)
    (OBRA / "versao.txt").write_text(PROPRIEDADES.format(
        nome=NOME, versao=VERSAO, v=", ".join((VERSAO.split(".") + ["0"] * 4)[:4])), encoding="utf-8")
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--onedir", "--log-level", "WARN",
        "--name", NOME, "--icon", CODIGO / "icone.ico", "--version-file", OBRA / "versao.txt",
        "--paths", CODIGO, "--add-data", f"{CODIGO / 'icone.ico'};.",
        "--exclude-module", "tkinter.test", "--exclude-module", "setuptools", "--exclude-module", "sitecustomize",
        "--distpath", SAIDA, "--workpath", OBRA, "--specpath", OBRA, CODIGO / "comparador.py"], check=True)


def completar(pasta):
    """O que o PyInstaller não faz: o ffmpeg (por ele, as bibliotecas iriam duas vezes), tirar o que não se usa e as licenças."""
    shutil.copytree(CODIGO / "ffmpeg", pasta / "_internal" / "ffmpeg", ignore=shutil.ignore_patterns("LICENSE.txt"))
    for f in (pasta / "_internal").rglob("opencv_videoio_ffmpeg*.dll"):        # (só para o OpenCV abrir vídeo: aqui, quem abre é o ffmpeg)
        f.unlink()
    shutil.copy2(RAIZ / "empacotar" / "LEIA-ME.txt", pasta)
    shutil.copy2(RAIZ / "conferir.bat", pasta)
    licencas = pasta / "licencas"
    licencas.mkdir()
    shutil.copy2(RAIZ / "LICENSE", licencas / f"{NOME}.txt")
    shutil.copy2(RAIZ / "LICENCAS-DE-TERCEIROS.md", licencas)
    shutil.copy2(CODIGO / "ffmpeg" / "LICENSE.txt", licencas / "FFmpeg, x264, x265 (GPL 3).txt")
    python = Path(sys.base_prefix) / "LICENSE.txt"
    if python.is_file():
        shutil.copy2(python, licencas / "Python.txt")
    for tk in (Path(sys.base_prefix) / "tcl").glob("t*/license.terms"):
        shutil.copy2(tk, licencas / f"{tk.parent.name}.txt")
    for pacote in ("numpy", "opencv-python-headless", "Pillow", "av", "pyinstaller"):
        for f in importlib.metadata.files(pacote) or []:
            if re.match(r"(LICEN[CS]E|COPYING|AUTHORS\.rst)", f.name, re.I) and ".dist-info" in str(f):
                partes = str(f).replace("\\", "/").split(".dist-info/", 1)[1].removeprefix("licenses/").split("/")
                onde = " ".join(x for x in partes[:-1] if x.strip("_") not in ("numpy", "src", "include", "core"))
                shutil.copy2(f.locate(), licencas / f"{pacote}{' - ' + onde if onde else ''} - {Path(partes[-1]).stem}.txt")


def compactar(pasta):
    alvo = SAIDA / f"Comparador-de-Novelas-Windows-{VERSAO}.zip"
    with zipfile.ZipFile(alvo, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in sorted(pasta.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(SAIDA))
    return alvo


def main():
    conferir()
    os.chdir(RAIZ)
    compilar()
    pasta = SAIDA / NOME
    completar(pasta)
    alvo = compactar(pasta)
    total = sum(f.stat().st_size for f in pasta.rglob("*") if f.is_file())
    print(f"{pasta}  ({total / 1e6:.0f} MB)\n{alvo}  ({alvo.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
