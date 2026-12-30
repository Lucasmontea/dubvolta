"""Roda todos os testes: cada arquivo num processo, vários ao mesmo tempo.

    python testes\\todos.py [teste_editor teste_montagem ...]
"""
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

AQUI = Path(__file__).resolve().parent
COM_PRAZO = ("teste_editor", "teste_janela", "teste_tocador")


def rodar(nome):
    t = time.monotonic()
    p = subprocess.run([sys.executable, "-X", "utf8", "-m", "unittest", nome], cwd=AQUI, stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return p.returncode, p.stdout.decode("utf-8", "replace").strip(), time.monotonic() - t


def main():
    if sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")
    nomes = sys.argv[1:] or sorted(f.stem for f in AQUI.glob("teste_*.py"))
    ruins = []
    # Estes têm prazo para a janela ou o tocador responder: rodam no fim, um de cada vez, sem os pesados tomando o processador.
    for vez in ([n for n in nomes if n not in COM_PRAZO], *([n] for n in nomes if n in COM_PRAZO)):
        with ThreadPoolExecutor(max(2, os.cpu_count() or 2)) as ex:
            fila = {ex.submit(rodar, n): n for n in vez}
            for f in as_completed(fila):
                volta, saida, levou = f.result()
                fim = [l for l in saida.splitlines() if l.startswith(("Ran ", "OK", "FAILED"))]
                print(f"{'certo ' if not volta else 'ERRADO'}  {fila[f]:28} {levou:5.0f} s   {'  '.join(fim)}", flush=True)
                if volta:
                    ruins.append((fila[f], saida))
    for nome, saida in ruins:
        print(f"\n{'=' * 30} {nome}\n{saida[-12000:]}")
    return 1 if ruins else 0


if __name__ == "__main__":
    sys.exit(main())
