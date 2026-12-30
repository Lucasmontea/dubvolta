"""
conferir — o programa testa a si mesmo neste computador, do começo ao fim, em menos de um minuto: cria três vídeos pequenos,
compara, abre no Editor, toca sem volume, gera o .mka dos dois jeitos e mede se o som saiu no lugar.

    conferir.bat    ou    python codigo\\dubvolta.py --conferir [--calado]

O resultado, com duas fotos da janela, fica em %LOCALAPPDATA%\\DubVolta\\conferir. Os vídeos do teste são apagados, e as
timelines de quem usa o programa não são tocadas. --calado: sem aviso no fim, para rodar sem ninguém olhando.
"""
from __future__ import annotations

import ctypes
import os
import platform
import shutil
import sys
import tempfile
import time
import traceback
import winreg
from ctypes import wintypes as w
from pathlib import Path

import sistema
from sistema import subprocess

FPS = 30000 / 1001
SR = 48000
N = 1500                                                       # frames de cada vídeo em português
# o original: de onde vem cada parte, (vídeo em português, frame em que ela começa nele, quantos frames)
PARTES = ((1, 240, 1200), (0, 150, 1200))


class Errado(Exception):
    """Uma etapa não deu o que devia."""


# ------------------------------------------------------------------ os vídeos do teste
def _cenas(semente):
    import cv2
    import numpy as np
    sorte, cenas, k = np.random.default_rng(semente), [], 0
    while k < N:
        fundo = cv2.resize(sorte.integers(0, 255, (6, 10, 3)).astype(np.uint8), (640, 360), interpolation=cv2.INTER_CUBIC)
        bolas = [(sorte.uniform(0, 640), sorte.uniform(0, 360), sorte.uniform(-3, 3), sorte.uniform(-2, 2), int(sorte.uniform(15, 60)),
                  tuple(int(c) for c in sorte.integers(0, 255, 3))) for _ in range(6)]
        dura = int(sorte.uniform(50, 120))
        cenas.append((k, k + dura, fundo, bolas))
        k += dura
    return cenas


def _quadro(cenas, k, portugues):
    import cv2
    import numpy as np
    a, _, fundo, bolas = next(c for c in cenas if c[0] <= k < c[1])
    im = fundo.copy()
    for x, y, vx, vy, raio, cor in bolas:
        cv2.circle(im, (int((x + vx * (k - a)) % 640), int((y + vy * (k - a)) % 360)), raio, cor, -1)
    if portugues:                                              # outra cor, outro tamanho e outro logotipo
        im = np.clip(im.astype(np.float32) * [.9, 1, 1.08] + 10, 0, 255).astype(np.uint8)
        im = cv2.resize(im, (854, 480), interpolation=cv2.INTER_AREA)
        cv2.putText(im, "BR", (20, 460), cv2.FONT_HERSHEY_SIMPLEX, .9, (0, 255, 255), 2)
    return im


def _gravar(path, quadros, tamanho, som):
    wav = path.with_suffix(".f32")
    som.tofile(wav)
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", "%dx%d" % tamanho,
                          "-r", "30000/1001", "-i", "-", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", str(wav),
                          "-c:v", "libx264", "-preset", "veryfast", "-g", "60", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                          "-ac", "2", str(path)], stdin=subprocess.PIPE)
    try:
        for q in quadros:
            p.stdin.write(q.tobytes())
        p.stdin.close()
    finally:
        if p.wait():
            raise Errado(f"o ffmpeg não gravou {path.name}")
    wav.unlink()


def _videos(d):
    """O original, os dois vídeos em português e o som de cada um."""
    import numpy as np
    from concurrent.futures import ThreadPoolExecutor
    cenas = [_cenas(s) for s in (11, 12)]
    ruido = lambda s, n: (np.random.default_rng(s).normal(0, .12, round(n / FPS * SR))).astype(np.float32)       # noqa: E731
    sons = [ruido(s, N) for s in (21, 22)]
    total = sum(n for *_, n in PARTES)
    parte = lambda c, ks, portugues: (_quadro(cenas[c], k, portugues) for k in ks)                             # noqa: E731
    original = (q for c, a, n in PARTES for q in parte(c, range(a, a + n), False))
    with ThreadPoolExecutor(3) as ex:
        fila = [ex.submit(_gravar, d / "original.mp4", original, (640, 360), ruido(23, total))]
        fila += [ex.submit(_gravar, d / f"português {c + 1}.mkv", parte(c, range(N), True), (854, 480), sons[c]) for c in (0, 1)]
        for f in fila:
            f.result()
    return d / "original.mp4", [d / "português 1.mkv", d / "português 2.mkv"], sons


def _fora_do_lugar(mka, sons):
    """[ms] que o som gerado está fora do lugar em cada ponto; None onde ele não foi reconhecido."""
    import numpy as np
    cru = subprocess.run(["ffmpeg", "-v", "error", "-i", str(mka), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"], capture_output=True)
    som, medidas, ini = np.frombuffer(cru.stdout, np.float32), [], 0
    for c, a, n in PARTES:
        for parte in (.06, .5, .92):
            t = (ini + n * parte) / FPS
            x = som[round(t * SR):][:SR]
            y = sons[c][round((t + (a - ini) / FPS - .3) * SR):][:round(1.6 * SR)]
            g = np.fft.irfft(np.fft.rfft(y, 1 << 18) * np.conj(np.fft.rfft(x, 1 << 18)))[:round(.6 * SR)]
            k = int(np.argmax(g))
            forca = g[k] / max(1e-9, float(np.sqrt((x ** 2).sum() * (y[k:k + len(x)] ** 2).sum())))
            medidas.append((k / SR - .3) * 1e3 if forca > .5 else None)
        ini += n
    return medidas


# ------------------------------------------------------------------ este computador
class _Memoria(ctypes.Structure):
    """MEMORYSTATUSEX"""
    _fields_ = [("tam", w.DWORD), ("uso", w.DWORD)] + [(x, ctypes.c_uint64) for x in "total livre a b c d e".split()]


class _Gasto(ctypes.Structure):
    """PROCESS_MEMORY_COUNTERS"""
    _fields_ = [("tam", w.DWORD), ("faltas", w.DWORD)] + [(x, ctypes.c_size_t) for x in "pico agora a b c d e f".split()]


def _computador():
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            cpu = winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
    except OSError:
        cpu = platform.processor()
    m = _Memoria(tam=ctypes.sizeof(_Memoria))
    sistema.k32.GlobalMemoryStatusEx(ctypes.byref(m))
    return [f"{platform.platform()} (compilação {sys.getwindowsversion().build})",
            f"{cpu}, {os.cpu_count()} núcleos, {m.total / 2 ** 30:.0f} GB de memória ({m.livre / 2 ** 30:.0f} GB livres)",
            f"tela {sistema.u32.GetSystemMetrics(0)} × {sistema.u32.GetSystemMetrics(1)}, escala {sistema.ESCALA * 100:.0f}%",
            f"Python {platform.python_version()}, programa {sistema.VERSAO}, "
            + ("executável" if getattr(sys, "frozen", False) else "pelo código")]


def _pico():
    g = _Gasto(tam=ctypes.sizeof(_Gasto))
    ver = sistema.k32.K32GetProcessMemoryInfo
    ver.argtypes = [w.HANDLE, ctypes.c_void_p, w.DWORD]
    return g.pico / 1e6 if ver(w.HANDLE(-1), ctypes.byref(g), g.tam) else 0


# ------------------------------------------------------------------ o teste
class Conferir:
    def __init__(self, guarda):
        self.guarda, self.linhas, self.avisos, self.app = guarda, [], [], None

    def dizer(self, texto):
        self.linhas.append(texto)
        print(texto, flush=True)

    def etapa(self, nome, faz):
        t = time.monotonic()
        r = faz()
        self.dizer(f"certo   {nome}: {time.monotonic() - t:.1f} s" + (f" ({r})" if isinstance(r, str) else ""))
        return r

    def rodar(self, ate, s, nome):
        """A janela funcionando até isto acontecer."""
        fim = time.monotonic() + s
        while not ate():
            if self.avisos:
                raise Errado(f"{nome}: o programa avisou “{self.avisos[0]}”")
            if time.monotonic() > fim:
                raise Errado(f"{nome}: não terminou em {s} s ({self.app.status.get()})")
            self.app.update()
            time.sleep(.005)

    def foto(self, nome):
        from PIL import ImageGrab
        fim = time.monotonic() + 1.5
        self.rodar(lambda: time.monotonic() > fim, 5, "foto")
        try:
            ImageGrab.grab(window=int(self.app.wm_frame(), 16)).save(self.guarda / f"{nome}.png")
        except OSError as e:
            self.dizer(f"        sem a foto {nome}: {e}")

    def comparar(self):
        import app
        from tkinter import messagebox
        for nome in ("showerror", "showwarning", "showinfo", "askyesno", "askokcancel", "askyesnocancel"):          # nada fica esperando um clique
            setattr(messagebox, nome, lambda titulo="", texto="", **k: self.avisos.append(f"{titulo}: {texto}"))
        self.app = a = app.App()
        a.report_callback_exception = lambda *e: (traceback.print_exception(*e), self.avisos.append(f"{e[0].__name__}: {e[1]}"))
        a._videos(str(self.original), [str(x) for x in self.pts])
        a._start()
        self.rodar(lambda: a.report is not None and a.btn_editor.vivo and not a.busy, 120, "comparar")
        achados = sorted((s["a0"], s["a1"], a.report.locate_b(s["v"] * s["a0"] + s["c"])) for s in a.report.segments)
        ini = 0
        for c, de, n in PARTES:
            quer = ini / FPS, (ini + n) / FPS, (str(self.pts[c]), de / FPS)
            if not any(abs(x[0] - quer[0]) < .2 and abs(x[1] - quer[1]) < .2 and x[2][0] == quer[2][0]
                       and abs(x[2][1] - quer[2][1]) < .2 for x in achados):
                raise Errado(f"comparar: esperava {quer}, veio {achados}")
            ini += n
        return f"{len(achados)} trechos"

    def editor(self):
        a = self.app
        a._abrir_no_editor()
        self.rodar(lambda: a.editor.m is not None and a.editor.toc is not None, 60, "abrir no Editor")
        a.editor.toc.volume(0)
        return f"{len(a.editor.m.pedacos)} pedaços, {len(a.editor.m.buracos())} lugares sem som"

    def tocar(self):
        ed = self.app.editor
        ed.ir(1000)
        ed.tocar()
        fim = time.monotonic() + 3
        self.rodar(lambda: time.monotonic() > fim or self.avisos, 10, "tocar")
        foi, disse = ed.toc.onde() - 1000, str(ed.recado["text"])
        ed.toc.parar()
        if foi > 45:
            return f"{foi} frames em 3 s"
        if "saída de som" in disse:
            return f"não tocou: {disse}"
        raise Errado(f"tocar: a agulha andou {foi} frames em 3 s ({disse})")

    def gerar(self, copiando=False, folga=5):
        ed, nome = self.app.editor, "gerar sem reencodar" if copiando else "gerar o som"
        ed.pronto = None, "", ""
        ed.gerar(copiando)
        self.rodar(lambda: not ed.gerando, 60, nome)
        medidas = _fora_do_lugar(ed.pronto[0], self.sons) if ed.pronto[0] else [None]
        texto = ", ".join("?" if x is None else f"{x:+.1f}" for x in medidas)
        if any(x is None or abs(x) > folga for x in medidas):
            raise Errado(f"{nome}: fora do lugar, em ms: {texto}")
        return f"fora do lugar, em ms: {texto}"

    def tudo(self):
        d = Path(tempfile.mkdtemp(prefix="dubvolta_conferir_"))
        sistema.DADOS = d / "dados"                            # (o cache e as timelines do teste, longe dos de verdade)
        sistema.CACHE, sistema.MONTAGENS = sistema.DADOS / "cache", sistema.DADOS / "montagens"
        try:
            for x in _computador():
                self.dizer(x)
            self.dizer("")
            self.original, self.pts, self.sons = self.etapa("criar os vídeos do teste", lambda: _videos(d))
            self.etapa("comparar", self.comparar)
            self.foto("comparacao")
            self.etapa("abrir no Editor", self.editor)
            self.etapa("tocar", self.tocar)
            self.foto("editor")
            self.etapa("gerar o som", self.gerar)
            self.etapa("gerar sem reencodar", lambda: self.gerar(True, 15))
            self.dizer(f"\nmemória no pico: {_pico():.0f} MB, sem contar o ffmpeg")
            self.dizer("TUDO CERTO")
            return True
        except Exception as e:                                 # noqa: BLE001 (o que quer que seja, vai para o resultado)
            self.dizer(f"ERRADO  {e if isinstance(e, Errado) else traceback.format_exc()}")
            if self.app is not None:
                self.avisos.clear()
                try:
                    self.foto("erro")
                except Exception:                              # noqa: BLE001
                    pass
            return False
        finally:
            if self.app is not None:
                self.app._close()
            shutil.rmtree(d, ignore_errors=True)


def main():
    guarda = sistema.DADOS / "conferir"
    guarda.mkdir(parents=True, exist_ok=True)
    for f in guarda.glob("*.png"):
        f.unlink()
    c = Conferir(guarda)
    certo = c.tudo()
    (guarda / "resultado.txt").write_text("\n".join(c.linhas) + "\n", encoding="utf-8")
    if "--calado" not in sys.argv:
        sistema.mostrar(guarda / "resultado.txt")
        sistema.avisar("Tudo certo: o programa funciona neste computador." if certo else
                       "Alguma coisa não funcionou neste computador.\n\nO que aconteceu está em resultado.txt, na pasta que abriu.", certo=certo)
    return 0 if certo else 1
