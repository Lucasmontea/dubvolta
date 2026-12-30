"""
editor — a aba "Editor": a montagem do episódio numa timeline, sem sair do programa.

Em cima, uma tela ou duas (o original e o português lado a lado, para conferir a sincronia). Embaixo, as faixas de sempre:
  V2/A2  os vídeos em português, montados pela comparação. A A2, e só ela, vai para o arquivo final
  V1/A1  o original, inteiro (o som dele vem desligado: serve para comparar, e para completar o que falta em português)

O que se faz aqui: ouvir, cortar (Ctrl+B), descer um pedaço do original para a faixa do português, aparar, pôr e tirar fades
cruzados de -3 dB e gerar o .mka para o MKVToolNix. Tudo o que muda é guardado sozinho (montagem.GUARDADAS). As contas são do
montagem.py e quem toca é o tocador.py, que só é carregado quando a primeira montagem abre.

À esquerda, o Pool: as timelines guardadas, quantas a pessoa quiser de cada episódio. Um trecho copiado numa (Ctrl+C) entra em outra
do mesmo original (Ctrl+V), sempre no mesmo lugar do episódio: é assim que ele continua sincronizado.
"""
from __future__ import annotations

import json
import math
import queue
import re
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont, messagebox, simpledialog

import numpy as np
from PIL import Image, ImageDraw, ImageTk

import clipes
import legenda
import montagem
import sistema
from montagem import FADE, ORIGINAL, Montagem, curva
from sistema import ESCALA, px

PRETO, FUNDO, PAINEL, LINHA = "#0b0b0c", "#1c1c1f", "#28282d", "#3a3a41"
TEXTO, FRACO, ACESO, DESTAQUE = "#d6d6da", "#8b8b93", "#ffffff", "#e8563f"
BOTAO, SOBRE = "#3a3a41", "#4a4a53"
FAIXA = "Lucm"                                           # o nome da faixa de som, enquanto a pessoa não escolhe outro


def letra(n, *jeito, nome="Segoe UI"):
    """Uma letra de n pixels, na escala da tela. (Para o Tk, um tamanho negativo é em pixels.)"""
    return nome, -px(n), *jeito


LETRA, LETRA_P, TITULO, NUMEROS = letra(13), letra(12), letra(12, "bold"), letra(13, nome="Consolas")
SEM_AV = ("Para usar o Editor falta instalar um componente, uma vez só. Cole no Prompt de Comando:\n\n"
          "python -m pip install av\n\nDepois feche o programa e abra de novo.")
ATALHOS = (
    ("Espaço", "tocar e parar"), ("← →", "um frame"), ("Shift ← →", "um segundo"), ("↑ ↓", "corte anterior e seguinte"),
    ("Home  End", "começo e fim do episódio"), ("/", "ouvir em volta do que está escolhido"),
    ("Ctrl+B", "cortar na agulha: as duas faixas, ou só o pedaço escolhido"), ("B  A", "lâmina e seta"),
    ("Arrastar para baixo", "pôr o som do original na faixa do português"), ("C", "o mesmo, pelo teclado"),
    ("Ctrl+T", "pôr ou tirar o fade do corte"), ("Del", "tirar o fade escolhido, ou apagar o pedaço"),
    ("I  O", "marcar o começo e o fim de um trecho (ou arraste por cima dele)"),
    ("Ctrl+C  Ctrl+V", "copiar o trecho, e colar em outra timeline do mesmo episódio"),
    ("Ctrl+S  Ctrl+Shift+S", "salvar (ela também se salva sozinha), e salvar uma cópia"),
    (",  .", "adiantar e atrasar o pedaço 1 frame"), ("Ctrl+Z  Ctrl+Y", "desfazer e refazer"),
    ("Ctrl + rolar", "zoom"), ("Ctrl e +   Ctrl e −", "aproximar e afastar"), ("Shift+Z", "ver o episódio inteiro"),
    ("Esc", "soltar a escolha"))


def _rgb(cor):
    return np.array([int(cor[i:i + 2], 16) for i in (1, 3, 5)], np.uint8)


def _s(segundos, casas=1):
    return f"{segundos:.{casas}f} s".replace(".", ",")


# ------------------------------------------------------------------ peças da janela
def _icone(w, nome, cor=TEXTO):
    """O desenho de um botão, guardado na janela dele."""
    prontos = w._root().__dict__.setdefault("_icones", {})
    if (nome, cor) not in prontos:
        prontos[nome, cor] = ImageTk.PhotoImage(_desenho(nome, cor, px(16)), master=w)
    return prontos[nome, cor]


def _desenho(nome, cor, lado):
    k = 8
    im = Image.new("RGBA", (lado * k, lado * k), (0, 0, 0, 0))
    d, u = ImageDraw.Draw(im), lado * k / 16
    poli = lambda *p: d.polygon([(x * u, y * u) for x, y in p], fill=cor)                 # noqa: E731
    caixa = lambda x0, y0, x1, y1: d.rectangle((x0 * u, y0 * u, x1 * u, y1 * u), fill=cor)     # noqa: E731
    risco = lambda w, *p: d.line([(x * u, y * u) for x, y in p], fill=cor, width=round(w * u), joint="curve")     # noqa: E731
    if nome == "tocar":
        poli((4, 2), (14, 8), (4, 14))
    elif nome == "parar":
        caixa(3.5, 2.5, 6.8, 13.5), caixa(9.2, 2.5, 12.5, 13.5)
    elif nome in ("antes", "depois"):                    # corte anterior e seguinte
        f = (lambda x: x) if nome == "depois" else (lambda x: 16 - x)
        poli((f(3), 3), (f(10.5), 8), (f(3), 13)), poli((f(11), 3), (f(13), 3), (f(13), 13), (f(11), 13))
    elif nome in ("menos1", "mais1"):                    # um frame
        f = (lambda x: x) if nome == "mais1" else (lambda x: 16 - x)
        poli((f(4), 3.5), (f(5.6), 3.5), (f(5.6), 12.5), (f(4), 12.5)), poli((f(7.5), 3.5), (f(13), 8), (f(7.5), 12.5))
    elif nome == "seta":
        poli((4, 1.5), (13, 9.2), (8.6, 9.6), (11, 14), (9, 15), (6.8, 10.6), (4, 13.4))
    elif nome == "lamina":
        poli((2, 5), (14, 5), (14, 11), (11.5, 11), (10.5, 9.8), (5.5, 9.8), (4.5, 11), (2, 11))
        d.rectangle((5 * u, 6.9 * u, 11 * u, 7.9 * u), fill=(0, 0, 0, 0))
    elif nome == "fade":
        n = [i / 14 for i in range(15)]
        risco(1.5, *[(2 + 12 * x, 13 - 10 * curva(x)) for x in n]), risco(1.5, *[(2 + 12 * x, 13 - 10 * curva(1 - x)) for x in n])
    elif nome == "completar":
        caixa(1.5, 9, 5, 14), caixa(11, 9, 14.5, 14), caixa(6.4, 9, 9.6, 14)
        risco(1.4, (8, 1), (8, 6)), poli((5.4, 4.4), (10.6, 4.4), (8, 7.8))
    elif nome in ("desfazer", "refazer"):
        f = (lambda x: x) if nome == "desfazer" else (lambda x: 16 - x)
        arco = [(f(8 - 5 * math.cos(a)), 9.5 - 5 * math.sin(a)) for a in np.linspace(.55, 3.6, 20)]
        risco(1.7, *arco), poli((f(1), 6.8), (f(7.4), 7.6), (f(2.6), 1.6))
    elif nome == "cortar":                               # uma linha que parte o pedaço em dois
        caixa(1, 5, 6.2, 12), caixa(9.8, 5, 15, 12), risco(1.3, (8, 1.5), (8, 15))
    elif nome == "apagar":
        caixa(3.6, 5.4, 12.4, 14.6), caixa(2, 3, 14, 4.5), caixa(6, 1.4, 10, 3)
        for x in (6, 9.2):
            d.rectangle((x * u, 7 * u, (x + .8) * u, 13 * u), fill=(0, 0, 0, 0))
    elif nome in ("filme", "sem_filme"):                 # esconder a imagem de uma faixa
        caixa(1, 3, 15, 13)
        for y in (4.2, 10.2):
            for x in (2.2, 5.4, 8.6, 11.8):
                d.rectangle((x * u, y * u, (x + 1.8) * u, (y + 1.6) * u), fill=(0, 0, 0, 0))
        if nome == "sem_filme":
            d.line([(1.5 * u, 14.5 * u), (14.5 * u, 1.5 * u)], fill=(0, 0, 0, 0), width=round(4 * u))
            risco(1.6, (1.5, 14.5), (14.5, 1.5))
    elif nome == "uma":
        d.rectangle((2 * u, 3.5 * u, 14 * u, 12.5 * u), outline=cor, width=round(1.4 * u))
    elif nome == "duas":
        for x in (.6, 8.6):
            d.rectangle((x * u, 4.5 * u, (x + 6.8) * u, 11.5 * u), outline=cor, width=round(1.4 * u))
    elif nome == "lista":                                # o pool: um quadrinho e um nome por linha
        for y in (2, 7, 12):
            caixa(1.5, y, 5, y + 2.4), caixa(6.6, y + .4, 14.5, y + 2)
    elif nome == "copiar":
        d.rectangle((5.6 * u, 1.6 * u, 14 * u, 10.4 * u), outline=cor, width=round(1.4 * u)), caixa(2, 5.6, 10.4, 14.4)
    elif nome == "colar":                                # um trecho que entra entre dois
        caixa(1, 9.4, 4.6, 14), caixa(11.4, 9.4, 15, 14), caixa(5.8, 9.4, 10.2, 14)
        d.rectangle((3.6 * u, 1.2 * u, 12.4 * u, 7 * u), outline=cor, width=round(1.4 * u))
    elif nome == "tudo":
        risco(1.5, (2, 3), (2, 13)), risco(1.5, (14, 3), (14, 13)), risco(1.5, (5, 8), (11, 8))
        poli((3.4, 8), (6.6, 5.4), (6.6, 10.6)), poli((12.6, 8), (9.4, 5.4), (9.4, 10.6))
    return im.resize((lado, lado), Image.LANCZOS)


class Botao(tk.Label):
    """Um botão chato e escuro. dica: o que aparece embaixo da timeline com o mouse em cima."""

    def __init__(self, pai, texto="", acao=None, icone=None, dica="", cor=BOTAO, tinta=TEXTO, dicas=None, **kw):
        self.icone, self.tinta, self.nome = icone, tinta, texto
        self.folga = kw.pop("padx", px(10))
        super().__init__(pai, text=texto, bg=cor, fg=tinta, font=kw.pop("font", LETRA), padx=self.folga, pady=kw.pop("pady", px(4)), **kw)
        if icone:                                        # (só com desenho, a folga em volta dele tem de vir na largura)
            self.configure(image=_icone(self, icone, tinta), height=px(25))
            self.encurtar(not texto)
        self.acao, self.cor, self.vivo, self.aceso, self.dicas = acao, cor, True, None, dicas
        self.bind("<Enter>", lambda e: (self._pintar(True), dicas and dicas(dica)))
        self.bind("<Leave>", lambda e: (self._pintar(False), dicas and dicas("")))
        self.bind("<ButtonRelease-1>", self._soltou)

    def _soltou(self, e):
        if self.vivo and self.acao and 0 <= e.x < self.winfo_width() and 0 <= e.y < self.winfo_height():
            self.acao()

    def _pintar(self, sobre):
        if self.aceso:
            self["bg"] = self.aceso
        else:
            claro = "#" + "".join(f"{min(255, int(c) + 22):02x}" for c in _rgb(self.cor))
            self["bg"] = claro if sobre and self.vivo else self.cor

    def ligar(self, sim=True):
        if sim != self.vivo:
            self.vivo = sim
            tinta = self.tinta if sim else "#5d5d65"
            self.configure(fg=tinta, **({"image": _icone(self, self.icone, tinta)} if self.icone else {}))
            self._pintar(False)

    def acender(self, cor):
        """cor de quem está ligado; None apaga."""
        self.aceso = cor
        self._pintar(False)

    def trocar(self, icone):
        if icone != self.icone:
            self.icone = icone
            self["image"] = _icone(self, icone, self.tinta)

    def encurtar(self, sim):
        """Só o desenho, sem o nome: para quando a janela é estreita."""
        self.configure(**(dict(compound="none", width=px(16) + 2 * self.folga) if sim else dict(compound="left", width=0)))


class Zoom(tk.Canvas):
    """A régua de zoom: uma bolinha de 0 a 1."""

    def __init__(self, pai, mudou):
        super().__init__(pai, width=px(130), height=px(20), bg=PAINEL, highlightthickness=0, bd=0)
        self.mudou = mudou
        self.create_line(px(9), px(10), px(121), px(10), fill="#5c5c66", width=px(3))
        self.bola = self.create_oval(0, 0, 0, 0, fill="#d0d0d6", outline="")
        self.bind("<Button-1>", self._foi)
        self.bind("<B1-Motion>", self._foi)
        self.por(0)

    def _foi(self, e):
        self.mudou(max(0, min(1, (e.x - px(9)) / px(112))))

    def por(self, v):
        self.coords(self.bola, px(3) + px(112) * v, px(4), px(15) + px(112) * v, px(16))


# ------------------------------------------------------------------ timeline
REGUA, NOME, TIRA, MAPA = px(26), px(16), px(17), px(18)       # alturas: os números do tempo, o nome sob a imagem e sob o som, o mapa
PONTA = px(7)                                            # até onde se pega a ponta de um pedaço
MARCA = px(13) | 1, px(11) | 1                           # o desenho em cima de cada corte (ímpar: ele tem um meio)
# a cor diz de onde vem: verde é português, azul é original, vermelho é o que está sem som
CORES = {k: tuple(_rgb(c) for c in v) for k, v in {      # imagem, fundo do som, onda, nome
    "nada": (FUNDO,) * 4, "portugues": ("#3b7d5d", "#1f5a43", "#7ae0b2", "#2f8461"),
    "original": ("#4069a6", "#24477a", "#93c0fa", "#3b6db4"), "falta": ("#54201f",) * 4,
    "portugues_off": ("#2c3b34", "#24352d", "#4d7363", "#2c3f36"), "original_off": ("#2f3b4d", "#222c3a", "#516d94", "#2d3b50")}.items()}
TIPOS = {k: n for n, k in enumerate(CORES)}
PASSOS = (1, 2, 5, 10, 15, 30, 60, 150, 300, 450, 900, 1800, 3600, 9000, 18000, 36000)     # frames entre os números da régua, a 30


def _marca_do_corte(com_fade):
    """O desenho em cima de cada corte: um laço branco onde há fade, um losango apagado onde não há."""
    k = 8
    im = Image.new("RGB", (13 * k * 2, 11 * k * 2), FUNDO)
    d, k = ImageDraw.Draw(im), k * 2
    if com_fade:
        d.polygon([(0, 0), (6.5 * k, 5.5 * k), (0, 11 * k)], fill="#ffffff")
        d.polygon([(13 * k, 0), (6.5 * k, 5.5 * k), (13 * k, 11 * k)], fill="#ffffff")
    else:
        d.polygon([(6.5 * k, k), (11 * k, 5.5 * k), (6.5 * k, 10 * k), (2 * k, 5.5 * k)], outline="#8b8b93", width=round(1.4 * k))
    return np.asarray(im.resize(MARCA, Image.LANCZOS))


class Timeline(tk.Canvas):
    """As faixas: V2 (português), V1 (original), A1 (som do original) e A2 (a que vai para o arquivo). Tudo é
    uma imagem só, refeita quando algo muda; a agulha e os contornos andam por cima dela."""
    MAIOR = 14 * ESCALA                                  # pixels por frame, no zoom máximo

    def __init__(self, pai, ed):
        super().__init__(pai, bg=FUNDO, highlightthickness=0, bd=0, takefocus=1)
        self.ed, self.m, self.ondas, self.minis = ed, None, None, None
        self.ini, self.esc = 0.0, .02                    # o frame da borda esquerda, e quantos pixels tem um frame
        self.agulha = 0
        self.sel = None                                  # (tipo, um frame dele): "pedaco", "original", "buraco" ou "corte";
        #                                                  ou ("trecho", começo, fim), marcado com I e O ou arrastando por cima
        self.lamina, self.gesto, self.puxa, self.postas = False, None, None, (0, 0)
        self.foto, self.pendente, self.larg = None, False, 0
        self.fonte_p = tkfont.Font(font=LETRA_P)
        self.marcas = {k: _marca_do_corte(k) for k in (True, False)}
        self.medir(0)
        self.bind("<Configure>", self._tamanho)
        for ev, f in (("<Button-1>", self._apertou), ("<B1-Motion>", self._arrastou), ("<ButtonRelease-1>", self._largou),
                      ("<Double-ButtonRelease-1>", self._duplo), ("<Motion>", self._passou), ("<Leave>", self._saiu),
                      ("<Button-3>", self._menu), ("<MouseWheel>", self._rolou), ("<Shift-MouseWheel>", self._rolou)):
            self.bind(ev, f)

    # ------------------------------------------------ medidas
    def medir(self, alto):
        """Reparte entre as faixas a altura que a timeline pode ter. Vai em degraus: cada altura pede quadrinhos novos."""
        f = math.floor(max(0.0, min(1.0, (alto / ESCALA - 284) / 168)) * 4) / 4
        if f == getattr(self, "degrau", None):
            return
        self.degrau, self.y, y = f, {}, REGUA + 2        # y: {faixa: (onde começa, altura)}
        for nome, h in (("v2", px(46 + 40 * f)), ("v1", px(46 + 40 * f)), (None, 2), ("a1", px(44 + 32 * f)), ("fades", MARCA[1] + 2),
                        ("a2", px(72 + 56 * f))):
            if nome:
                self.y[nome] = (y, h)
            y += h + 2
        self.alto = y + 3                                # sem o mapa
        self["height"] = self.alto + MAPA
        self.foto = None
        self._medir_minis()
        if self.m:
            self.pedir()

    def _medir_minis(self):
        h = self.y["v2"][1] - NOME
        self.mini = max(8, round(h * self.ed.forma)), h  # o tamanho de cada quadrinho
        if self.minis:
            self.minis.medir(self.mini)

    def x(self, frame):
        return (frame - self.ini) * self.esc

    def frame(self, x):
        return self.ini + x / self.esc

    @property
    def menor(self):
        return max(1, self.larg) / max(1, self.m.dur if self.m else 1)

    def ver(self, ini=None, esc=None):
        esc = min(self.MAIOR, max(self.menor, esc if esc is not None else self.esc))
        ini = self.ini if ini is None else ini
        self.esc, self.ini = esc, max(0.0, min((self.m.dur if self.m else 0) - self.larg / esc, ini))
        self.ed.zoom.por(math.log(esc / self.menor) / max(1e-9, math.log(self.MAIOR / self.menor)))
        self.pedir()

    def tudo(self):
        self.ver(0, self.menor)

    def aproximar(self, vezes, x=None):
        """Zoom em volta de um ponto (a agulha, se ela aparece)."""
        if x is None:
            x = self.x(self.agulha)
            x = x if 0 <= x <= self.larg else self.larg / 2
        f, esc = self.frame(x), min(self.MAIOR, max(self.menor, self.esc * vezes))
        self.ver(f - x / esc, esc)

    def zoom_em(self, v):
        self.aproximar(self.menor * (self.MAIOR / self.menor) ** v / self.esc)

    def mostrar(self, a, z=None, folga=.12):
        """Rola até [a, z] aparecer; se não couber, afasta."""
        z, w = a if z is None else z, self.larg / self.esc
        if z - a > w * (1 - 2 * folga):
            self.ver(a - (z - a) * .3, self.larg / ((z - a) * 1.6))
        elif a < self.ini or z > self.ini + w:
            self.ver((a + z - w) / 2)

    def mostrar_perto(self, a, z, vezes=1.6, segundos=2):
        """[a, z] no meio da tela, com espaço em volta."""
        w = max((z - a) * vezes, segundos * float(self.m.rate))
        self.ver((a + z - w) / 2, self.larg / w)

    def _tamanho(self, e):
        antes, self.larg = self.larg, e.width
        self.foto = None
        if self.m:
            self.ver(self.ini, self.menor if antes < 2 or self.esc <= antes / self.m.dur * 1.001 else self.esc)

    # ------------------------------------------------ desenho
    def abrir(self, m, ondas, minis):
        self.m, self.ondas, self.minis = m, ondas, minis
        self.sel = self.gesto = self.puxa = None
        self._medir_minis()
        self.agulha = 0
        self.tudo()

    def pedir(self):
        if not self.pendente:
            self.pendente = self.after_idle(self._desenhar)

    def _colunas(self, a, z):
        """As colunas da tela de [a, z), ou None se ele não aparece. Um pedaço visível tem pelo menos uma."""
        i, f = round(self.x(a)), round(self.x(z))
        return (max(0, i), max(max(0, i) + 1, min(self.larg, f))) if f >= 0 and i < self.larg and z > a else None

    def _onda(self, fonte, seg, n, ganho=0.0):
        """A altura da onda em n colunas a partir deste segundo da fonte."""
        y = self.ondas.pegar(fonte, seg, seg + n / (self.esc * float(self.m.rate)), n)
        return np.where(y < 0, 0, np.minimum(1, np.maximum(y, 0) * 10 ** (ganho / 20)) ** .6)

    def _som(self, q, faixa, tipo, alt):
        """Pinta uma faixa de som: a cor de cada coluna, a onda no meio e a tira do nome embaixo."""
        (y, h), cores = self.y[faixa], [np.stack([c[k] for c in CORES.values()])[tipo] for k in (1, 2, 3)]
        meio = (h - TIRA) / 2
        dentro = np.abs(np.arange(h - TIRA) + .5 - meio)[:, None] <= (alt * (meio - 4))[None]
        q[y:y + h - TIRA] = np.where(dentro[..., None], cores[1][None], cores[0][None])
        q[y + h - TIRA:y + h] = cores[2][None]

    def _imagens(self, q, faixa, fonte, a, z, entra, cor, apagada=False):
        """Um clipe de vídeo: os quadrinhos em fila desde o começo dele, e a tira do nome embaixo."""
        col = self._colunas(a, z)
        if col is None:
            return
        (y, h), (W, H), (i, f) = self.y[faixa], self.mini, col
        q[y:y + H, i:f], q[y + H:y + h, i:f] = CORES[cor][0], CORES[cor][3]
        x0, x1, por_s = round(self.x(a)), min(self.larg, self.x(z)), float(self.m.rate)
        if x1 - max(0, x0) < px(26):                         # (estreito demais para se ver alguma coisa)
            return
        passo, fim = W / self.esc / por_s, entra + (z - a) / por_s
        for k in range(max(0, -x0 // W), 9999):
            x = x0 + k * W
            if x >= x1:
                break
            s = entra + k * passo
            im, certa = self.minis.pegar(fonte, s, min(s + passo, fim))
            if not certa:
                self.faltam.append((fonte, s, min(s + passo, fim)))
            i, f = max(0, x), min(self.larg, x + W, round(x1))
            if im is not None and f > i:
                q[y:y + H, i:f] = im[:, i - x:f - x] // 3 if apagada else im[:, i - x:f - x]

    def _riscos(self, q, faixas, cortes, continua=()):
        """Os cortes: um vão escuro entre os dois pedaços; pontilhado onde o som é o mesmo dos dois lados."""
        for c in cortes:
            x = round(self.x(c))
            if 0 < x < self.larg:
                for y, h in (self.y[k] for k in faixas):
                    q[y:y + h:2 if c in continua else 1, max(0, x - 1):x + 1] = (10, 10, 11)

    def _desenhar(self):
        self.pendente = False
        W, m = self.larg, self.m
        if W < 2 or m is None:
            return
        if self.foto is None:
            self.foto = ImageTk.PhotoImage("RGB", (W, self.alto + MAPA), master=self)
        self.delete("v")
        q = np.empty((self.alto + MAPA, W, 3), np.uint8)
        q[:], q[:REGUA] = _rgb(FUNDO), _rgb(PAINEL)
        por_s, nomes, self.faltam = float(m.rate), [], []
        off = {k: "" if self.ed.ouve(k) else "_off" for k in ("original", "portugues")}
        tipo, alt = np.zeros((2, W), np.int64), np.zeros((2, W))
        # o português, e o que desceu do original
        for a, z in m.buracos():
            if col := self._colunas(a, z):
                tipo[1, slice(*col)] = TIPOS["falta"]
        for p in m.pedacos:
            if (col := self._colunas(p.ini, p.fim)) is None:
                continue
            i, f = col
            de = "original" if p.fonte == ORIGINAL else "portugues"
            tipo[1, i:f] = TIPOS[de + off["portugues"]]
            alt[1, i:f] = self._onda(p.fonte, p.entra + (max(p.ini, self.frame(i)) - p.ini) / por_s, f - i, p.ganho)
            nome, dura = "original" if p.fonte == ORIGINAL else Path(m.caminho(p.fonte)).stem, self.ed.duracao(p.fim - p.ini)
            nomes.append((i, f, "a2", (f"{p.ganho:+.0f} dB  ".replace("-", "−") if p.ganho else "") + nome, dura))
            if p.fonte != ORIGINAL:
                self._imagens(q, "v2", p.fonte, p.ini, p.fim, p.entra, "portugues" if self.ed.v2 else "portugues_off", not self.ed.v2)
                nomes.append((i, f, "v2", nome, dura))
        # o original
        pontas = [0, *sorted(m.cortes_a), m.dur]
        for a, z in zip(pontas, pontas[1:]):
            if col := self._colunas(a, z):
                self._imagens(q, "v1", ORIGINAL, a, z, a / por_s, "original")
                nomes.append((*col, "v1", Path(m.original).stem, self.ed.duracao(z - a)))
        for a, z in m.do_original():
            if col := self._colunas(a, z):
                i, f = col
                tipo[0, i:f] = TIPOS["original" + off["original"]]
                alt[0, i:f] = self._onda(ORIGINAL, max(a, self.frame(i)) / por_s, f - i)
                nomes.append((i, f, "a1", "som do original", self.ed.duracao(z - a)))
        for k, faixa in enumerate(("a1", "a2")):
            self._som(q, faixa, tipo[k], alt[k])
        cortes, mudam = m.cortes(), set(m.emendas())
        self._riscos(q, ("v2", "a2"), {v for p in m.pedacos for v in (p.ini, p.fim)}, set(cortes) - mudam)
        self._riscos(q, ("v1", "a1"), m.cortes_a)
        self._riscos(q, ("a1",), {v for p in m.pedacos if p.fonte == ORIGINAL for v in (p.ini, p.fim)})
        y, h = self.y["a2"]
        for a, f in m.buracos():                         # listras nos buracos
            if col := self._colunas(a, f):
                i, f = col
                yy, xx = np.mgrid[0:h, i:f]
                q[y:y + h, i:f][(xx + yy) % px(14) < px(5)] = _rgb("#9a3a37")
        for c, (ant, dep) in m.fades.items():
            col = self._colunas(c - ant, c + dep)
            if col and col[1] - col[0] >= 8:
                q[y:y + h - TIRA, slice(*col)] = (q[y:y + h - TIRA, slice(*col)] * .5).astype(np.uint8)
        self._marcar_cortes(q, cortes, mudam)
        self._regua(q)
        if self.trecho and (col := self._colunas(*self.trecho)):         # o trecho marcado, mais claro
            i, f = col
            for y, h in (self.y["v2"], self.y["a2"]):
                q[y:y + h, i:f] = (q[y:y + h, i:f] * .75 + 58).astype(np.uint8)
            q[REGUA - px(5):REGUA, i:f] = 235
            for x, v in zip((i, f - 1), self.trecho):
                if abs(self.x(v) - x) < 2:
                    q[REGUA - px(12):sum(self.y["a2"]), x] = 235
        self._mapa(q)
        self.foto.paste(Image.frombuffer("RGB", (W, self.alto + MAPA), q.tobytes(), "raw", "RGB", 0, 1))
        self.create_image(0, 0, image=self.foto, anchor="nw", tags="v")
        self._letras(nomes)
        self._por_cima()
        self._agulha()
        self.minis.pedir(self.faltam)

    def _marcar_cortes(self, q, cortes, mudam):
        """A linha dos fades, em cima da A2: um laço em cada fade, um losango em cada corte sem fade."""
        y, m = self.y["fades"][0], MARCA[0] // 2
        self.pegaveis = []                               # [(x, corte)]: os que aparecem, para o mouse
        for c in sorted(cortes, key=lambda c: (c not in self.m.fades, c)) if self.esc * 30 < 2 else sorted(cortes):
            x = round(self.x(c))
            if not m < x < self.larg - m or c not in mudam and c not in self.m.fades:
                continue
            if any(abs(x - v) < MARCA[1] for v, _ in self.pegaveis[-40:]):
                continue                                 # (de longe, os muito juntos ficam num só: de perto eles se separam)
            q[y + 1:y + 1 + MARCA[1], x - m:x + m + 1] = self.marcas[c in self.m.fades]
            self.pegaveis.append((x, c))

    def _regua(self, q):
        """Os riscos e os números do tempo."""
        por_s = float(self.m.rate)
        passo = next((p for p in PASSOS if p * self.esc * por_s / 30 >= px(88)), PASSOS[-1]) / 30          # segundos
        fino = passo / next((d for d in (10, 5, 4, 2) if passo * 30 / d >= 1 and passo * self.esc * por_s / d >= 5), 1)
        t, fim = math.floor(self.ini / por_s / passo) * passo, (self.ini + self.larg / self.esc) / por_s
        k = round(t / fino)
        while k * fino <= fim:
            x = round(self.x(k * fino * por_s))
            grande = abs((k * fino / passo) - round(k * fino / passo)) < 1e-6
            if 0 <= x < self.larg:
                q[REGUA - px(10 if grande else 4):REGUA, x] = (160, 160, 168) if grande else (92, 92, 100)
            if grande and x > -px(80):
                self.create_text(x + px(4), px(9), text=self.ed.tempo(k * fino * por_s, curto=passo >= 1), anchor="w", font=LETRA_P,
                                 fill="#b4b4bc", tags="v2")
            k += 1

    def _mapa(self, q):
        """O episódio inteiro, embaixo: onde falta, onde é o original, e que parte aparece na tela."""
        y, k = self.alto + 3, self.larg / self.m.dur
        z_ = y + px(11)
        for p in self.m.pedacos:
            q[y:z_, round(p.ini * k):max(round(p.ini * k) + 1, round(p.fim * k))] = CORES[
                "original" if p.fonte == ORIGINAL else "portugues"][3]
        for a, z in self.m.buracos():                    # (os pequenos também têm de aparecer)
            q[y:z_, round(a * k):max(round(a * k) + px(3), round(z * k))] = _rgb("#ff5a48")

    def _cortado(self, txt, largura):
        if self.fonte_p.measure(txt) <= largura:
            return txt
        n = max(0, int(len(txt) * largura / max(1, self.fonte_p.measure(txt))) - 1)
        return txt[:n].rstrip() + "…" if n > 2 else ""

    def _letras(self, nomes):
        self.tag_raise("v2")
        self.addtag_withtag("v", "v2")
        self.dtag("v2", "v2")
        for i, f, faixa, txt, dura in nomes:
            if f - i > px(36):
                y, h = self.y[faixa]
                y, larg = y + h - (NOME if faixa in ("v1", "v2") else TIRA) / 2, f - i - px(12)
                if dura and larg > px(130):
                    self.create_text(f - px(6), y, text=dura, anchor="e", font=LETRA_P, fill="#d3e0ee", tags="v")
                    larg -= self.fonte_p.measure(dura) + px(10)
                self.create_text(i + px(6), y, text=self._cortado(txt, larg), anchor="w", font=LETRA_P, fill="#f2f6fb", tags="v")
        y, h = self.y["a2"]
        for a, f in self.m.buracos():
            x0, x1 = max(0, self.x(a)), min(self.larg, self.x(f))
            if x1 - x0 > px(76):
                self.create_text((x0 + x1) / 2, y + (h - TIRA) / 2, text="SEM SOM", font=TITULO, fill="#ffffff", tags="v")
        for c, (ant, dep) in self.m.fades.items():
            x0, x1 = self.x(c - ant), self.x(c + dep)
            if x1 - x0 < 8 or x1 < 0 or x0 > self.larg:
                continue
            xs, alto = np.linspace(0, 1, 13), h - TIRA - 8
            for sobe in (True, False):
                self.create_line([v for t in xs for v in (x0 + (x1 - x0) * t, y + 4 + alto * (1 - curva(t if sobe else 1 - t)))],
                                 fill="#ffffff", width=2, tags="v")

    def _contorno(self, faixas, a, z, cor, largura, tag):
        for y, h in (self.y[k] for k in faixas):
            self.create_rectangle(max(-4, self.x(a)), y, min(self.larg + 4, max(self.x(z), self.x(a) + 3)) - 1, y + h - 1, outline=cor,
                                  width=largura, tags=tag)

    def _por_cima(self):
        """O contorno do que está escolhido."""
        self.delete("cima")
        a = self.alvo()
        if a and a[0] == "corte":
            c, (y, h), (yf, hf) = a[1], self.y["a2"], self.y["fades"]
            ant, dep = self.m.fades.get(c, (0, 0))
            self.create_rectangle(min(self.x(c) - 4, self.x(c - ant)), y, max(self.x(c) + 4, self.x(c + dep)), y + h - 1,
                                  outline=DESTAQUE, width=3, tags="cima")
            self.create_rectangle(self.x(c) - px(8), yf - 1, self.x(c) + px(8), yf + hf - 1, outline=DESTAQUE, width=2, tags="cima")
        elif a:
            so_som = a[0] == "buraco" or a[0] == "pedaco" and self.m.pedacos[self.m.em(a[1])].fonte == ORIGINAL
            self._contorno(("v1", "a1") if a[0] == "original" else ("a2",) if so_som else ("v2", "a2"), a[1], a[2], DESTAQUE, 3, "cima")
        if self.puxa is not None:                        # a ponta que o mouse está levando
            x, (y0, _), (y1, h) = self.x(self.puxa), self.y["v2"], self.y["a2"]
            self.create_line(x, y0, x, y1 + h, fill="#ffffff", width=2, tags="cima")
            self.create_text(x + px(6), y1 + px(12), text=self.ed.tempo(self.puxa), anchor="w", fill="#ffffff", font=LETRA, tags="cima")
        k = self.larg / self.m.dur
        self.create_rectangle(self.ini * k, self.alto + 1, max(self.ini * k + 5, (self.ini + self.larg / self.esc) * k - 1),
                              self.alto + px(15), outline="#ffffff", width=2, tags="cima")
        self.tag_raise("agulha")

    def _agulha(self, tudo=True):
        """tudo=False: tocando, só o que saiu do lugar é refeito (cada coisa que muda na timeline redesenha um pedaço dela)."""
        x, k = round(self.x(self.agulha)), round(self.agulha * self.larg / max(1, self.m.dur))
        if not tudo and (x, k) == self.postas:
            return
        antes, self.postas = self.postas, (x, k)
        if not self.find_withtag("agulha"):
            tudo = True
            self.create_line(0, 0, 0, 0, fill="#ff4b3a", width=2, tags=("agulha", "ag1"))
            self.create_polygon(0, 0, 0, 0, 0, 0, fill="#ff4b3a", tags=("agulha", "ag2"))
            self.create_line(0, 0, 0, 0, fill="#ff4b3a", width=2, tags=("agulha", "ag3"))
        if tudo or x != antes[0]:
            m, a, b = px(7), REGUA - px(14), REGUA - px(7)
            self.coords("ag1", x, REGUA - px(10), x, self.alto - 2)
            self.coords("ag2", x - m, a, x + m, a, x + m, b, x, REGUA + 1, x - m, b)
        if tudo or k != antes[1]:
            self.coords("ag3", k, self.alto + 1, k, self.alto + px(16))
        if tudo:
            self.tag_raise("agulha")

    def levar_agulha(self, frame, seguir=False):
        """seguir: tocando, a timeline vira a página quando a agulha chega na borda."""
        if frame == self.agulha and not seguir:
            return
        self.agulha = frame
        if seguir and self.gesto is None and not self.ini <= frame < self.ini + self.larg / self.esc:
            self.ver(frame - self.larg / self.esc * .04)
        else:
            self._agulha(tudo=False)

    # ------------------------------------------------ o que está escolhido
    def alvo(self):
        """("corte", frame) ou (tipo, começo, fim), com o que está escolhido agora; None se é nada, ou se ele sumiu."""
        if not self.sel or not self.m:
            return None
        tipo, f = self.sel[:2]
        if tipo == "trecho":
            return self.sel
        if tipo == "corte":
            return ("corte", f) if f in self.m.cortes() else None
        if tipo == "pedaco":
            i = self.m.em(f)
            return None if i is None else ("pedaco", self.m.pedacos[i].ini, self.m.pedacos[i].fim)
        achado = self.m.buraco_em(f) if tipo == "buraco" else self.m.original_em(f)
        return (tipo, *achado) if achado else None

    def escolher(self, tipo=None, frame=None):
        self.sel = (tipo, frame) if tipo else None
        self.pedir()
        self.ed.escolheu()

    @property
    def trecho(self):
        """(começo, fim) do trecho marcado, ou None."""
        return self.sel[1:] if self.sel and self.sel[0] == "trecho" else None

    def marcar(self, a, z, pronto=True):
        """Marca o trecho [a, z) da faixa do português. pronto=False: o mouse ainda está puxando ele."""
        a, z = max(0, a), min(self.m.dur, z)
        self.sel = ("trecho", a, z) if z > a else None
        self.pedir()
        if pronto:
            self.ed.escolheu()

    def grudar(self, x, folga=px(9)):
        """O frame deste ponto da tela; perto de um corte, de uma ponta ou da agulha, é o deles."""
        pontos = {self.agulha, 0, self.m.dur} | self.m.cortes_a | {v for p in self.m.pedacos for v in (p.ini, p.fim)}
        perto = min(pontos, key=lambda v: abs(self.x(v) - x))
        return perto if abs(self.x(perto) - x) <= folga else max(0, min(self.m.dur, round(self.frame(x))))

    def sob(self, x, y):
        """O que há debaixo do mouse: (tipo, ...)."""
        if self.m is None:
            return (None,)
        if y < REGUA:
            return ("regua",)
        if y >= self.alto:
            return ("mapa",)
        f, faixa = self.frame(x), next((k for k, (y0, h) in self.y.items() if y0 - 1 <= y < y0 + h + 1), None)
        if faixa is None or not 0 <= f < self.m.dur:
            return (None,)
        n = math.floor(f)
        if faixa == "fades":
            perto = min(getattr(self, "pegaveis", ()), key=lambda v: abs(v[0] - x), default=None)
            return ("fade", perto[1]) if perto and abs(perto[0] - x) <= px(9) else (None,)
        if faixa in ("v1", "a1"):
            o = self.m.original_em(n)
            return ("original", *o) if o else ("desceu", n)
        cortes = self.m.cortes()
        if not self.lamina:
            perto = min(cortes, key=lambda c: abs(self.x(c) - x), default=None)
            if perto is not None and abs(self.x(perto) - x) <= PONTA:
                i = cortes[perto]
                if all((p.fim - p.ini) * self.esc > 3 * PONTA for p in self.m.pedacos[i - 1:i + 1]) or self.sel == ("corte", perto):
                    return ("corte", perto)
            for c, (ant, dep) in self.m.fades.items() if faixa == "a2" else ():
                if self.x(c - ant) <= x <= self.x(c + dep) and (ant + dep) * self.esc >= 8:
                    return ("fade", c)
            for j, p in enumerate(self.m.pedacos):       # a ponta de um pedaço ao lado de um buraco
                for lado, v in ((0, p.ini), (1, p.fim)):
                    if abs(self.x(v) - x) <= PONTA and v not in cortes and (p.fim - p.ini) * self.esc > 3 * PONTA:
                        return ("ponta", j, lado)
        i = self.m.em(n)
        if i is None:
            return ("buraco", *self.m.buraco_em(n)) if faixa == "a2" else (None,)
        return ("pedaco", i) if faixa == "a2" or self.m.pedacos[i].fonte != ORIGINAL else (None,)

    def ima(self, f, x):
        """Gruda na agulha, se ela está perto."""
        return self.agulha if abs(self.x(self.agulha) - x) <= px(7) else round(f)

    def desce(self, f):
        """[começo, fim) do original que desce quando se puxa ele deste frame para baixo; ou o motivo de não descer. É o
        pedaço cortado; em cima de um buraco, sem corte por perto, é o tamanho do buraco."""
        o, b, um = self.m.original_em(f), self.m.buraco_em(f), float(self.m.rate)
        if o is None:
            return "Este pedaço do original já está na faixa do português."
        if b and (o == (0, self.m.dur) or o[1] - o[0] > b[1] - b[0] + 20 * um):
            return max(b[0], o[0]), min(b[1], o[1])
        if not b and (o[1] - o[0] >= self.m.dur or o[1] - o[0] > 300 * um):
            return "Corte o original no começo e no fim do pedaço (Ctrl+B), e arraste só ele para baixo."
        return o

    # ------------------------------------------------ mouse
    def _apertou(self, e):
        self.focus_set()
        if self.m is None:
            return
        o, f = self.sob(e.x, e.y), max(0, min(self.m.dur, round(self.frame(e.x))))
        self.delete("sopro")
        if e.state & 1 and o[0] not in (None, "regua", "mapa"):      # Shift: do que está escolhido até aqui
            a = self.alvo()
            i, z = o[1:3] if o[0] in ("buraco", "original") else ((lambda p: (p.ini, p.fim))(self.m.pedacos[o[1]])
                                                                  if o[0] in ("pedaco", "ponta") else (f, f))
            i0, z0 = (a[1], a[-1]) if a else (self.agulha, self.agulha)
            self.gesto = None
            return self.marcar(min(i, i0), max(z, z0))
        self.gesto = dict(tipo=o[0], de=(e.x, e.y), f=f, foi=False, o=o)
        if o[0] == "regua":
            self.ed.ir(f)
        elif o[0] == "mapa":
            self._levar_mapa(e.x)
        elif self.lamina and o[0] in ("pedaco", "original"):         # a lâmina corta só a faixa em que se clica
            self.gesto = None
            self.ed.cortar(self.ima(self.frame(e.x), e.x), o[0])
        elif o[0] in ("corte", "fade"):
            self.escolher("corte", o[1])
        elif o[0] in ("pedaco", "ponta"):
            self.escolher("pedaco", self.m.pedacos[o[1]].ini)
        elif o[0] in ("buraco", "original"):
            self.escolher(o[0], o[1])
        elif o[0] == "desceu":
            self.escolher("pedaco", o[1])
        else:
            self.escolher()

    def _arrastou(self, e):
        g = self.gesto
        if not g or not g["foi"] and abs(e.x - g["de"][0]) < px(4) and abs(e.y - g["de"][1]) < px(4):
            return
        g["foi"], f = True, max(0, min(self.m.dur, round(self.frame(e.x)) if g["tipo"] == "regua" else self.ima(self.frame(e.x), e.x)))
        if g["tipo"] == "regua":
            self.ed.ir(f)
        elif g["tipo"] == "mapa":
            self._levar_mapa(e.x)
        elif g["tipo"] == "original":                    # leva o original para a faixa do português
            if "leva" not in g:
                g["leva"] = self.desce(min(self.m.dur - 1, math.floor(self.frame(g["de"][0]))))
                if isinstance(g["leva"], str):
                    self.ed.dizer(g["leva"], True)
            if not isinstance(g["leva"], str):
                self._levar(g["leva"], e.y, desce=True)
        elif g["tipo"] == "pedaco" and "marca" not in g and self.m.pedacos[g["o"][1]].fonte == ORIGINAL and (
                "volta" in g or abs(e.y - g["de"][1]) > abs(e.x - g["de"][0])):          # e o que desceu pode subir de volta
            p = self.m.pedacos[g["o"][1]]
            g["volta"] = (p.ini, p.fim)
            self._levar(g["volta"], e.y, desce=False)
        elif g["tipo"] in ("pedaco", "buraco"):          # (os pedaços não andam para os lados: arrastar marca um trecho)
            if not 0 <= e.x <= self.larg:                # (além da borda, a timeline vem atrás)
                self.ver(self.ini + (e.x if e.x < 0 else e.x - self.larg) / self.esc * .3)
            g.setdefault("marca", self.grudar(g["de"][0], px(16)))   # (mais perto do corte que isso, ele é que seria pego)
            self.marcar(*sorted((g["marca"], self.grudar(e.x))), pronto=False)
            if self.trecho:
                self.ed.dizer(f"Trecho de {_s((self.trecho[1] - self.trecho[0]) / float(self.m.rate), 2)}")
        elif g["tipo"] in ("corte", "ponta"):
            i, lado = (self.m.cortes()[g["o"][1]], 0) if g["tipo"] == "corte" else g["o"][1:]
            menor, maior = self.m.limites(i, lado)
            self.puxa = max(menor, min(maior, f))
            self.ed.espiar(self.puxa)
            self._por_cima()

    def _largou(self, e):
        g, self.gesto = self.gesto, None
        if not g:
            return
        self.delete("leva")
        self["cursor"] = ""
        if "marca" in g:
            self.ed.escolheu()
        elif isinstance(g.get("leva"), tuple) and self._embaixo(e.y):
            self.ed.completar(g["leva"])
        elif "volta" in g and e.y < sum(self.y["a1"]):
            self.escolher("pedaco", g["volta"][0])
            self.ed.apagar()
        elif g["tipo"] in ("corte", "ponta") and self.puxa is not None:
            f, self.puxa = self.puxa, None
            i, lado = (self.m.cortes()[g["o"][1]], 0) if g["tipo"] == "corte" else g["o"][1:]
            self.ed.espiar(None)
            self.ed.aparar(i, lado, f, g["tipo"] == "corte")

    def _no_som(self, y):
        return y >= self.y["a1"][0] - 2

    def _embaixo(self, y):
        return y >= self.y["fades"][0] - 4

    def _levar(self, trecho, y, desce):
        """O pedaço do original descendo (ou subindo) com o mouse. Para os lados ele não anda: fora do lugar dele perderia a
        sincronia."""
        (a, z), (ya, ha), (yb, hb) = (self.x(v) for v in trecho), self.y["a1"], self.y["a2"]
        embaixo = self._embaixo(y)
        chegou = embaixo if desce else y < ya + ha
        topo, alto = (yb, hb) if embaixo else (ya, ha)
        if not chegou:
            topo = max(ya, min(yb, y - alto / 2))
        self["cursor"] = "plus" if chegou else "fleur"
        self.delete("leva")
        self.create_rectangle(a, topo, max(z, a + 4), topo + alto, fill="#4069a6", outline="#ffffff", width=3 if chegou else 2,
                              stipple="" if chegou else "gray50", tags="leva")
        if z - a > px(60):
            self.create_text((a + z) / 2, topo + alto / 2 - 4, text="original", fill="#ffffff", font=TITULO, tags="leva")

    def _duplo(self, e):
        """Dois cliques: um buraco se completa, um corte ganha ou perde o fade, um pedaço enche a tela."""
        if self.lamina or self.gesto is None or self.gesto["foi"]:   # (o segundo clique virou um arrasto)
            return self._largou(e)
        o, self.gesto = self.gesto["o"], None
        if o[0] == "buraco":
            self.ed.completar(o[1:])
        elif o[0] in ("corte", "fade"):
            self.escolher("corte", o[1])
            self.ed.fade_no_corte()
        elif o[0] == "pedaco":
            p = self.m.pedacos[o[1]]
            self.mostrar_perto(p.ini, p.fim)

    def _levar_mapa(self, x):
        self.ver(x / self.larg * self.m.dur - self.larg / self.esc / 2)

    DICAS = {"regua": "Clique ou arraste para andar pelo episódio.",
             "original": "Original: Ctrl+B corta na agulha; o pedaço cortado se arrasta para baixo, para a faixa do português.",
             "em_cima": "Falta português aqui: arraste o original para baixo e ele completa este lugar.",
             "desceu": "Este pedaço do original está na faixa do português.",
             "corte": "Corte: arraste para mudar de lugar · dois cliques (ou Ctrl+T) põem ou tiram o fade · / ouve em volta.",
             "fade": "Clique e aperte Del para tirar só este fade · dois cliques põem ou tiram.",
             "ponta": "Arraste para esticar ou encolher o pedaço.",
             "pedaco": "Clique para escolher, arraste para marcar um trecho · Ctrl+B corta na agulha · botão direito mostra mais.",
             "buraco": "Sem som: arraste o original de cima para cá, ou dê dois cliques.",
             "mapa": "O episódio inteiro: arraste para andar. Vermelho é o que está sem som; azul, o que é do original."}

    def _saiu(self, _e):
        self.delete("sopro")
        self.ed.dica("")

    def _passou(self, e):
        """Mostra o que o mouse pegaria ali."""
        o = self.sob(e.x, e.y)
        tipo = o[0]
        self.delete("sopro")
        if self.lamina and tipo in ("pedaco", "original"):
            x, faixas = self.x(self.ima(self.frame(e.x), e.x)), ("v2", "a2") if tipo == "pedaco" else ("v1", "a1")
            for y, h in (self.y[k] for k in faixas):
                self.create_line(x, y, x, y + h, fill="#ffffff", width=2, dash=(4, 3), tags="sopro")
            self.ed.dica("Lâmina: clique para cortar aqui.")
        elif tipo == "original" and self._no_som(e.y):
            d = self.desce(min(self.m.dur - 1, math.floor(self.frame(e.x))))
            if not isinstance(d, str):                   # o pedaço que desceria daqui
                tipo = "em_cima" if self.m.buraco_em(d[0]) else tipo
                self._contorno(("a1",), *d, "#ffffff", 2, "sopro")
        elif tipo in ("corte", "ponta"):
            p = self.m.pedacos[o[1]] if tipo == "ponta" else None
            x = self.x(o[1] if p is None else p.ini if o[2] == 0 else p.fim)
            for y, h in (self.y[k] for k in ("v2", "a2")):
                self.create_line(x, y, x, y + h, fill="#ffffff", width=3, tags="sopro")
        elif tipo == "fade":
            x, (y, h) = self.x(o[1]), self.y["fades"]
            self.create_rectangle(x - px(8), y - 1, x + px(8), y + h - 1, outline="#ffffff", width=2, tags="sopro")
        cursor = {"corte": "sb_h_double_arrow", "ponta": "sb_h_double_arrow", "em_cima": "hand2", "fade": "hand2"}.get(tipo, "")
        cursor = "crosshair" if self.lamina and tipo in ("pedaco", "original") else cursor
        if self["cursor"] != cursor:
            self["cursor"] = cursor
        if tipo and not self.lamina:
            self.ed.dica(self.DICAS[tipo])

    def _rolou(self, e):
        """A roda do mouse, ou dois dedos no touchpad (cada volta vale 120)."""
        if e.state & (0x4 | 0x20000):                    # Ctrl ou Alt: zoom no lugar do mouse
            self.aproximar(1.43 ** (e.delta / 120), e.x)
        elif self.m:
            self.ver(self.ini - e.delta * ESCALA / 2 / self.esc)

    def _menu(self, e):
        o, t = self.sob(e.x, e.y), self.trecho
        no_trecho = t and t[0] <= self.frame(e.x) < t[1] and o[0] in ("pedaco", "ponta", "corte", "fade", "buraco")
        if not no_trecho:                                # (com o botão direito dentro dele, o trecho continua marcado)
            self._apertou(e)
        self.gesto = None
        if self.m is None or o[0] in (None, "regua", "mapa"):
            return "break"
        ed, menu, f = self.ed, tk.Menu(self, tearoff=0), round(self.frame(e.x))
        if no_trecho:
            menu.add_command(label="Copiar o trecho", command=ed.copiar)
            menu.add_command(label="Ouvir em volta", command=ed.ouvir)
            menu.add_command(label="Trocar pelo som do original", command=ed.completar)
            menu.add_command(label="Apagar o som do trecho", command=ed.apagar)
        elif o[0] == "buraco":
            menu.add_command(label="Completar com o original", command=lambda: ed.completar(o[1:]))
        elif o[0] in ("corte", "fade"):
            menu.add_command(label="Tirar o fade" if o[1] in self.m.fades else "Pôr fade cruzado −3 dB", command=ed.fade_no_corte)
            menu.add_command(label="Ouvir em volta", command=ed.ouvir)
        elif o[0] in ("pedaco", "ponta", "desceu"):
            p = self.m.pedacos[self.m.em(o[1]) if o[0] == "desceu" else o[1]]
            menu.add_command(label="Ouvir em volta", command=ed.ouvir)
            menu.add_command(label="Copiar", command=ed.copiar)
            menu.add_command(label="Cortar aqui", command=lambda: ed.cortar(f, "pedaco"))
            if p.fonte != ORIGINAL:
                menu.add_command(label="Trocar pelo som do original", command=lambda: ed.completar((p.ini, p.fim)))
            menu.add_command(label="Apagar (fica sem som)" if p.fonte != ORIGINAL else "Devolver ao original", command=ed.apagar)
        else:
            d = self.desce(max(0, min(self.m.dur - 1, f)))
            if not isinstance(d, str):
                menu.add_command(label="Descer para a faixa do português", command=lambda: ed.completar(d))
            menu.add_command(label="Cortar aqui", command=lambda: ed.cortar(f, "original"))
        if ed.copiado and not ed.nao_cola():
            menu.add_separator()
            menu.add_command(label=f"Colar o trecho copiado, em {ed.tempo(ed.copiado[1], True)}", command=ed.colar)
        menu.tk_popup(e.x_root, e.y_root)
        return "break"


# ------------------------------------------------------------------ as timelines guardadas
class Pool(tk.Frame):
    """A lista de timelines: em cima as O botão direito, ou o ⋯, renomeia, duplica, apaga e traz de outra o trecho marcado."""
    ALTO, CAPA = px(64), (px(64), px(36))

    def __init__(self, pai, ed, largura):
        super().__init__(pai, bg=PAINEL, width=largura)
        self.pack_propagate(False)
        self.ed, self.larg = ed, largura
        topo = tk.Frame(self, bg=PAINEL)
        topo.pack(fill="x", padx=(px(12), px(8)), pady=(px(8), px(4)))
        tk.Label(topo, text="TIMELINES", bg=PAINEL, fg=FRACO, font=TITULO, anchor="w").pack(side="left")
        Botao(topo, "Salvar cópia", ed.salvar_copia, font=LETRA_P, padx=px(6), dicas=ed.dica,
              dica="Guarda mais uma timeline igual a esta (Ctrl+Shift+S). A aberta já se salva sozinha.").pack(side="right")
        self.c = tk.Canvas(self, bg=PAINEL, highlightthickness=0, bd=0, takefocus=0, yscrollincrement=1)
        self.c.pack(fill="both", expand=True)
        self.trilho = tk.Frame(self.c, bg="#5c5c66")     # onde se está na lista, quando ela não cabe
        self.c["yscrollcommand"] = lambda a, b: (self.trilho.place(relx=1, x=-px(4), width=px(3), rely=float(a), relheight=float(b) - float(a))
                                                 if float(b) - float(a) < 1 else self.trilho.place_forget())
        self.negrito, self.fino = tkfont.Font(font=TITULO), tkfont.Font(font=LETRA_P)
        self.linhas, self.pintado, self.sobre, self.nome = [], None, None, None       # nome: a caixa de trocar o nome
        self.capas, self.pedidas = {}, set()             # {original: o quadrinho dele}
        for ev, f in (("<Motion>", self._passou), ("<Leave>", lambda e: self._marcar(None)), ("<ButtonRelease-1>", self._clicou),
                      ("<Button-3>", self._menu), ("<MouseWheel>", lambda e: self._rolar(e.delta * ESCALA / 2))):
            self.c.bind(ev, f)

    # ------------------------------------------------ desenho
    def refazer(self):
        """Olha a pasta de novo, e só desenha se algo mudou."""
        m, aberta = self.ed.m, self.ed.onde_salva
        todas = sorted(montagem.guardadas(), key=lambda g: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", g.nome.lower())])
        daqui = [g for g in todas if m and (g.arq == aberta or montagem.mesmo_original(g, m))]
        grupos = (("DESTE EPISÓDIO", daqui), ("OUTROS EPISÓDIOS", [g for g in todas if g not in daqui]))
        agora = [aberta] + [(g.arq, g.nome, g.vazios, self._quando(g), n) for n, gs in grupos for g in gs]
        if agora == self.pintado or self.nome:           # (com um nome sendo trocado, espera)
            return
        trocou, self.pintado, self.linhas, y = not self.pintado or self.pintado[0] != aberta, agora, [], 0
        self.c.delete("all")
        for titulo, gs in grupos:
            if gs:
                self.c.create_text(px(12), y + px(14), text=titulo, anchor="w", font=LETRA_P, fill="#6d6d76")
                y += px(26)
            for g in gs:
                self._linha(y, g, g.arq == aberta)
                self.linhas.append((y, g))
                y += self.ALTO
        self.c["scrollregion"] = 0, 0, self.larg, max(1, y + 8)
        self._marcar(None)
        if trocou:
            self._mostrar(aberta)
        self._pedir_capas({g.original for g in todas})

    def _mostrar(self, arq):
        """Rola até esta aparecer inteira. Devolve (y, a timeline) dela, ou None."""
        a = next(((y, g) for y, g in self.linhas if g.arq == arq), None)
        self.c.update_idletasks()
        alto, tudo = self.c.winfo_height(), float(self.c["scrollregion"].split()[3])
        if a and not self.c.canvasy(0) <= a[0] <= self.c.canvasy(alto) - self.ALTO:
            self.c.yview_moveto((a[0] - max(0, alto - self.ALTO) / 2) / tudo)
        return a

    def _linha(self, y, g, aberta):
        c, x = self.c, px(86)
        c.create_rectangle(0, y, self.larg, y + self.ALTO, fill="#41414b" if aberta else PAINEL, width=0, tags=(f"f{y}", "fundo"))
        if aberta:
            c.create_rectangle(0, y, px(4), y + self.ALTO, fill=DESTAQUE, width=0)
        c.create_rectangle(px(12), y + px(14), px(12) + self.CAPA[0], y + px(14) + self.CAPA[1], fill=FUNDO, width=0)
        c.create_image(px(12), y + px(14), image=self.capas.get(g.original, ""), anchor="nw", tags=montagem.lugar(g.original).stem)
        nome = self._em_duas(g.nome, self.larg - px(28) - x)           # (no canto fica o ⋯)
        y += px(6 if "\n" in nome else 14)
        c.create_text(x, y, text=nome, anchor="nw", font=TITULO, fill=ACESO if aberta else TEXTO)
        y += px(36 if "\n" in nome else 20)
        falta = f"{g.vazios} sem som" if g.vazios else "completa"
        c.create_text(x, y, text=falta, anchor="nw", font=LETRA_P, fill="#ff9d92" if g.vazios else "#7ae0b2")
        c.create_text(x + self.fino.measure(falta), y, text=" · " + self._quando(g), anchor="nw", font=LETRA_P, fill=FRACO)

    @staticmethod
    def _quando(g):
        """"hoje 19:14", "ontem" ou "27/12"."""
        dia, hora = montagem.quando(g.quando).split(" às ")
        return f"{dia} {hora}" if dia == "hoje" else dia

    def _em_duas(self, nome, larg):
        """O nome em até duas linhas. O que não couber some no meio: é o fim que distingue uma cópia da outra."""
        cabe = lambda t: self.negrito.measure(t) <= larg                       # noqa: E731
        palavras, um = nome.split(), ""
        while palavras and cabe(f"{um} {palavras[0]}".strip()):
            um = f"{um} {palavras.pop(0)}".strip()
        resto = " ".join(palavras)
        if not um:                                       # (uma palavra só, comprida)
            n = next(n for n in range(len(nome), 0, -1) if cabe(nome[:n]))
            um, resto = nome[:n], nome[n:]
        if not cabe(resto):
            resto = "…" + next(resto[k:].lstrip() for k in range(1, len(resto)) if cabe("…" + resto[k:].lstrip()))
        return f"{um}\n{resto}" if resto else um

    def _pedir_capas(self, originais):
        falta = [o for o in originais if o not in self.pedidas]
        self.pedidas.update(falta)

        def trabalho():
            for o in falta:
                if im := _capa(o):
                    self.ed.fila.put(lambda o=o, im=im: self._chegou(o, im))
        if falta:
            threading.Thread(target=trabalho, daemon=True).start()

    def _chegou(self, original, im):
        self.capas[original] = foto = ImageTk.PhotoImage(im, master=self)
        self.c.itemconfigure(montagem.lugar(original).stem, image=foto)

    # ------------------------------------------------ mouse
    def _em(self, e):
        """(y da linha, a timeline dela, é no ⋯?) debaixo do mouse, ou None."""
        y = self.c.canvasy(e.y)
        return next(((y0, g, e.x > self.larg - px(30) and y < y0 + px(24)) for y0, g in self.linhas if y0 <= y < y0 + self.ALTO), None)

    def _rolar(self, d):
        if self.c.yview() != (0.0, 1.0):
            self.c.yview_scroll(round(-d), "units")

    def _marcar(self, y):
        """A linha debaixo do mouse fica mais clara e ganha o ⋯."""
        if y == self.sobre and y is not None:
            return
        self.sobre, aberta = y, self.ed.onde_salva
        self.c.delete("mais")
        for y0, g in self.linhas:
            if g.arq != aberta:
                self.c.itemconfigure(f"f{y0}", fill="#34343b" if y0 == y else PAINEL)
        if y is not None:
            for k in range(3):
                x = self.larg - px(24) + px(6) * k
                self.c.create_oval(x, y + px(11), x + px(3), y + px(14), fill=ACESO, width=0, tags="mais")

    def _passou(self, e):
        a = self._em(e)
        self._marcar(a and a[0])
        self.ed.dica("" if not a else "Renomear, duplicar, apagar…" if a[2] else "Aberta: tudo o que você muda nela já fica salvo."
                     if a[1].arq == self.ed.onde_salva else "Clique para abrir. O botão direito mostra mais.")

    def _clicou(self, e):
        a = self._em(e)
        self.ed.tl.focus_set()
        if a and a[2]:
            self._menu(e)
        elif a:
            self.ed.abrir_guardada(a[1].arq)

    def _menu(self, e):
        a, ed = self._em(e), self.ed
        if not a:
            return
        menu, g, t = tk.Menu(self, tearoff=0), a[1], ed.tl.trecho
        if g.arq != ed.onde_salva:
            menu.add_command(label="Abrir", command=lambda: ed.abrir_guardada(g.arq))
            if ed.m and montagem.mesmo_original(g, ed.m):
                menu.add_command(label="Trazer dela " + (f"o trecho marcado ({ed.de_ate(*t)})" if t else "um trecho (marque ele antes)"),
                                 command=lambda: ed.trazer_de(g.arq), state="normal" if t else "disabled")
            menu.add_separator()
        menu.add_command(label="Renomear…", command=lambda: self.renomear(g.arq))
        menu.add_command(label="Duplicar", command=lambda: ed.duplicar(g.arq))
        menu.add_command(label="Apagar…", command=lambda: ed.apagar_guardada(g))
        menu.tk_popup(e.x_root, e.y_root)

    def renomear(self, arq):
        """Troca o nome ali mesmo na lista: Enter guarda, Esc desiste."""
        a = None if self.nome else self._mostrar(arq)
        if not a:
            return
        y, g = a
        self.nome = ent = tk.Entry(self.c, bg=FUNDO, fg=ACESO, insertbackground=ACESO, relief="flat", font=LETRA, highlightthickness=1,
                                   highlightbackground=DESTAQUE, highlightcolor=DESTAQUE)
        ent.insert(0, g.nome)
        ent.select_range(0, "end")
        ent.icursor("end")
        dentro = self.c.create_window(px(82), y + px(5), window=ent, anchor="nw", width=self.larg - px(88), height=px(38))

        def fechar(guardar):
            if self.nome is not ent:
                return
            nome, self.nome, self.pintado = ent.get().strip(), None, None
            self.c.delete(dentro)
            ent.destroy()
            self.ed.tl.focus_set()
            if guardar and nome and nome != g.nome:
                self.ed.renomear(arq, nome)
            else:
                self.refazer()
        for ev, sim in (("<Return>", True), ("<KP_Enter>", True), ("<Escape>", False), ("<FocusOut>", True)):
            ent.bind(ev, lambda e, sim=sim: fechar(sim))
        ent.focus_set()


def _capa(original):
    """O quadrinho de um episódio na lista: o guardado, ou um lido agora do vídeo. None se não deu."""
    f = montagem.GUARDADAS.parent / "capas" / f"{montagem.lugar(original).stem}.jpg"
    try:
        im = Image.open(f).convert("RGB")
        return im if im.size == Pool.CAPA else im.resize(Pool.CAPA, Image.LANCZOS)
    except OSError:
        pass
    try:
        import tocador
        if im := tocador.capa(original, Pool.CAPA):
            f.parent.mkdir(parents=True, exist_ok=True)
            im.save(f, quality=88)
        return im
    except Exception:                                    # noqa: BLE001 — é só um enfeite: a linha fica sem ele
        return None


# ------------------------------------------------------------------ a aba
class Monitor(tk.Frame):
    """Uma tela: a imagem, em cima dela o nome do que está passando e, sem imagem, o motivo."""

    def __init__(self, pai, clicou):
        super().__init__(pai, bg=PRETO)
        self.rotulo = tk.Label(self, bg=PRETO, fg=FRACO, font=TITULO, height=1)
        self.rotulo.pack(fill="x", padx=px(8), pady=(px(5), px(3)))
        self.tela = tk.Canvas(self, bg=PRETO, highlightthickness=0, bd=0, width=2, height=2)
        self.tela.pack(fill="both", expand=True)
        self.foto, self.tam, self.preto = None, (0, 0), None
        self.texto = self.tela.create_text(0, 0, fill="#6d6d76", font=letra(15), justify="center")
        self.tela.bind("<Button-1>", lambda e: clicou())
        self.tela.bind("<Configure>", lambda e: self._centro())

    def medir(self, tam):
        if tam != self.tam:
            antes, self.tam = self.foto, tam
            self.preto = Image.new("RGBA", tam, "#131316")
            self.foto = ImageTk.PhotoImage(self.preto)
            self.tela.delete("foto")
            self.tela.create_image(0, 0, image=self.foto, tags="foto")
            self.tela.tag_lower("foto")
            del antes
        self._centro()

    def _centro(self):
        x, y = self.tela.winfo_width() / 2, self.tela.winfo_height() / 2
        self.tela.coords("foto", x, y)
        self.tela.coords(self.texto, x, y)

    def por(self, im):
        if self.foto is not None:
            self.foto.paste(self.preto if im is None else im if im.size == self.tam else im.resize(self.tam))

    def dizer(self, rotulo, cor, texto=""):
        self.rotulo.configure(text=rotulo, fg=cor)
        self.tela.itemconfigure(self.texto, text=texto)


class Editor(tk.Frame):
    LADO, PAINEL_L, POOL_L = px(186), px(310), px(262)   # larguras: os cabeçalhos das faixas, o painel da direita e a lista
    FAIXAS = (("v2", "V2", "Português"), ("v1", "V1", "Original"), ("a1", "A1", "Original"), ("a2", "A2", "Português"))
    SOM = {"a1": "original", "a2": "portugues"}

    def __init__(self, pai, app):
        super().__init__(pai, bg=PRETO)
        self.app, self.m, self.toc, self.ondas, self.minis, self.relatorio = app, None, None, None, None, None
        self.fila = queue.SimpleQueue()                  # o que as threads têm a dizer: funções para rodar aqui
        self.visivel, self.novas, self.ate, self.volta, self.salvar_em = False, False, None, None, None
        self.carregando = self.gerando = self.aviso = None
        self.mexeu = self.pintou = 0.0                   # quando a agulha andou à mão, e quando a timeline foi refeita
        self.escuta = {"original": dict(mudo=True, solo=False), "portugues": dict(mudo=False, solo=False)}
        gosto = self._gosto()
        self.duas, self.v2 = gosto.get("duas", True), True               # uma tela ou duas; a imagem do português aparece?
        self.com_lista = gosto.get("lista", True)        # a lista de timelines aparece?
        self.faixa = gosto.get("faixa") or FAIXA         # o nome da faixa de som no arquivo que sai
        self.com_legenda = tk.BooleanVar(self, gosto.get("legenda", True))             # a legenda em português sai junto?
        self.onde_salva, self.vivas = None, {}           # {arquivo: (montagem, hora dele)}: as que já foram abertas, com o desfazer
        self.copiado = None                              # (cópia da montagem, começo, fim) do trecho copiado
        self.forma, self.tam, self.passando = 16 / 9, (0, 0), None
        self._montar()
        self._teclas()
        self._vazio()
        self.bind("<Configure>", lambda e: self._medidas())
        self.tique = self.after(100, self._tique)

    def _gosto(self, **novo):
        """O que a pessoa escolheu da última vez."""
        arq = montagem.GUARDADAS.parent / "editor.json"
        try:
            tem = json.loads(arq.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            tem = {}
        if novo:
            try:
                arq.parent.mkdir(parents=True, exist_ok=True)
                arq.write_text(json.dumps({**tem, **novo}), encoding="utf-8")
            except OSError:                              # (só a preferência se perde)
                pass
        return tem

    # ------------------------------------------------ janela
    def _montar(self):
        b = lambda pai, *a, **k: Botao(pai, *a, dicas=self.dica, **k)         # noqa: E731
        # em cima: o nome do episódio, quantas telas, e o que se abre e se gera
        topo = self.topo = tk.Frame(self, bg=PAINEL)
        topo.pack(fill="x", pady=(0, 1))
        self.btn_lista = b(topo, " Timelines", self._mostrar_lista, icone="lista", dica="Mostrar ou esconder a lista de timelines.")
        self.btn_lista.pack(side="left", padx=(px(8), px(2)))
        self.nome = tk.Label(topo, bg=PAINEL, fg=ACESO, font=letra(14, "bold"), anchor="w")
        self.nome.pack(side="left", padx=(px(12), px(8)), pady=px(7))
        self.btn_gerar = b(topo, "Gerar o som (.mka)", self.gerar, cor=DESTAQUE, tinta=ACESO, font=letra(13, "bold"),
                           dica="O som em português da A2, em AAC estéreo de 320 kbps, para juntar ao vídeo no MKVToolNix.")
        self.btn_opcoes = b(topo, "▾", self._menu_gerar, cor=DESTAQUE, tinta=ACESO, font=letra(13, "bold"), padx=px(7),
                            dica="O nome da faixa de som, e se a legenda em português sai junto.")
        self.btn_opcoes.pack(side="right", padx=(1, px(10)), pady=px(6))
        self.btn_gerar.pack(side="right", padx=(px(6), 0), pady=px(6))
        self.btn_abrir = b(topo, "Abrir…", self._menu_abrir, dica="Uma timeline guardada, ou a última comparação de novo.")
        self.btn_abrir.pack(side="right", padx=px(2))
        b(topo, "Atalhos", self._atalhos, dica="As teclas do Editor.").pack(side="right", padx=(px(2), px(2)))
        self.btn_duas = b(topo, " Duas telas", lambda: self._telas(True), icone="duas",
                          dica="O original e o português lado a lado, no mesmo ponto, para conferir a sincronia.")
        self.btn_duas.pack(side="right", padx=(0, px(14)))
        self.btn_uma = b(topo, " Uma tela", lambda: self._telas(False), icone="uma",
                         dica="Uma tela só: a V2 por cima da V1. Esconda a V2 para ver o original.")
        self.btn_uma.pack(side="right", padx=(px(8), 1))
        self.recado = tk.Label(topo, bg=PAINEL, fg=FRACO, font=LETRA, anchor="w")
        self.recado.pack(side="left", fill="x", expand=True, padx=px(8))
        self.pronto = None                               # o último som gerado: um clique no recado abre a pasta dele
        self.recado.bind("<Button-1>", lambda e: self.pronto and self.pronto.name in self.recado["text"] and sistema.mostrar(self.pronto))
        self.barra = tk.Canvas(self, height=3, bg=PAINEL, highlightthickness=0, bd=0)
        self.barra.pack(fill="x")
        self.barra.create_rectangle(0, 0, 0, 3, fill=DESTAQUE, outline="", tags="f")

        # embaixo: a timeline e os cabeçalhos das faixas
        self.linha = tk.Label(self, bg=PAINEL, fg=FRACO, font=LETRA_P, anchor="w", padx=px(12), pady=px(3))
        self.linha.pack(side="bottom", fill="x")
        baixo = tk.Frame(self, bg=PAINEL)
        baixo.pack(side="bottom", fill="x")
        cab = tk.Frame(baixo, bg=PAINEL, width=self.LADO)
        cab.pack(side="left", fill="y")
        cab.pack_propagate(False)
        self.relogio = tk.Label(cab, text="00:00:00:00", bg=PAINEL, fg=ACESO, font=letra(18, nome="Consolas"))
        self.relogio.place(x=0, y=1, width=self.LADO - 1, height=REGUA)
        self.cabs, self.sm = {}, {}
        for faixa, sigla, txt in self.FAIXAS:
            f = self.cabs[faixa] = tk.Frame(cab, bg="#303036")
            cor = "#3f9a70" if txt == "Português" else "#4a78bd"
            tk.Frame(f, bg=cor, width=px(4)).pack(side="left", fill="y")
            tk.Label(f, text=sigla, bg="#303036", fg=ACESO, font=letra(13, "bold")).place(x=px(12), y=px(2), height=px(20))
            tk.Label(f, text=txt, bg="#303036", fg=TEXTO, font=LETRA).place(x=px(40), y=px(2), height=px(20))
            if faixa == "v2":
                self.btn_v2 = b(f, " Esconder", self._esconder_v2, icone="filme", font=LETRA_P, padx=px(6), pady=0, cor="#45454d",
                                dica="Esconde ou mostra a imagem do português. O som não muda.")
                self.btn_v2.place(x=px(12), y=px(23), width=px(94), height=px(19))
            for k, (inicial, que) in enumerate((("S", "solo"), ("M", "mudo")) if faixa in self.SOM else ()):
                w = b(f, inicial, lambda f=self.SOM[faixa], q=que: self._escutar(f, q), font=TITULO, padx=0, pady=0, cor="#45454d",
                      dica={"solo": "Solo: ouvir só esta faixa.", "mudo": "Mudo: não ouvir esta faixa."}[que]
                      + (" O arquivo final leva sempre só a A2." if faixa == "a1" else ""))
                w.place(x=px(12) + px(32) * k, y=px(23), width=px(28), height=px(19))
                self.sm[self.SOM[faixa], que] = w
            if faixa in self.SOM:
                tk.Label(f, text="é o som final" if faixa == "a2" else "para comparar", bg="#303036", fg=FRACO, font=LETRA_P
                         ).place(x=px(80), y=px(23), height=px(19))
        self.tl = Timeline(baixo, self)
        self.tl.pack(side="left", fill="x", expand=True)

        # entre as duas partes: as ferramentas
        ferr = self.ferr = tk.Frame(self, bg=PAINEL)
        ferr.pack(side="bottom", fill="x", pady=(1, 0))
        esq, dir_ = tk.Frame(ferr, bg=PAINEL), tk.Frame(ferr, bg=PAINEL)
        esq.pack(side="left", padx=px(8), pady=px(5))
        dir_.pack(side="right", padx=px(8))
        self.fer = {}
        for nome, txt, acao, dica in (
                ("seta", " Seta", lambda: self._lamina(False), "Seta (A): escolher e arrastar."),
                ("lamina", " Lâmina", lambda: self._lamina(True), "Lâmina (B): cada clique corta a faixa em que se clica."),
                (None,) * 4,
                ("cortar", " Cortar", self.cortar, "Cortar na agulha (Ctrl+B): as duas faixas, ou só o pedaço escolhido."),
                ("fade", " Fade", self.fade_no_corte, "Pôr ou tirar o fade cruzado −3 dB do corte escolhido (Ctrl+T)."),
                ("completar", " Completar", self.completar, "Completar com o som do original (C). O mesmo que arrastar ele para baixo."),
                ("apagar", " Apagar", self.apagar, "Apagar o que está escolhido (Del): só o fade, se for um corte com fade."),
                (None,) * 4,
                ("copiar", " Copiar", self.copiar, "Copiar o trecho marcado, ou o pedaço escolhido (Ctrl+C)."),
                ("colar", " Colar", self.colar, "Colar no mesmo lugar do episódio (Ctrl+V). Serve entre timelines do mesmo original."),
                (None,) * 4,
                ("desfazer", "", self.desfazer, "Desfazer (Ctrl+Z)."), ("refazer", "", self.refazer, "Refazer (Ctrl+Y).")):
            if nome is None:
                tk.Frame(esq, bg=LINHA, width=1, height=px(18)).pack(side="left", padx=px(6))
                continue
            self.fer[nome] = b(esq, txt, acao, icone=nome, dica=dica, padx=px(7))
            self.fer[nome].pack(side="left", padx=1)
        self.zoom = Zoom(dir_, lambda v: self.tl.zoom_em(v))
        b(dir_, icone="tudo", acao=lambda: self.m and self.tl.tudo(), dica="Ver o episódio inteiro (Shift+Z).", padx=px(7)).pack(side="right")
        self.zoom.pack(side="right", padx=px(8))
        meio = tk.Frame(ferr, bg=PAINEL)
        meio.pack()
        for nome, acao, dica in (("antes", lambda: self.pular(-1), "Corte anterior (↑)."),
                                 ("menos1", lambda: self.andar(-1), "Um frame para trás (←)."),
                                 ("tocar", self.tocar, "Tocar e parar (espaço)."),
                                 ("mais1", lambda: self.andar(1), "Um frame para a frente (→)."),
                                 ("depois", lambda: self.pular(1), "Corte seguinte (↓).")):
            self.fer[nome] = b(meio, acao=lambda f=acao: self.m and f(), icone=nome, dica=dica, padx=px(14 if nome == "tocar" else 8))
            self.fer[nome].pack(side="left", padx=1, pady=px(5))

        # o lado: o que falta, os fades e o que está escolhido
        self.lado = tk.Frame(self, bg=PAINEL, width=self.PAINEL_L)
        self.lado.pack(side="right", fill="y", padx=(1, 0))
        self.lado.pack_propagate(False)

        def secao(titulo, **onde):
            f = tk.Frame(self.lado, bg=PAINEL)
            f.pack(**{"fill": "x", "padx": 12, **onde})
            topo = tk.Frame(f, bg=PAINEL)
            topo.pack(fill="x")
            a = tk.Label(topo, text=titulo, bg=PAINEL, fg=FRACO, font=TITULO, anchor="w")
            a.pack(side="left")
            return f, topo, a
        esco, _, _ = secao("ESCOLHIDO", side="bottom", pady=(px(6), px(10)))
        self.esc_txt = tk.Label(esco, bg=PAINEL, fg=TEXTO, font=LETRA, anchor="nw", justify="left", wraplength=self.PAINEL_L - px(26),
                                height=2)
        self.esc_txt.pack(fill="x", pady=(px(2), px(4)))
        self.esc_bot = tk.Frame(esco, bg=PAINEL, height=px(28))
        self.esc_bot.pack(fill="x")
        self.esc_bot.pack_propagate(False)
        fd, topo_fd, _ = secao("FADE CRUZADO −3 dB", side="bottom", pady=(px(6), px(6)))
        self.fd_txt = tk.Label(topo_fd, bg=PAINEL, fg=FRACO, font=LETRA_P, anchor="e")
        self.fd_txt.pack(side="right")
        fl = tk.Frame(fd, bg=PAINEL)
        fl.pack(fill="x", pady=(px(4), 0))
        self.dur_fade = tk.StringVar(value=str(FADE))
        ent = tk.Entry(fl, textvariable=self.dur_fade, width=3, bg=FUNDO, fg=ACESO, insertbackground=ACESO, relief="flat",
                       highlightthickness=1, highlightbackground=LINHA, highlightcolor=DESTAQUE, justify="center", font=NUMEROS)
        ent.pack(side="left", ipady=px(2))
        for ev in ("<Return>", "<Escape>"):
            ent.bind(ev, lambda e: self.tl.focus_set())
        tk.Label(fl, text="frames", bg=PAINEL, fg=FRACO, font=LETRA_P).pack(side="left", padx=(px(4), px(5)))
        self.btn_fades = b(fl, "Pôr todos", self.fades_em_todos, dica="Em todos os cortes que ainda não têm fade.", padx=px(6),
                           font=LETRA_P)
        self.btn_fades.pack(side="left")
        self.btn_sem = b(fl, "Tirar todos", self.sem_fades, dica="Para tirar um só, clique nele na timeline e aperte Del.", padx=px(6),
                         font=LETRA_P)
        self.btn_sem.pack(side="right")
        fa, topo_fa, self.fa_tit = secao("", fill="both", expand=True, pady=(px(8), px(4)))
        self.btn_tudo = b(topo_fa, "completar todos", self.completar_tudo, font=LETRA_P, padx=px(6),
                          dica="Põe o som do original em todos os lugares que estão sem som.")
        self.btn_tudo.pack(side="right")
        self.lista = tk.Listbox(fa, bg=FUNDO, fg=TEXTO, font=LETRA, relief="flat", bd=0, highlightthickness=0, activestyle="none",
                                selectbackground="#4a4a53", selectforeground=ACESO, exportselection=0, height=2, takefocus=0)
        self.lista.pack(fill="both", expand=True, pady=(px(5), 0))
        self.lista.bind("<<ListboxSelect>>", self._da_lista)
        self.lista.bind("<Double-Button-1>", lambda e: self.ouvir())
        self.lista.bind("<ButtonRelease-1>", lambda e: self.after_idle(self.tl.focus_set))
        self.itens = []

        # do outro lado, a lista de timelines; no meio, as telas
        self.pool = Pool(self, self, self.POOL_L)
        self.telas = tk.Frame(self, bg=PRETO)
        self.telas.pack(fill="both", expand=True)
        self.telas.pack_propagate(False)
        self.telas.grid_propagate(False)
        self.telas.rowconfigure(0, weight=1)
        tocar = lambda: (self.tl.focus_set(), self.tocar()) if self.m else None           # noqa: E731
        self.mon = Monitor(self.telas, tocar), Monitor(self.telas, tocar)
        self.telas.bind("<Configure>", lambda e: self._tamanho())

        # antes de haver montagem
        self.capa = tk.Frame(self, bg=PAINEL)
        self.capa_txt = tk.Label(self.capa, bg=PAINEL, fg=TEXTO, font=letra(16), justify="center", wraplength=px(640))
        self.capa_txt.pack(pady=(0, px(16)))
        self.capa_lista = tk.Frame(self.capa, bg=PAINEL)
        self.capa_lista.pack()
        self.fer["colar"].ligar(False)
        self._arrumar_telas()
        self._mostrar_lista(self.com_lista)

    def _mostrar_lista(self, sim=None):
        if sim is None:
            sim = not self.com_lista
            self._gosto(lista=sim)
        self.com_lista = sim
        if sim:
            self.pool.pack(side="left", fill="y", padx=(0, 1), before=self.telas)
        else:
            self.pool.pack_forget()
        self._luzes()
        self._medidas()

    def _teclas(self):
        t = self.tl
        so = lambda f: lambda e: (f(), "break")[1] if self.m else "break"     # noqa: E731
        self.teclas = {
                "<space>": self.tocar, "<Left>": lambda: self.andar(-1), "<Right>": lambda: self.andar(1),
                "<Shift-Left>": lambda: self.andar(-self._segundo()), "<Shift-Right>": lambda: self.andar(self._segundo()),
                "<Up>": lambda: self.pular(-1), "<Down>": lambda: self.pular(1), "<Home>": lambda: self.ir(0),
                "<End>": lambda: self.ir(self.m.dur - 1), "<slash>": self.ouvir, "c": self.completar, "C": self.completar,
                "<Control-t>": self.fade_no_corte, "<Control-b>": self.cortar, "<Control-B>": self.cortar,
                "b": lambda: self._lamina(True), "B": lambda: self._lamina(True), "a": lambda: self._lamina(False),
                "A": lambda: self._lamina(False), "<comma>": lambda: self.deslizar(-1), "<period>": lambda: self.deslizar(1),
                "i": lambda: self.marcar(0), "I": lambda: self.marcar(0), "o": lambda: self.marcar(1), "O": lambda: self.marcar(1),
                "<Control-c>": self.copiar, "<Control-v>": self.colar, "<Control-s>": self._salvar_ja,
                "<Control-Shift-s>": self.salvar_copia, "<Control-Shift-S>": self.salvar_copia,
                "<BackSpace>": self.apagar, "<Delete>": self.apagar, "<Control-z>": self.desfazer, "<Control-Shift-z>": self.refazer,
                "<Control-Shift-Z>": self.refazer, "<Control-equal>": lambda: t.aproximar(1.5), "<Control-plus>": lambda: t.aproximar(1.5),
                "<Control-minus>": lambda: t.aproximar(1 / 1.5), "Z": t.tudo, "<Escape>": self._soltar}
        for letra_ in "tcvsz":                           # (com o Caps Lock ligado, a letra chega maiúscula)
            self.teclas[f"<Control-{letra_.upper()}>"] = self.teclas[f"<Control-{letra_}>"]
        self.teclas.update({"<Control-y>": self.refazer, "<Control-Y>": self.refazer,
                            "<Control-KP_Add>": lambda: t.aproximar(1.5), "<Control-KP_Subtract>": lambda: t.aproximar(1 / 1.5)})
        for tecla, f in self.teclas.items():
            t.bind(tecla, so(f))

    def _medidas(self):
        """Quanto da altura fica para a timeline e quanto para as telas."""
        W, H = self.winfo_width(), self.winfo_height()
        if W < 50 or H < 50:
            return
        sobra = H - sum(w.winfo_reqheight() for w in (self.topo, self.barra, self.ferr, self.linha)) - 2
        lados = self.PAINEL_L + (self.POOL_L if self.com_lista else 0)
        telas = (W - lados) / 2 / self.forma + px(26)        # (com duas telas da maior largura que cabe)
        self.tl.medir(max(sobra * .45, sobra - telas))
        for faixa, w in self.cabs.items():
            y, h = self.tl.y[faixa]
            w.place(x=0, y=y, width=self.LADO - 1, height=h)
        for nome in ("seta", "lamina", "cortar", "fade", "completar", "apagar", "copiar", "colar"):
            self.fer[nome].encurtar(W < px(1440))
        for w in (self.btn_lista, self.btn_uma, self.btn_duas):
            w.encurtar(W < px(1140))

    def dica(self, txt):
        self.linha["text"] = txt

    def dizer(self, txt, erro=False):
        self.recado.configure(text=txt, fg="#ff9d92" if erro else FRACO)

    def progresso(self, f):
        self.barra.coords("f", 0, 0, self.barra.winfo_width() * f, 3)

    def tempo(self, frame, curto=False):
        """00:12:34:05 (horas, minutos, segundos e frames)."""
        por_s = float(self.m.rate) if self.m else 30
        s = int(frame / por_s + 1e-6)
        h, r = divmod(s, 3600)
        ff = int(round(frame - math.ceil(s * por_s - 1e-6))) if not curto else 0
        base = f"{h:02d}:{r // 60:02d}:{r % 60:02d}"
        return base if curto else f"{base}:{max(0, ff):02d}"

    def duracao(self, frames):
        """01:38:07 (minutos, segundos e frames)."""
        t = self.tempo(frames)
        return t[3:] if t.startswith("00:") else t

    def _segundo(self):
        return round(float(self.m.rate))

    # ------------------------------------------------ sem montagem
    def _vazio(self, txt=None):
        """A tela de quando não há nada aberto: o que fazer, e as montagens guardadas."""
        for w in self.capa_lista.winfo_children():
            w.destroy()
        self.capa_txt["text"] = txt or ("Compare um episódio e volte aqui: ele já abre montado.\n"
                                        "Ou continue um que você deixou no meio:")
        if not txt:
            recentes = montagem.guardadas()[:8]
            for g in recentes:
                Botao(self.capa_lista, f"{g.nome}   ·   {montagem.quando(g.quando)}", lambda a=g.arq: self.abrir_guardada(a), anchor="w",
                      cor="#34343a", dicas=self.dica).pack(fill="x", pady=px(2), ipadx=px(10), ipady=px(3))
            if not recentes:
                self.capa_txt["text"] = "Compare um episódio e volte aqui: ele já abre montado."
        self.capa.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.capa_txt.pack_configure(pady=(max(px(60), self.winfo_height() // 4), px(16)))
        self.capa.lift()

    def _menu_abrir(self):
        menu = tk.Menu(self, tearoff=0)
        recentes = montagem.guardadas()[:12]
        for g in recentes:
            menu.add_command(label=f"{g.nome}   ·   {montagem.quando(g.quando)}", command=lambda a=g.arq: self.abrir_guardada(a))
        if self.app.report is not None:
            if recentes:
                menu.add_separator()
            menu.add_command(label="Montar de novo a última comparação", command=lambda: self.da_comparacao(self.app.report))
        elif not recentes:
            menu.add_command(label="Compare um episódio primeiro", state="disabled")
        menu.tk_popup(self.btn_abrir.winfo_rootx(), self.btn_abrir.winfo_rooty() + self.btn_abrir.winfo_height() + 2)

    # ------------------------------------------------ abrir
    def mostrar(self):
        """A aba apareceu."""
        self.visivel = True
        self.tl.focus_set()
        r = self.app.report
        if r is not None and r is not self.relatorio and r.segments and not self.gerando:
            self.da_comparacao(r)
        elif self.m is None and not self.carregando:
            self._vazio()

    def esconder(self):
        self.visivel = False
        if self.toc:
            self.toc.parar()
            self.minis.esperar(True)
        self.salvar()

    def da_comparacao(self, r):
        self.relatorio = r
        minha = next((g for g in montagem.guardadas() if g.mexida and montagem.lugar(g.original) == montagem.lugar(r.a)), None)
        if minha and messagebox.askyesno(
                "Editor", f"Você já tem uma timeline deste episódio: “{minha.nome}”, mexida {montagem.quando(minha.quando)}.\n\n"
                "Continuar nela?\n\n“Não” abre esta comparação como uma timeline nova, e a outra continua na lista.",
                default="yes", parent=self):
            return self.abrir_guardada(minha.arq)
        self._carregar(lambda: montagem.da_comparacao(r), "Montando o episódio…")

    def abrir_guardada(self, arq):
        self.relatorio = self.app.report                 # (a comparação que já estava aberta não toma o lugar dela)
        if self.m and arq == self.onde_salva:            # é a que está aberta: outra que estivesse abrindo não abre mais
            self.carregando = None
            return self.capa.place_forget()

        def ler():                                       # (a que já esteve aberta volta com o que dá para desfazer nela)
            m, hora = self.vivas.get(arq, (None, None))
            return m if m and hora == arq.stat().st_mtime_ns else Montagem.ler(arq)
        self._carregar(ler, "Abrindo a timeline…", arq)

    def _carregar(self, ler, txt, lugar=None):
        """ler() roda fora da janela e devolve a montagem. lugar: o arquivo dela, se ela já era uma das guardadas."""
        if self.gerando:
            return self.dizer("Espere o som ficar pronto antes de abrir outra timeline.", True)
        self.carregando = vez = object()
        if self.m:                                       # (trocar de uma para outra é rápido: o aviso só aparece se demorar)
            self.aviso = self.after(500, lambda: self._vazio(txt) if self.carregando is vez else None)
        else:
            self._vazio(txt)

        def trabalho():
            try:
                import tocador                           # só agora: quem não usa o Editor não paga por ele
                m = ler()
                forma = tocador.forma(m.original)
                fim = lambda: self._abrir(m, forma, lugar)                                 # noqa: E731
            except ImportError as e:
                txt = SEM_AV if e.name in ("av", None) or "av" in str(e) else str(e)
                fim = lambda: self._falhou(txt)                                            # noqa: E731
            except Exception as e:                       # noqa: BLE001 — o motivo aparece na tela
                msg = str(e) or type(e).__name__
                fim = lambda: self._falhou(f"Não consegui abrir: {msg}")                   # noqa: E731
            self.fila.put(lambda: fim() if self.carregando is vez else None)
        threading.Thread(target=trabalho, daemon=True).start()

    def _falhou(self, txt):
        self.carregando = None
        if self.m:                                       # a que estava aberta continua
            self.capa.place_forget()
        else:
            self._vazio()
        messagebox.showerror("Editor", txt, parent=self)

    def _abrir(self, m, forma, lugar):
        import tocador
        self.salvar()
        onde, nova = None, lugar is None
        if self.m and montagem.mesmo_original(self.m, m):              # outra do mesmo episódio: abre no mesmo ponto
            onde = self.toc.onde(), self.tl.ini, self.tl.esc, self.tl.trecho
        if nova:
            lugar, m.nome = montagem.vaga(m)
        self.carregando, self.m, self.forma, self.onde_salva = None, m, forma, lugar
        self.capa.place_forget()
        if self.toc:                                     # (o que já foi lido dos vídeos que as duas têm continua servindo)
            for x in (self.toc, self.ondas, self.minis):
                x.trocar(m)
        else:
            chegou = lambda: setattr(self, "novas", True)              # noqa: E731
            self.toc = tocador.Tocador(m, self.tam if self.tam[0] else (854, 480),
                                       lambda e: self.fila.put(lambda: self._sem_som(e)), ver=())
            self.ondas, self.minis = tocador.Ondas(m, chegou), tocador.Miniaturas(m, chegou, self.tl.mini)
        self._escutar()
        self._medidas()
        self._arrumar_telas()
        self.nome["text"] = m.nome
        self.tl.abrir(m, self.ondas, self.minis)
        if onde:
            self.tl.ver(*onde[1:3])
            self.ir(onde[0])
            if onde[3]:
                self.tl.marcar(*onde[3])
        self._pedir_ondas(tudo=True)
        self.salvar(ja=nova)
        self._mudou(nada=True)
        self.pool.refazer()
        self.relogio["text"] = self.tempo(self.toc.onde())
        self.tl.focus_set()
        fora = m.faltam()
        if fora:
            self.dizer("Não encontrei " + ", ".join(Path(x).name for x in fora) + ". Esses pedaços ficam mudos.", True)
        else:
            n = len(m.buracos())
            self.dizer(f"{len(m.pedacos)} pedaços" + (f" · {n} lugar{'es' if n > 1 else ''} sem som" if n else ""))

    def _pedir_ondas(self, tudo=False):
        """Pede o desenho do som: primeiro o português, na ordem da timeline, e depois o original."""
        por_s = float(self.m.rate)
        self.ondas.pedir([(p.fonte, p.entra, p.entra + (p.fim - p.ini) / por_s) for p in self.m.pedacos])
        if tudo:
            self.ondas.pedir([(ORIGINAL, 0, self.m.dur / por_s)])

    def _sem_som(self, e):
        self.dizer(f"Não consegui tocar: {e}", True)

    def _fechar_midia(self, esperar=True):
        """esperar=False: quem ainda está lendo um vídeo acaba depois, sem segurar a janela."""
        for x in filter(None, (self.toc, self.ondas, self.minis)):
            if x is self.toc:
                x.parar(imagem=False)
            x.fechar() if esperar else threading.Thread(target=x.fechar, daemon=True).start()
        self.toc = self.ondas = self.minis = None

    def fechar(self):
        """O comparador vai fechar."""
        if self.gerando:
            self.gerando["parar"] = True
        for w, tarefa in ((self, self.tique), (self, self.aviso), (self.tl, self.tl.pendente)):
            if tarefa:
                w.after_cancel(tarefa)
        self.salvar()
        self._fechar_midia()

    def salvar(self, ja=False):
        """Guarda a aberta, se ela mudou (ja: mesmo se não mudou). Devolve se deu."""
        if self.m and (ja or self.salvar_em is not None):
            self.salvar_em = None
            try:
                self.m.guardar(self.onde_salva)
                self.vivas[self.onde_salva] = self.m, self.onde_salva.stat().st_mtime_ns
            except OSError as e:
                self.dizer(f"Não consegui guardar a timeline: {e.strerror or e}", True)
                return False
            self.pool.refazer()
        return True

    # ------------------------------------------------ a lista de timelines
    def _na_lista(self, fazer):
        """Faz uma mudança nos arquivos da lista e a redesenha. None, com o motivo na tela, se não deu."""
        try:
            return self.salvar() and fazer()
        except (OSError, ValueError, KeyError, TypeError) as e:
            self.dizer(f"Não consegui: {getattr(e, 'strerror', None) or e}", True)
        finally:
            self.pool.refazer()

    def _salvar_ja(self):
        if self.salvar(ja=True):
            self.dizer(f"Salva: “{self.m.nome}”. Ela também se salva sozinha a cada mudança.")

    def salvar_copia(self):
        if self.m:
            self.duplicar(self.onde_salva)

    def duplicar(self, arq):
        """Mais uma igual a esta na lista, com o nome pronto para ser trocado. A que está aberta continua aberta."""
        if novo := self._na_lista(lambda: montagem.duplicar(arq)):
            if not self.com_lista:
                self._mostrar_lista(True)
            self.update_idletasks()
            self.pool.renomear(novo)
            self.dizer("Cópia na lista: digite um nome e aperte Enter.")

    def renomear(self, arq, nome):
        nome = self._na_lista(lambda: montagem.renomear(arq, nome))
        if nome:
            for m in {id(m): m for m in (self.vivas.get(arq, (None,))[0], self.m if arq == self.onde_salva else None) if m}.values():
                m.nome, m.mexida = nome, True
            if arq == self.onde_salva:
                self.nome["text"] = nome

    def apagar_guardada(self, g):
        if self.gerando and g.arq == self.onde_salva:
            return self.dizer("Espere o som ficar pronto antes de apagar esta timeline.", True)
        if not messagebox.askyesno("Apagar timeline", f"Apagar “{g.nome}” da lista?\n\nO que você editou nela se perde. Os vídeos e os "
                                   "sons já gerados continuam no lugar.", default="no", parent=self):
            return
        if g.arq == self.onde_salva:
            self.salvar_em = self.carregando = None      # (senão ela voltaria a ser guardada)
            self._fechar_midia(esperar=False)
            self.m = self.tl.m = self.onde_salva = None
            self._vazio()
        self.vivas.pop(g.arq, None)
        self._na_lista(lambda: g.arq.unlink(missing_ok=True))
        if not self.m:
            self._vazio()                                # (a lista da tela vazia, já sem ela)

    def trazer_de(self, arq):
        """O trecho marcado, tirado de outra timeline da lista sem precisar abrir ela."""
        t = self.tl.trecho
        if t and (de := self._na_lista(lambda: Montagem.ler(arq))):
            self.trazer(de, *t)

    # ------------------------------------------------ o relógio da janela
    def _tique(self):
        espera = 200
        try:
            while True:
                try:
                    self.fila.get_nowait()()
                except queue.Empty:
                    break
            if self.toc and self.visivel:
                espera = self._quadro()
            if self.novas and self.visivel and time.monotonic() - self.pintou > .3:
                self.novas, self.pintou = False, time.monotonic()
                self.tl.pedir()
            if self.salvar_em is not None and time.monotonic() > self.salvar_em:
                self.salvar()
            if self.gerando:
                self.progresso(self.gerando["f"])
            elif self.visivel:
                self._do_comparador()
        finally:
            self.tique = self.after(espera, self._tique)

    def _quadro(self):
        """Mostra o que já está pronto. Devolve quantos ms esperar até olhar de novo."""
        f, tocando = self.toc.onde(), self.toc.tocando
        for nome, mon in self.vendo.items():
            q = self.toc.imagens[nome].pegar(f)
            if q:
                mon.por(q[1])
        if f != self.tl.agulha:
            self.tl.levar_agulha(f, seguir=tocando)
            self.relogio["text"] = self.tempo(f)
        self._rotulos(f)
        self.fer["tocar"].trocar("parar" if tocando else "tocar")
        if tocando and (f >= self.m.dur - 1 or self.ate is not None and f >= self.ate):
            self.toc.parar()
            if self.ate is not None and self.volta is not None:
                self.ir(self.volta)
            self.ate = None
        if self.toc.faltou:
            fora, self.toc.faltou = self.toc.faltou, set()
            self.dizer("Não abriu: " + ", ".join(Path(x).name for x in fora) + ". Veja se o disco dele está ligado.", True)
        mexendo = time.monotonic() - self.mexeu
        self.minis.esperar(tocando or mexendo < .35)
        return self.toc.falta() if tocando else 8 if mexendo < 1.0 else 60

    def _do_comparador(self):
        """Com uma comparação rodando atrás, o andamento dela aparece aqui também."""
        ocupado = bool(getattr(self.app, "busy", False) or getattr(self.app, "queue_running", False))
        if ocupado:
            self.dizer("Comparador: " + self.app.status.get())
        elif getattr(self, "_ocupado", False):
            self.dizer("Comparação pronta: use Abrir… para montar." if self.m else "")
        self._ocupado = ocupado

    # ------------------------------------------------ as telas
    def _telas(self, duas):
        if duas != self.duas:
            self.duas = duas
            self._gosto(duas=duas)
            self._arrumar_telas()

    def _esconder_v2(self):
        self.v2 = not self.v2
        self._arrumar_telas()
        self.tl.pedir()

    def _arrumar_telas(self):
        """Uma tela mostra a V2 por cima da V1; duas mostram as duas, lado a lado."""
        esq, dir_ = self.mon
        for k, mon in enumerate(self.mon):
            if k == 0 or self.duas:
                mon.grid(row=0, column=k, sticky="nsew")
            else:
                mon.grid_remove()
            self.telas.columnconfigure(k, weight=1 if k == 0 or self.duas else 0, uniform="telas" if self.duas else "")
        if self.duas:
            self.vendo = {"original": esq, "portugues": dir_} if self.v2 else {"original": esq}
        else:
            self.vendo = {"portugues": esq} if self.v2 else {"original": esq}
        for mon in self.mon:
            if mon not in self.vendo.values():
                mon.por(None)
        if self.toc:
            self.toc.ver(self.vendo, fundo=not self.duas)
            self.mexeu = time.monotonic()
        self.passando = None
        self._luzes()
        self._tamanho()

    def _tamanho(self):
        """As telas têm sempre o mesmo tamanho, o maior que cabe."""
        W, H = self.telas.winfo_width() // (2 if self.duas else 1) - 12, self.telas.winfo_height() - self.mon[0].rotulo.winfo_reqheight() - 16
        if W < 40 or H < 40:
            return
        w = min(W, round(H * self.forma))
        tam = (max(2, w // 2 * 2), max(2, round(w / self.forma) // 2 * 2))
        for mon in self.mon:
            mon.medir(tam)
        if tam != self.tam:
            self.tam = tam
            if self.toc:
                self.toc.tamanho(tam)
                self.mexeu = time.monotonic()

    def _rotulos(self, f):
        """Em cima de cada tela, o que ela está mostrando."""
        i = self.m.em(f)
        p = self.m.pedacos[i] if i is not None and self.m.pedacos[i].fonte != ORIGINAL else None
        agora = (p and p.fonte, p is None, self.duas, self.v2, self.tam)
        if agora == self.passando:
            return
        self.passando = agora
        esq, dir_ = self.mon
        org = "ORIGINAL", "#93c0fa"
        nome = p and Path(self.m.caminho(p.fonte)).stem
        pt = (nome if p and self.tam[0] < px(400) else f"PORTUGUÊS  ·  {nome}" if p else "PORTUGUÊS", "#7ae0b2")
        if self.duas:
            esq.dizer(*org)
            dir_.dizer(*pt, "" if p and self.v2 else "Aqui não há português" if self.v2 else "Imagem do português escondida")
        else:
            esq.dizer(*(pt if p and self.v2 else org))

    # ------------------------------------------------ andar e ouvir
    def tocar(self):
        self.ate = self.volta = None
        if self.toc.tocando:
            self.toc.parar()
        else:
            self.toc.tocar()
            self.mexeu = time.monotonic()

    def ir(self, frame):
        self.ate = None
        self.toc.ir(frame)
        self.mexeu = time.monotonic()
        self.tl.levar_agulha(self.toc.onde())
        self.relogio["text"] = self.tempo(self.toc.onde())

    def andar(self, frames):
        self.toc.parar()
        self.ir(self.toc.onde() + frames)
        self.tl.mostrar(self.toc.onde(), folga=0)

    def pular(self, para):
        """O corte (ou a borda de um buraco) anterior ou seguinte, de qualquer faixa."""
        f = self.toc.onde()
        pontos = sorted({0, self.m.dur - 1} | {v for p in self.m.pedacos for v in (p.ini, p.fim) if v < self.m.dur} | self.m.cortes_a)
        alvo = max((v for v in pontos if v < f), default=0) if para < 0 else min((v for v in pontos if v > f), default=f)
        self.ir(alvo)
        self.tl.mostrar(alvo)
        if not self.tl.trecho:                           # (um trecho marcado continua marcado: a outra ponta dele pode estar longe)
            self.tl.escolher(*(("corte", alvo) if alvo in self.m.cortes() else ("buraco", alvo) if self.m.buraco_em(alvo) else ()))

    def ouvir(self):
        """Toca de 2 s antes a 2 s depois do que está escolhido (ou da agulha), e volta."""
        a = self.tl.alvo()
        i, z = (a[1], a[-1]) if a else (self.toc.onde(),) * 2
        self.toc.parar()
        volta, um = self.toc.onde(), self._segundo()
        self.ir(max(0, i - 2 * um))
        self.toc.tocar()
        self.ate, self.volta, self.mexeu = min(self.m.dur - 1, z + 2 * um), volta, time.monotonic()

    def espiar(self, frame):
        """A imagem de um frame sem levar a agulha para lá (enquanto se arrasta uma ponta); None volta para a da agulha."""
        self.toc.espiar(frame)
        self.mexeu = time.monotonic()

    def ouve(self, faixa):
        solos = [f for f, v in self.escuta.items() if v["solo"]]
        return faixa in solos if solos else not self.escuta[faixa]["mudo"]

    def _escutar(self, faixa=None, que=None):
        if faixa:
            self.escuta[faixa][que] = not self.escuta[faixa][que]
        if self.toc:
            for f in self.escuta:
                self.toc.ligar(f, self.ouve(f))
        self._luzes()
        self.tl.pedir()

    def _luzes(self):
        for (faixa, que), w in self.sm.items():
            w.acender({"solo": "#b8912c", "mudo": "#a83a32"}[que] if self.escuta[faixa][que] else None)
        for w, sim in ((self.fer["seta"], not self.tl.lamina), (self.fer["lamina"], self.tl.lamina),
                       (self.btn_uma, not self.duas), (self.btn_duas, self.duas), (self.btn_lista, self.com_lista)):
            w.acender("#5a5a64" if sim else None)
        self.btn_v2.acender(None if self.v2 else "#a83a32")
        self.btn_v2.trocar("filme" if self.v2 else "sem_filme")
        self.btn_v2["text"] = " Esconder" if self.v2 else " Mostrar"

    # ------------------------------------------------ mudar
    def _mudou(self, nada=False, som=True):
        """Depois de qualquer mudança: a tela, o que está tocando e o arquivo guardado. nada: só mostra. som=False: o que se
        ouve e se vê é o mesmo de antes."""
        if not nada:
            self.salvar_em = time.monotonic() + .8
        if not nada and som:
            self.toc.mudou()
            self.mexeu = time.monotonic()
            self._pedir_ondas()
        self.passando = None
        if self.tl.alvo() is None:
            self.tl.sel = None
        self.tl.pedir()
        self._refazer_lista()
        self.escolheu()
        com = len(self.m.fades)
        n = len(set(self.m.emendas()) | set(self.m.fades))
        self.fd_txt["text"] = f"{com} de {n}"
        self.btn_sem.ligar(com > 0)
        self.btn_fades.ligar(com < n)
        self.fer["desfazer"].ligar(bool(self.m._voltar))
        self.fer["refazer"].ligar(bool(self.m._refazer))

    def desfazer(self):
        if self.m and self.m.desfazer():
            self._mudou()

    def refazer(self):
        if self.m and self.m.refazer():
            self._mudou()

    def completar(self, trecho=None):
        """O som do original no lugar do português: no trecho dado ou marcado, no pedaço do original escolhido, no buraco
        escolhido, ou no buraco em que a agulha está."""
        if not self.m:
            return
        alvo = self.tl.alvo()
        a = trecho or (alvo[1:] if alvo and alvo[0] in ("buraco", "trecho") else self.tl.desce(alvo[1]) if alvo and alvo[0] == "original"
                       else None) or self.m.buraco_em(self.toc.onde())
        if not a or isinstance(a, str):
            return self.dizer(a or "Escolha um lugar sem som, ou um pedaço do original.", True)
        a = tuple(a)
        if self.m.completar(*a):
            self.tl.sel = ("pedaco", a[0])
            self._mudou()
            self.dizer(f"{_s((a[1] - a[0]) / float(self.m.rate))} do original em {self.tempo(a[0], True)}.")

    def completar_tudo(self):
        n = self.m.completar_tudo()
        if n:
            self.tl.sel = None
            self._mudou()
            self.dizer(f"{n} lugar{'es completados' if n > 1 else ' completado'} com o som do original.")

    def cortar(self, frame=None, faixa=None):
        """Corta na agulha: o pedaço escolhido, se ela passa por ele; senão, as duas faixas. faixa: só
        "original" ou só "pedaco" (a do português), para a lâmina."""
        if not self.m:
            return
        f, a = self.toc.onde() if frame is None else frame, self.tl.alvo()
        if faixa is None and a and a[0] in ("original", "pedaco") and a[1] < f < a[2]:
            faixa = a[0]
        if self.m.cortar(f, a2=faixa != "original", original=faixa != "pedaco"):
            self._mudou(som=False)
            self.dizer(f"Cortado em {self.tempo(f)}" + {"original": ", só no original.", "pedaco": ", só no português."}.get(faixa, "."))
        else:
            self.dizer("Aqui já está cortado.", True)

    def aparar(self, i, lado, frame, corte):
        if self.m.aparar(i, lado, frame):
            self.tl.sel = ("corte", frame) if corte else ("pedaco", frame if lado == 0 else frame - 1)
            self._mudou()
        else:
            self.tl.pedir()

    def apagar(self):
        """O fade do corte escolhido; sem fade, o próprio corte, se o som é o mesmo dos dois lados. Ou o pedaço escolhido."""
        a = self.tl.alvo() if self.m else None
        if not a or a[0] == "buraco":
            return
        if a[0] == "corte":
            if self.m.tirar_fades([a[1]]):
                self._mudou()
            elif self.m.juntar(a[1]):
                self._mudou(som=False)
            else:
                self.dizer("Este corte não tem fade. Para apagar um pedaço, clique nele.", True)
        elif a[0] == "trecho":
            if self.m.limpar(a[1], a[2]):
                self._mudou()
        elif a[0] == "original":
            if self.m.juntar_original(a[1], a[2]):
                self._mudou(som=False)
            else:
                self.dizer("O original fica sempre inteiro: ele é a base da montagem.", True)
        elif self.m.apagar(self.m.em(a[1])):
            self.tl.sel = ("buraco", a[1])
            self._mudou()

    # ------------------------------------------------ copiar de uma timeline para outra
    def marcar(self, ponta):
        """I e O: o começo (0) ou o fim (1) do trecho fica na agulha. A outra ponta é a que já estava marcada; sem ela, a do
        pedaço (ou do lugar sem som) em que a agulha está."""
        if not self.m:
            return
        f, t = self.toc.onde(), self.tl.trecho
        if ponta and f >= self.m.dur - 1:                # (no fim do episódio a agulha para no último frame dele)
            f = self.m.dur
        n = max(0, f - 1) if ponta else f
        i = self.m.em(n)
        ini, fim = self.m.buraco_em(n) if i is None else (self.m.pedacos[i].ini, self.m.pedacos[i].fim)
        self.tl.marcar(*((t[0] if t and t[0] < f else ini, f) if ponta else (f, t[1] if t and t[1] > f else fim)))

    def copiar(self):
        """Guarda o trecho marcado, ou o pedaço escolhido, para colar noutra timeline do mesmo original."""
        a = self.tl.alvo() if self.m else None
        if not a or a[0] not in ("trecho", "pedaco"):
            return self.dizer("Escolha um pedaço do português, ou arraste por cima dele para marcar um trecho.", True)
        if not any(p.ini < a[2] and p.fim > a[1] for p in self.m.pedacos):
            return self.dizer("Não há som neste trecho para copiar.", True)
        self.copiado = self.m.copia(), a[1], a[2]        # (uma cópia: o que mudar nesta depois não muda o que foi copiado)
        self.fer["colar"].ligar(True)
        self.dizer(f"Copiado: {self.de_ate(*a[1:])}. Ctrl+V cola em outra timeline deste episódio.")

    def de_ate(self, a, z):
        return f"{self.tempo(a, True)} a {self.tempo(z, True)}"

    def nao_cola(self):
        """Por que o que foi copiado não pode ser colado aqui; None se pode."""
        if not self.copiado:
            return "Nada copiado: marque um trecho e aperte Ctrl+C."
        if not montagem.mesmo_original(self.m, self.copiado[0]):
            return f"O trecho copiado é de outro vídeo original: {Path(self.copiado[0].original).stem}."

    def colar(self):
        if not self.m:
            return
        if porque := self.nao_cola():
            return self.dizer(porque, True)
        self.trazer(*self.copiado)

    def trazer(self, de, a, z):
        """O trecho de outra timeline entra no mesmo lugar desta."""
        veio = self.m.trazer(de, a, z)
        self.tl.mostrar(a, z)
        self.tl.marcar(a, z)
        if not veio:
            return self.dizer(f"“{de.nome}” não tem som neste trecho." if veio is None else "Este trecho já está igual aqui.", veio is None)
        self._mudou()
        fora = sorted({Path(x).name for x in self.m.faltam()} & {Path(de.caminho(p.fonte)).name for p in de.pedacos})
        if fora:
            self.dizer("Não encontrei " + ", ".join(fora) + ". Esses pedaços ficam mudos.", True)
        else:
            self.dizer(f"Colado: {self.de_ate(a, z)}, de “{de.nome}”. Ctrl+Z desfaz.")

    def _pedaco(self):
        a = self.tl.alvo()
        return self.m.em(a[1]) if a and a[0] == "pedaco" else None

    def deslizar(self, frames):
        i = self._pedaco()
        if i is None:
            return self.dizer("Escolha um pedaço para adiantar ou atrasar.", True)
        if self.m.pedacos[i].fonte == ORIGINAL:
            return self.dizer("O som do original já está no lugar dele.", True)
        if self.m.deslizar(i, frames / float(self.m.rate)):
            self._mudou()
            self.dizer(f"Pedaço {'atrasado' if frames > 0 else 'adiantado'} em 1 frame.")

    def volume(self, db):
        i = self._pedaco()
        if i is not None and self.m.volume(i, self.m.pedacos[i].ganho + db):
            self._mudou()

    def _frames_do_fade(self):
        try:
            n = int(float(self.dur_fade.get().replace(",", ".")))
        except ValueError:
            n = FADE
        n = max(2, min(300, n))
        self.dur_fade.set(str(n))
        return n

    def fade_no_corte(self):
        """Põe ou tira o fade do corte escolhido, ou do mais perto da agulha."""
        if not self.m:
            return
        a, cortes = self.tl.alvo(), self.m.cortes()
        c = a[1] if a and a[0] == "corte" else min(cortes, key=lambda c: abs(c - self.toc.onde()), default=None)
        if c is None:
            return self.dizer("Ainda não há cortes entre dois pedaços.", True)
        self.tl.sel = ("corte", c)
        self.tl.mostrar(c)
        if c in self.m.fades:
            self.m.tirar_fades([c])
        elif not self.m.por_fades(self._frames_do_fade(), [c])[0]:
            self.dizer("Aqui o fade não cabe: os vídeos não têm mais som depois do corte.", True)
        self._mudou()

    def fades_em_todos(self):
        n, sem = self.m.por_fades(self._frames_do_fade())
        self._mudou()
        self.dizer((f"{n} fade{'s colocados' if n != 1 else ' colocado'}." if n else "Nenhum fade novo.")
                   + (f" {sem} corte{'s ficaram' if sem > 1 else ' ficou'} sem: não sobra som ali." if sem else ""))
        self.tl.focus_set()

    def sem_fades(self):
        n = self.m.tirar_fades()
        if n:
            self._mudou()
            self.dizer(f"{n} fade{'s tirados' if n != 1 else ' tirado'}.")

    def _lamina(self, sim):
        self.tl.lamina = sim
        self.tl.delete("sopro")
        self._luzes()

    def _soltar(self):
        self._lamina(False)
        self.tl.escolher()

    # ------------------------------------------------ o painel do lado
    def _refazer_lista(self):
        """O que falta, e o que já foi completado com o original, em ordem."""
        por_s = float(self.m.rate)
        faltam = [(a, z, "buraco") for a, z in self.m.buracos()]
        self.itens = sorted(faltam + [(p.ini, p.fim, "pedaco") for p in self.m.pedacos if p.fonte == ORIGINAL])
        self.lista.delete(0, "end")
        for k, (a, z, tipo) in enumerate(self.itens):
            txt = "sem som" if tipo == "buraco" else "original"
            self.lista.insert("end", f"  {self.tempo(a, True)[3:]}    {_s((z - a) / por_s)}    {txt}")
            self.lista.itemconfig(k, foreground="#ff9d92" if tipo == "buraco" else "#9fc4f5")
        n = len(faltam)
        self.fa_tit["text"] = f"SEM SOM ({n})" if n else "TUDO TEM SOM"
        self.btn_tudo.ligar(n > 0)

    def _da_lista(self, _e=None):
        s = self.lista.curselection()
        if not s or not self.m:
            return
        a, z, tipo = self.itens[s[0]]
        self.ir(a)
        self.tl.mostrar_perto(a, z, 4, 10)               # (perto o bastante para arrastar o original para baixo)
        self.tl.escolher(tipo, a)

    def escolheu(self):
        """Mostra no painel o que está escolhido, e o que dá para fazer com ele."""
        for w in self.esc_bot.winfo_children():
            w.destroy()
        por_s, a = float(self.m.rate), self.tl.alvo()
        botoes = []
        if not a:
            txt = "Nada. Clique num pedaço, num corte ou num lugar sem som."
        elif a[0] == "buraco":
            txt = f"Sem som: arraste o original para baixo.\n{self.tempo(a[1])} · {_s((a[2] - a[1]) / por_s, 2)}"
            botoes = [("Completar com o original", self.completar, "O mesmo que arrastar o original para baixo (C).")]
        elif a[0] == "corte":
            ant, dep = self.m.fades.get(a[1], (0, 0))
            txt = (f"Fade cruzado −3 dB\n{self.tempo(a[1])} · {ant + dep} frames" if ant + dep else
                   f"Corte sem fade\n{self.tempo(a[1])}")
            botoes = [("Tirar o fade", self.apagar, "Só este (Del).") if ant + dep else ("Pôr o fade", self.fade_no_corte, "Só neste (Ctrl+T)."),
                      ("Ouvir", self.ouvir, "Toca de 2 s antes a 2 s depois (/).")]
        elif a[0] == "original":
            txt = f"Original\n{self.tempo(a[1])} · {_s((a[2] - a[1]) / por_s, 2)}"
            if not isinstance(self.tl.desce(a[1]), str):
                botoes = [("Descer para o português", self.completar, "O mesmo que arrastar ele para baixo (C).")]
            else:
                txt = "Original, inteiro. Corte com Ctrl+B o pedaço que\nvocê quer levar para baixo."
        elif a[0] == "trecho":
            txt = f"Trecho\n{self.tempo(a[1])} · {_s((a[2] - a[1]) / por_s, 2)}"
            botoes = [("Copiar", self.copiar, "Para colar noutra timeline deste episódio (Ctrl+C)."),
                      ("Ouvir", self.ouvir, "Toca de 2 s antes a 2 s depois (/)."),
                      ("Pôr o original", self.completar, "O som do original no trecho inteiro (C).")]
        else:
            p = self.m.pedacos[self.m.em(a[1])]
            nome = "Som do original" if p.fonte == ORIGINAL else Path(self.m.caminho(p.fonte)).stem
            txt = (f"{nome}\n{self.tempo(p.ini)} · {_s((p.fim - p.ini) / por_s, 2)}"
                   + (f" · {p.ganho:+.0f} dB".replace("-", "−") if p.ganho else ""))
            botoes = [("Ouvir", self.ouvir, "Toca de 2 s antes a 2 s depois (/)."),
                      ("− dB", lambda: self.volume(-1), "Mais baixo."), ("+ dB", lambda: self.volume(1), "Mais alto.")]
            if p.fonte != ORIGINAL:
                botoes += [("◂ 1f", lambda: self.deslizar(-1), "Adianta o som deste pedaço 1 frame (,)."),
                           ("1f ▸", lambda: self.deslizar(1), "Atrasa o som deste pedaço 1 frame (.).")]
        self.esc_txt["text"] = txt
        for nome, acao, dica in botoes:
            Botao(self.esc_bot, nome, acao, dica=dica, padx=px(7), dicas=self.dica).pack(side="left", padx=(0, px(4)))

    def _atalhos(self):
        j = tk.Toplevel(self, bg=PAINEL)
        j.title("Atalhos do Editor")
        j.resizable(False, False)
        j.transient(self.winfo_toplevel())
        for k, (tecla, faz) in enumerate(ATALHOS):
            tk.Label(j, text=tecla, bg=PAINEL, fg=ACESO, font=LETRA, anchor="e").grid(row=k, column=0, sticky="e", padx=(px(18), px(12)), pady=px(3))
            tk.Label(j, text=faz, bg=PAINEL, fg=TEXTO, font=LETRA, anchor="w").grid(row=k, column=1, sticky="w", padx=(0, px(22)))
        tk.Label(j, bg=PAINEL).grid(row=99)
        for ev in ("<Escape>", "<space>", "<Return>"):
            j.bind(ev, lambda e: j.destroy())
        j.focus_set()

    # ------------------------------------------------ gerar o som
    def _menu_gerar(self):
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label=f"Nome da faixa de som: {self.faixa}…", command=self._nome_da_faixa)
        menu.add_checkbutton(label="Gerar também a legenda em português, se houver", variable=self.com_legenda,
                             command=lambda: self._gosto(legenda=self.com_legenda.get()))
        menu.tk_popup(self.btn_gerar.winfo_rootx(), self.btn_gerar.winfo_rooty() + self.btn_gerar.winfo_height() + 2)

    def _nome_da_faixa(self):
        nome = simpledialog.askstring("Nome da faixa de som", "O nome que o MKVToolNix e o player vão mostrar:",
                                      initialvalue=self.faixa, parent=self)
        if nome and nome.strip():
            self.faixa = nome.strip()
            self._gosto(faixa=self.faixa)
            self.dizer(f"A faixa de som vai se chamar “{self.faixa}”.")
        self.tl.focus_set()

    def gerar(self):
        if self.gerando:
            self.gerando["parar"] = True
            return
        if not self.m:
            return
        fora = self.m.faltam()
        if fora:
            return messagebox.showerror("Gerar o som", "Não encontrei " + ", ".join(Path(x).name for x in fora)
                                        + ".\n\nVeja se o disco dele está ligado.", parent=self)
        bs = self.m.buracos()
        if bs:
            onde = ", ".join(self.tempo(a, True)[3:] for a, _ in bs[:6]) + ("…" if len(bs) > 6 else "")
            if not messagebox.askyesno(
                    "Gerar o som", f"{len(bs)} lugar{'es ainda estão' if len(bs) > 1 else ' ainda está'} sem som: {onde}.\n\n"
                    f"No arquivo, {'eles ficam' if len(bs) > 1 else 'ele fica'} em silêncio. Gerar assim mesmo?", default="no", parent=self):
                return
        o = Path(self.m.original)
        saida = o.with_name(f"{o.stem} (áudio sincronizado).mka")
        tem = [x.name for x in (saida, Path(f"{o.with_suffix('')}{legenda.SAIDA}")) if x.exists() and (x == saida or self.com_legenda.get())]
        if tem and not messagebox.askyesno(
                "Gerar o som", (f"“{tem[0]}” já existe. Trocar pelo novo?" if len(tem) == 1 else
                                f"“{tem[0]}” e “{tem[1]}” já existem. Trocar pelos novos?"), default="yes", parent=self):
            return
        self.toc.parar()
        self.salvar()
        self.gerando = g = dict(f=0.0, parar=False)
        self.btn_gerar.configure(text="Cancelar")
        self.dizer("Gerando o som…")
        copia, nome, com_legenda = self.m.copia(), self.faixa, self.com_legenda.get()

        def trabalho():
            import tocador
            t = time.monotonic()
            try:
                fora = tocador.gerar(copia, saida, lambda f: g.update(f=f), lambda: g["parar"], nome)
                srts, frase = [], ""
                if com_legenda:                          # (o som já está pronto: um problema nela não estraga nada)
                    self.fila.put(lambda: self.dizer("O som está pronto. Agora a legenda…"))
                    try:
                        srts, frase = clipes.legendas(copia, copia.legendas, o.with_suffix(""))
                    except Exception as e:               # noqa: BLE001 — o motivo aparece na tela
                        frase = f"sem a legenda: {e or type(e).__name__}"
                abriu = sistema.mkvtoolnix_aberto()
                if abriu:
                    sistema.abrir_no_mkvtoolnix(o, saida, *srts)
                fim = lambda: self._gerou(saida, fora, abriu, time.monotonic() - t, srts=srts, frase=frase)       # noqa: E731
            except tocador.Parou:
                fim = lambda: self._gerou(None, None, False, 0, "Cancelado: nada foi gravado.")                   # noqa: E731
            except Exception as e:                       # noqa: BLE001 — o motivo aparece na tela
                msg = str(e) or type(e).__name__
                fim = lambda: self._gerou(None, None, False, 0, f"Não consegui gerar o som: {msg}")               # noqa: E731
            self.fila.put(fim)
        threading.Thread(target=trabalho, daemon=True).start()

    def _gerou(self, saida, fora, abriu, levou, erro=None, srts=(), frase=""):
        self.gerando = None
        self.progresso(0)
        self.btn_gerar.configure(text="Gerar o som (.mka)")
        self.pronto = saida
        if erro:
            self.dizer(erro, True)
            if not erro.startswith("Cancelado"):
                messagebox.showerror("Gerar o som", erro, parent=self)
            return
        certo = fora is not None and abs(fora) < 5
        self.dizer(f"Pronto em {levou:.0f} s: {saida.name}" + (f" · {frase}" if frase else "")
                   + (" · já está no MKVToolNix" if abriu else " · clique para ver"))
        registrar = getattr(self.app, "_record_created_file", None)
        if registrar:
            registrar(saida, "Som em português sincronizado")
            for srt in srts:
                registrar(srt, "Legenda em português nos tempos do original")
        if not certo:
            self.dizer(f"{saida.name} está pronto, mas " + ("não consegui conferir se ele ficou no lugar" if fora is None else
                       f"ele ficou {_s(abs(fora) / 1000, 3)} {'atrasado' if fora > 0 else 'adiantado'}") + ". Ouça antes de usar.", True)
