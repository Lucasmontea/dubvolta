"""Põe o ffmpeg em codigo\\ffmpeg. Baixa o do BtbN (ffmpeg para Windows, com libx264) e confere com o SHA-256 que eles publicam.

    python empacotar\\baixar_ffmpeg.py                  baixa, se ele ainda não está lá
    python empacotar\\baixar_ffmpeg.py arquivo.zip      usa um que já foi baixado de lá
"""
import hashlib
import re
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

DE = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
PARA = Path(__file__).resolve().parent.parent / "codigo" / "ffmpeg"
QUEREMOS = {"ffmpeg.exe", "ffprobe.exe"}                       # (o ffplay não faz falta)


def publicados():
    """{nome do .zip: SHA-256}, do mais novo para o mais velho: só as versões lançadas, com as bibliotecas à parte."""
    with urllib.request.urlopen(DE + "checksums.sha256", timeout=60) as r:
        linhas = r.read().decode().split("\n")
    achados = {}
    for l in linhas:
        m = re.fullmatch(r"([0-9a-f]{64})\s+(ffmpeg-n(\d+)\.(\d+)-latest-win64-gpl-shared-[\d.]+\.zip)", l.strip())
        if m:
            achados[(int(m[3]), int(m[4]))] = m[2], m[1]
    return dict(achados[k] for k in sorted(achados, reverse=True))


def baixar(nome, f):
    with urllib.request.urlopen(DE + nome, timeout=60) as r:
        total, foi, dito = int(r.headers.get("Content-Length") or 0), 0, -1
        while bloco := r.read(1 << 20):
            f.write(bloco)
            foi += len(bloco)
            if total and foi * 10 // total > dito:
                dito = foi * 10 // total
                print(f"  {dito * 10}%", end=" ", flush=True)
    print()
    f.flush()


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def desempacotar(path):
    PARA.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path) as z:
        for i in z.infolist():
            nome, pasta = Path(i.filename).name, Path(i.filename).parent.name
            if nome == "LICENSE.txt" or pasta == "bin" and (nome in QUEREMOS or nome.endswith(".dll")):
                with z.open(i) as de, open(PARA / nome, "wb") as para:
                    shutil.copyfileobj(de, para)


def main():
    if len(sys.argv) == 1 and all((PARA / n).is_file() for n in QUEREMOS):
        print("  o ffmpeg já está em", PARA)
        return 0
    certos = publicados()
    if len(sys.argv) > 1:
        if sha256(sys.argv[1]) not in certos.values():
            print("  este arquivo não é um dos que o BtbN publica agora")
            return 1
        desempacotar(sys.argv[1])
    else:
        nome, certo = next(iter(certos.items()))
        with tempfile.TemporaryDirectory() as d:
            alvo = Path(d) / nome
            with open(alvo, "wb") as f:
                baixar(nome, f)
            if sha256(alvo) != certo:
                print("  o arquivo chegou diferente do publicado: tente de novo")
                return 1
            desempacotar(alvo)
    print("  o ffmpeg está em", PARA)
    return 0


if __name__ == "__main__":
    sys.exit(main())
