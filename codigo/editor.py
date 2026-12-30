"""
editor — a aba "Editor": a montagem numa timeline, sem sair do programa.

Em cima, uma tela ou duas (o original e o português lado a lado, para conferir a sincronia). Embaixo, as faixas de sempre:
  V2/A2  os vídeos em português, montados pela comparação. A A2, e só ela, vai para o arquivo final
  V1/A1  o original, inteiro (o som dele vem desligado: serve para comparar, e para completar o que falta em português)

O som cai sozinho na boca dos atores (a chave Sincronia fina), e o do original no volume do português (Volume igual): quem mede
os dois é o encaixe.py, atrás da janela, quando uma timeline abre.

O que se faz aqui: ouvir, cortar (Ctrl+B), descer um pedaço do original para a faixa do português, aparar, pôr e tirar fades
cruzados de -3 dB e gerar o .mka para o MKVToolNix, todo feito de novo (tocador.gerar) ou com o português copiado do vídeo
(sem_reencodar.gerar). Tudo o que muda é guardado sozinho (montagem.GUARDADAS). As contas são do montagem.py e quem toca é o
tocador.py, que só é carregado quando a primeira montagem abre.

À esquerda, o Pool: as timelines guardadas, quantas a pessoa quiser de cada original. Um trecho copiado numa (Ctrl+C) entra em outra
do mesmo original (Ctrl+V), sempre no mesmo lugar: é assim que ele continua sincronizado.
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
from tkinter import font as tkfont, messagebox

import numpy as np
from PIL import Image, ImageDraw, ImageTk

import clipes
import legenda
import montagem
import resumo
import sistema
from montagem import FADE, FAIXA, ORIGINAL, Montagem, curva
from pecas import (ACESO, AVISO, AZUL, DESTAQUE, FALTA, FRACO, FUNDO, LETRA, LETRA_P, LINHA, NUMEROS, PAINEL, PRETO, TEXTO,
                   TITULO, VERDE, Botao, Chave, Passos, Tabela, _rgb)
from sistema import ESCALA, letra, px

SEM_AV = ("Para usar o Editor falta instalar um componente, uma vez só. Cole no Prompt de Comando:\n\n"
          "python -m pip install av\n\nDepois feche o programa e abra de novo.")
ATALHOS = (
    ("Espaço", "tocar e parar"), ("← →", "um frame"), ("Shift ← →", "um segundo"), ("↑ ↓", "corte anterior e seguinte"),
    ("Home  End", "começo e fim da timeline"), ("/", "ouvir em volta do que está escolhido"),
    ("Ctrl+B", "cortar na agulha: as duas faixas, ou só o pedaço escolhido"), ("B  A", "lâmina e seta"),
    ("Arrastar para baixo", "pôr o som do original na faixa do português"), ("C", "o mesmo, pelo teclado"),
    ("N", "ir para o próximo da lista: o que está sem som, e o que convém ouvir"),
    ("Ctrl+T", "pôr ou tirar o fade do corte"), ("Del", "tirar o fade escolhido, ou apagar o pedaço"),
    ("I  O", "marcar o começo e o fim de um trecho (ou arraste por cima dele)"),
    ("Ctrl+C  Ctrl+V", "copiar o trecho, e colar em outra timeline do mesmo original"),
    ("Ctrl+S  Ctrl+Shift+S", "salvar (ela também se salva sozinha), e salvar uma cópia"),
    (",  .", "adiantar e atrasar o som do pedaço 1 frame (com Shift, 10 milésimos)"), ("Ctrl+Z  Ctrl+Y", "desfazer e refazer"),
    ("Ctrl + rolar", "zoom"), ("Ctrl e +   Ctrl e −", "aproximar e afastar"), ("Shift+Z", "ver a timeline inteira"),
    ("Esc", "soltar a escolha"))


def _s(segundos, casas=1):
    return f"{segundos:.{casas}f} s".replace(".", ",")


# ------------------------------------------------------------------ timeline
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
        for k, p in enumerate(m.pedacos):
            if (col := self._colunas(p.ini, p.fim)) is None:
                continue
            i, f = col
            de = "original" if p.fonte == ORIGINAL else "portugues"
            tipo[1, i:f] = TIPOS[de + off["portugues"]]
            partes, db = m.toca(k)
            db += p.ganho
            for (t, base), fim in zip(partes, [t * por_s for t, _ in partes[1:]] + [p.fim]):
                if c := self._colunas(max(p.ini, t * por_s), fim):       # (o som pode mudar de lugar no meio do pedaço)
                    alt[1, slice(*c)] = self._onda(p.fonte, max(t, self.frame(c[0]) / por_s) + base, c[1] - c[0], db)
            nome, dura = "original" if p.fonte == ORIGINAL else m.nome_do_video(p.fonte), self.ed.duracao(p.fim - p.ini)
            nomes.append((i, f, "a2", (f"{db:+.0f} dB  ".replace("-", "−") if round(db) else "") + nome, dura))
            if p.fonte != ORIGINAL:
                self._imagens(q, "v2", p.fonte, p.ini, p.fim, p.entra, "portugues" if self.ed.v2 else "portugues_off", not self.ed.v2)
                nomes.append((i, f, "v2", nome, dura))
        for a, z in m.silencios():
            if (z - a) * por_s * self.esc >= 1 and (c := self._colunas(a * por_s, z * por_s)):
                alt[1, slice(*c)] = 0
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
        """A timeline inteira, embaixo: onde falta, onde é o original, e que parte aparece na tela."""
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

    DICAS = {"regua": "Clique ou arraste para andar pela timeline.",
             "original": "Original: Ctrl+B corta na agulha; o pedaço cortado se arrasta para baixo, para a faixa do português.",
             "em_cima": "Falta português aqui: arraste o original para baixo e ele completa este lugar.",
             "desceu": "Este pedaço do original está na faixa do português.",
             "corte": "Corte: arraste para mudar de lugar · dois cliques (ou Ctrl+T) põem ou tiram o fade · / ouve em volta.",
             "fade": "Clique e aperte Del para tirar só este fade · dois cliques põem ou tiram.",
             "ponta": "Arraste para esticar ou encolher o pedaço.",
             "pedaco": "Clique para escolher, arraste para marcar um trecho · Ctrl+B corta na agulha · botão direito mostra mais.",
             "buraco": "Sem som: arraste o original de cima para cá, ou dê dois cliques.",
             "mapa": "A timeline inteira: arraste para andar. Vermelho é o que está sem som; azul, o que é do original."}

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
        grupos = (("DESTE VÍDEO", daqui), ("OUTROS VÍDEOS", [g for g in todas if g not in daqui]))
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
        novela, _, episodio = nome.rpartition(" - ")
        if novela and not cabe(nome) and cabe(novela) and cabe(episodio):
            return f"{novela}\n{episodio}"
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
        if len(g.pts) > 1:
            menu.add_command(label="Copiar a anotação dos capítulos", command=lambda: ed.anotar(g.arq))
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
    """O quadrinho de um vídeo na lista: o guardado, ou um lido agora do vídeo. None se não deu."""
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
        self.tela = tk.Canvas(self, bg=PRETO, highlightthickness=0, bd=0, width=2, height=px(2))
        self.tela.pack(fill="both", expand=True)
        self.foto, self.tam, self.preto = None, (0, 0), None
        self.texto = self.tela.create_text(0, 0, fill="#6d6d76", font=letra(14), justify="center")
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
    PASSOS = ("Compare um vídeo: ele abre aqui já montado, com o português no lugar certo.",
              "Complete o que ficou sem som: arraste o original para baixo.",
              "Gere o som. A faixa sai em pt-BR, com o nome que você escolher, e já entra no MKVToolNix, se ele estiver aberto.")
    AGORA = {                                            # o que dá para fazer com o que está escolhido, embaixo da timeline
        None: ("Espaço toca", "← → um frame", "↑ ↓ de corte em corte", "N vai ao próximo da lista", "Ctrl+B corta", "Ctrl+Z desfaz"),
        "buraco": ("Arraste o original para baixo, ou aperte C", "/ ouve em volta", "N vai ao próximo da lista"),
        "corte": ("Ctrl+T põe ou tira o fade", "/ ouve em volta", "↑ ↓ de corte em corte"),
        "original": ("Arraste para baixo, ou aperte C, para pôr este som no lugar do português", "Ctrl+B corta na agulha"),
        "trecho": ("Ctrl+C copia", "C põe o som do original no trecho inteiro", "/ ouve em volta", "Del apaga o som", "Esc solta"),
        "pedaco": ("/ ouve em volta", ", e . adiantam e atrasam o som 1 frame", "Ctrl+B corta na agulha", "Del apaga o som", "Esc solta"),
        "lamina": ("Lâmina: cada clique corta a faixa em que se clica", "A volta para a seta")}
    SOM = {"a1": "original", "a2": "portugues"}

    def __init__(self, pai, app):
        super().__init__(pai, bg=PRETO)
        self.app, self.m, self.toc, self.ondas, self.minis, self.relatorio = app, None, None, None, None, None
        self.fila = queue.SimpleQueue()                  # o que as threads têm a dizer: funções para rodar aqui
        self.visivel, self.novas, self.ate, self.volta, self.salvar_em = False, False, None, None, None
        self.carregando = self.gerando = self.aviso = None
        self.a_medir, self.vao = set(), {}               # os lugares cujo som ainda não foi medido; {corte: onde ele fica melhor}
        self.mexeu = self.pintou = 0.0                   # quando a agulha andou à mão, e quando a timeline foi refeita
        self.escuta = {"original": dict(mudo=True, solo=False), "portugues": dict(mudo=False, solo=False)}
        gosto = self._gosto()
        self.duas, self.v2 = gosto.get("duas", True), True               # uma tela ou duas; a imagem do português aparece?
        self.com_lista = gosto.get("lista", True)        # a lista de timelines aparece?
        self.com_legenda = tk.BooleanVar(self, gosto.get("legenda", True))             # a legenda em português sai junto?
        self.onde_salva, self.vivas = None, {}           # {arquivo: (montagem, hora dele)}: as que já foram abertas, com o desfazer
        self.copiado = None                              # (cópia da montagem, começo, fim) do trecho copiado
        self.medindo, self.sem_jeito = None, set()       # a medição do som que está rodando, e o que ela não conseguiu medir
        self.agora, self.ocupado = "", False             # agora: o que a linha de baixo diz, sem o mouse em cima de nada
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
        # em cima: o nome da timeline, quantas telas, e o que se abre e se gera
        topo = self.topo = tk.Frame(self, bg=PAINEL)
        topo.pack(fill="x", pady=(0, 1))
        self.btn_lista = b(topo, " Timelines", self._mostrar_lista, icone="lista", dica="Mostrar ou esconder a lista de timelines.")
        self.btn_lista.pack(side="left", padx=(px(8), px(2)))
        self.nome = tk.Label(topo, bg=PAINEL, fg=ACESO, font=letra(13, "bold"), anchor="w")
        self.nome_todo, self.fonte_nome = "", tkfont.Font(font=self.nome["font"])
        self.btn_gerar = b(topo, "Gerar o som (.mka)", self.gerar, cor=DESTAQUE, tinta=ACESO, font=letra(12, "bold"),
                           dica="AAC estéreo de 320 kbps, para juntar ao vídeo no MKVToolNix. A faixa sai em pt-BR, com o nome aqui "
                                "embaixo.")
        self.btn_opcoes = b(topo, "▾", self._menu_gerar, cor=DESTAQUE, tinta=ACESO, font=letra(12, "bold"), padx=px(7),
                            dica="Se a legenda em português sai junto com o som.")
        self.btn_opcoes.pack(side="right", padx=(1, px(10)), pady=px(6))
        self.btn_gerar.pack(side="right", padx=(px(6), 0), pady=px(6))
        self.btn_copiar = b(topo, "Gerar sem reencodar", lambda: self.gerar(True),
                            dica="Copia o português como está no vídeo e só refaz fades, cortes e o que veio do original. O nome da faixa "
                                 "e o pt-BR vão junto. Um pedaço pode ficar uns 10 ms fora do lugar.")
        self.btn_copiar.pack(side="right", padx=px(2))
        self.btn_abrir = b(topo, "Abrir…", self._menu_abrir, dica="Uma timeline guardada, ou a última comparação de novo.")
        self.btn_abrir.pack(side="right", padx=px(2))
        b(topo, "Atalhos", self._atalhos, dica="As teclas do Editor.").pack(side="right", padx=(px(2), px(2)))
        self.btn_duas = b(topo, " Duas telas", lambda: self._telas(True), icone="duas",
                          dica="O original e o português lado a lado, no mesmo ponto, para conferir a sincronia.")
        self.btn_duas.pack(side="right", padx=(0, px(14)))
        self.btn_uma = b(topo, " Uma tela", lambda: self._telas(False), icone="uma",
                         dica="Uma tela só: a V2 por cima da V1. Esconda a V2 para ver o original.")
        self.btn_uma.pack(side="right", padx=(px(8), 1))
        self.nome.pack(side="left", padx=(px(12), px(8)), pady=px(7))                    # (os botões primeiro: falta de lugar é com o nome)
        self.recado = tk.Label(topo, bg=PAINEL, fg=FRACO, font=LETRA, anchor="w")
        self.recado.pack(side="left", fill="x", expand=True, padx=px(8))
        # o último som gerado: (o arquivo, o recado dele, tudo sobre ele). Um clique no recado abre a pasta dele
        self.pronto = None, "", ""
        self.recado.bind("<Enter>", lambda e: self.dica(self.recado_inteiro()))
        self.recado.bind("<Leave>", lambda e: self.dica())
        self.recado.bind("<Button-1>", lambda e: self.pronto[0] and self.pronto[1] == self.recado["text"] and sistema.mostrar(self.pronto[0]))
        self.barra = tk.Canvas(self, height=px(3), bg=PAINEL, highlightthickness=0, bd=0)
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
        self.relogio = tk.Label(cab, text="00:00:00:00", bg=PAINEL, fg=ACESO, font=letra(17, nome="Consolas"))
        self.relogio.place(x=0, y=1, width=self.LADO - 1, height=REGUA)
        self.cabs, self.sm = {}, {}
        for faixa, sigla, txt in self.FAIXAS:
            f = self.cabs[faixa] = tk.Frame(cab, bg="#303036")
            cor = "#3f9a70" if txt == "Português" else "#4a78bd"
            tk.Frame(f, bg=cor, width=px(4)).pack(side="left", fill="y")
            tk.Label(f, text=sigla, bg="#303036", fg=ACESO, font=letra(12, "bold")).place(x=px(12), y=0, height=px(23))
            tk.Label(f, text=txt, bg="#303036", fg=TEXTO, font=LETRA).place(x=px(40), y=0, height=px(23))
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
                diz = tk.Label(f, text="é o som final" if faixa == "a2" else "para comparar", bg="#303036", fg=FRACO, font=LETRA_P)
                diz.place(x=px(80), y=px(23), height=px(19))
        self.a2_txt, self.chaves = diz, {}               # (a A2 é a última) o que o som dela faz sozinho
        for nome, txt, dica in (
                ("encaixa", "Sincronia fina", "O som em português cai na boca dos atores, e o que tocaria duas vezes num corte fica "
                                              "calado. A imagem não sai do lugar."),
                ("nivela", "Volume igual", "O som do original que você põe na A2 fica no volume do português. O português não muda.")):
            self.chaves[nome] = Chave(f, txt, lambda n=nome: self._automatico(n), dica, self.dica, "#303036")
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
                ("colar", " Colar", self.colar, "Colar no mesmo lugar (Ctrl+V). Serve entre timelines do mesmo original."),
                (None,) * 4,
                ("desfazer", "", self.desfazer, "Desfazer (Ctrl+Z)."), ("refazer", "", self.refazer, "Refazer (Ctrl+Y).")):
            if nome is None:
                tk.Frame(esq, bg=LINHA, width=1, height=px(18)).pack(side="left", padx=px(6))
                continue
            self.fer[nome] = b(esq, txt, acao, icone=nome, dica=dica, padx=px(7))
            self.fer[nome].pack(side="left", padx=1)
        self.zoom = Zoom(dir_, lambda v: self.tl.zoom_em(v))
        b(dir_, icone="tudo", acao=lambda: self.m and self.tl.tudo(), dica="Ver a timeline inteira (Shift+Z).", padx=px(7)).pack(side="right")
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

        def campo(pai, var, dica, **k):
            e = tk.Entry(pai, textvariable=var, bg=FUNDO, fg=ACESO, insertbackground=ACESO, relief="flat", highlightthickness=1,
                         highlightbackground=LINHA, highlightcolor=DESTAQUE, **k)
            for ev in ("<Return>", "<Escape>"):
                e.bind(ev, lambda _: self.tl.focus_set())
            e.bind("<Enter>", lambda _: self.dica(dica))
            e.bind("<Leave>", lambda _: self.dica())
            return e
        fx = tk.Frame(self.lado, bg=PAINEL)              # o nome da faixa de som, embaixo dos botões que geram ela
        fx.pack(fill="x", padx=px(12), pady=(px(8), 0))
        tk.Label(fx, text="Nome da faixa", bg=PAINEL, fg=TEXTO, font=LETRA_P).pack(side="left")
        tk.Label(fx, text="pt-BR", bg=PAINEL, fg=FRACO, font=LETRA_P).pack(side="right")
        self.nome_faixa = tk.StringVar(value=self._gosto().get("faixa") or FAIXA)
        self.ent_faixa = campo(fx, self.nome_faixa, "O nome que a faixa de som leva no arquivo, nos dois jeitos de gerar. Fica guardado "
                               "para os próximos episódios.", width=8, font=LETRA)
        self.ent_faixa.pack(side="left", fill="x", expand=True, padx=px(8), ipady=px(2))
        self.ent_faixa.bind("<FocusOut>", lambda e: self._da_faixa())

        def secao(titulo, **onde):
            f = tk.Frame(self.lado, bg=PAINEL)
            f.pack(**{"fill": "x", "padx": 12, **onde})
            topo = tk.Frame(f, bg=PAINEL)
            topo.pack(fill="x")
            a = tk.Label(topo, text=titulo, bg=PAINEL, fg=FRACO, font=TITULO, anchor="w")
            a.pack(side="left")
            return f, topo, a
        esco, self.esc_topo, _ = secao("ESCOLHIDO", side="bottom", pady=(px(6), px(10)))
        self.esc_txt = tk.Label(esco, bg=PAINEL, fg=TEXTO, font=LETRA, anchor="nw", justify="left", height=px(3))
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
        campo(fl, self.dur_fade, "Quantos frames o fade dura.", width=3, justify="center", font=NUMEROS).pack(side="left", ipady=px(2))
        tk.Label(fl, text="frames", bg=PAINEL, fg=FRACO, font=LETRA_P).pack(side="left", padx=(px(4), px(5)))
        self.btn_fades = b(fl, "Pôr todos", self.fades_em_todos, dica="Em todos os cortes que ainda não têm fade.", padx=px(6),
                           font=LETRA_P)
        self.btn_fades.pack(side="left")
        self.btn_sem = b(fl, "Tirar todos", self.sem_fades, dica="Para tirar um só, clique nele na timeline e aperte Del.", padx=px(6),
                         font=LETRA_P)
        self.btn_sem.pack(side="right")
        fa, topo_fa, self.fa_tit = secao("", fill="both", expand=True, pady=(px(8), px(4)))
        self.btn_tudo = b(topo_fa, "Completar todos", self.completar_tudo, font=LETRA_P, padx=px(6),
                          dica="Põe o som do original em todos os lugares que estão sem som.")
        self.btn_tudo.pack(side="right")
        self.fa_dica = tk.Label(fa, bg=PAINEL, fg=TEXTO, font=LETRA_P, anchor="w", justify="left", wraplength=self.PAINEL_L - px(26))
        self.fa_dica.pack(fill="x", pady=(px(3), 0))
        self.lista = Tabela(fa, [("", 58), ("", None), ("", 98)], escolheu=self._da_lista, abriu=lambda k: self.ouvir(),
                            botoes={2: self._resolver})
        self.lista.pack(fill="both", expand=True, pady=(px(5), 0))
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

        # antes de haver montagem: o que fazer, e as que ficaram no meio; ou só um aviso, enquanto uma abre
        self.capa = tk.Frame(self, bg=FUNDO)
        self.capa_txt = tk.Label(self.capa, bg=FUNDO, fg=TEXTO, font=letra(15), justify="center", wraplength=px(640))
        self.comeco = tk.Frame(self.capa, bg=FUNDO)
        Passos(self.comeco, self.PASSOS).pack(fill="x")
        f = tk.Frame(self.comeco, bg=FUNDO)
        f.pack(fill="x", pady=(px(12), 0))
        b(f, "Ir para a comparação", lambda: self.app.abas.select(0)).pack(side="left")
        self.recentes_tit = tk.Label(self.comeco, text="CONTINUE DE ONDE PAROU", bg=FUNDO, fg=FRACO, font=TITULO, anchor="w")
        self.recentes = Tabela(self.comeco, [("", None), ("", 150), ("", 170)], escolheu=self.abrir_guardada, alto=28)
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
                "<less>": lambda: self.deslizar(-1, True), "<greater>": lambda: self.deslizar(1, True),
                "n": self.proximo, "N": self.proximo,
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
        self.tl.medir(max(sobra * .45, sobra - max(telas, px(410))))             # (410: para a lista do que falta também aparecer)
        if sobra - self.tl.alto < px(400):                   # (senão, o título que menos faz falta dá o lugar dele para a lista)
            self.esc_topo.pack_forget()
        else:
            self.esc_topo.pack(fill="x", before=self.esc_txt)
        for faixa, w in self.cabs.items():
            y, h = self.tl.y[faixa]
            w.place(x=0, y=y, width=self.LADO - 1, height=h)
        junto = h < px(84)                                   # (a A2 baixinha: as duas chaves lado a lado)
        for k, (nome, w) in enumerate(self.chaves.items()):
            w.txt["text"] = (("Sincronia", "Volume") if junto else ("Sincronia fina", "Volume igual"))[k]
            w.place(x=px(12 + 94 * k if junto else 12), y=px(48 if junto else 47 + 19 * k))
        for nome in ("seta", "lamina", "cortar", "fade", "completar", "apagar", "copiar", "colar"):
            self.fer[nome].encurtar(W < px(1440))
        for w in (self.btn_lista, self.btn_uma, self.btn_duas):
            w.encurtar(W < px(1240))
        self._por_nome()

    def _por_nome(self, nome=None):
        """O nome da timeline, sem o meio quando é comprido demais: metade do lugar é dos recados."""
        self.nome_todo = t = self.nome_todo if nome is None else nome
        lugar = self.winfo_width() - sum(w.winfo_reqwidth() + px(12) for w in self.topo.winfo_children()
                                         if w not in (self.nome, self.recado))
        if self.fonte_nome.measure(t) > (cabe := max(px(110), lugar * .5)):
            n = next(n for n in range(len(t) // 2, 0, -1) if n == 1 or self.fonte_nome.measure(t[:n] + "…" + t[-n:]) <= cabe)
            t = t[:n].rstrip(" .-") + "…" + t[-n:].lstrip(" .-")
        self.nome["text"] = t

    def dica(self, txt=""):
        """Embaixo da timeline: o que faz o que está debaixo do mouse ou, sem nada ali, o que dá para fazer agora."""
        self.linha.configure(text=txt or self.agora, fg=TEXTO if txt else FRACO)

    def dizer(self, txt, erro=False):
        self.recado.configure(text=txt, fg=FALTA if erro else FRACO)

    def recado_inteiro(self):
        """O recado sem cortes ou, se ele é do último som gerado, tudo sobre esse som."""
        return self.pronto[2] if self.pronto[1] == self.recado["text"] else self.recado["text"]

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
        """A tela de quando não há nada aberto. txt: só um aviso, enquanto uma abre."""
        if txt:
            self.comeco.pack_forget()
            self.capa_txt["text"] = txt
            self.capa_txt.place(relx=.5, rely=.4, anchor="center")
        else:
            self.capa_txt.place_forget()
            self.recentes.sel = []
            self.recentes.por([(g.arq, [g.nome, (f"{g.vazios} sem som", FALTA) if g.vazios else ("completa", VERDE),
                                        (montagem.quando(g.quando), FRACO)]) for g in montagem.guardadas()[:12]])
            for w, onde in ((self.recentes_tit, dict(fill="x", pady=(px(24), px(4)))), (self.recentes, dict(fill="both", expand=True))):
                w.pack(**onde) if self.recentes.dados else w.pack_forget()
            self.comeco.pack(fill="both", expand=True, padx=px(20), pady=px(16))
        self.capa.place(relx=0, rely=0, relwidth=1, relheight=1)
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
            menu.add_command(label="Compare um vídeo primeiro", state="disabled")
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
                "Editor", f"Você já tem uma timeline deste vídeo: “{minha.nome}”, mexida {montagem.quando(minha.quando)}.\n\n"
                "Continuar nela?\n\n“Não” abre esta comparação como uma timeline nova, e a outra continua na lista.",
                default="yes", parent=self):
            return self.abrir_guardada(minha.arq)
        self._carregar(lambda: montagem.da_comparacao(r), "Montando a timeline…",
                       nome=resumo.titulo(Path(r.a).stem, self._lembra("titulos", {})))

    def abrir_guardada(self, arq):
        self.relatorio = self.app.report                 # (a comparação que já estava aberta não toma o lugar dela)
        if self.m and arq == self.onde_salva:            # é a que está aberta: outra que estivesse abrindo não abre mais
            self.carregando = None
            return self.capa.place_forget()

        def ler():                                       # (a que já esteve aberta volta com o que dá para desfazer nela)
            m, hora = self.vivas.get(arq, (None, None))
            return m if m and hora == arq.stat().st_mtime_ns else Montagem.ler(arq)
        self._carregar(ler, "Abrindo a timeline…", arq)

    def _lembra(self, que, senao):
        """O que a aba da comparação lembra de uma vez para a outra."""
        return getattr(self.app, "lembra", {}).get(que, senao)

    def _carregar(self, ler, txt, lugar=None, nome=None):
        """ler() roda fora da janela e devolve a montagem. lugar: o arquivo dela, se ela já era uma das guardadas. nome: o de uma
        que está nascendo, se não for o do arquivo."""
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
                fim = lambda: self._abrir(m, forma, lugar, nome)                           # noqa: E731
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

    def _abrir(self, m, forma, lugar, nome=None):
        import tocador
        self.salvar()
        onde, nova = None, lugar is None
        if self.m and montagem.mesmo_original(self.m, m):              # outra do mesmo original: abre no mesmo ponto
            onde = self.toc.onde(), self.tl.ini, self.tl.esc, self.tl.trecho
        if nova:
            lugar, m.nome = montagem.vaga(m, nome)
            m.ligar(nivela=self._gosto().get("nivela", True))          # (como a pessoa deixou da última vez)
        self._parar_de_medir()
        self.sem_jeito = set()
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
        self._por_nome(m.nome)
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
            quais, um = ", ".join(Path(x).stem for x in fora), len(fora) == 1
            self.dizer(f"Não encontrei {quais}: sem ele, esses pedaços ficam mudos." if um else
                       f"Não encontrei {len(fora)} vídeos desta timeline, e sem eles os pedaços ficam mudos: {quais}.", True)
        else:
            n = len(m.buracos())
            self.dizer(f"{len(m.pedacos)} pedaços" + (f" · {n} lugar{'es' if n > 1 else ''} sem som" if n else ""))

    def _pedir_ondas(self, tudo=False):
        """Pede o desenho do som: primeiro o português, na ordem da timeline, e depois o original."""
        por_s, m = float(self.m.rate), self.m
        bases = [[b for _, b in m.toca(i)[0]] for i in range(len(m.pedacos))]
        self.ondas.pedir([(p.fonte, min(bs) + p.ini / por_s, max(bs) + p.fim / por_s) for p, bs in zip(m.pedacos, bases)])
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
        """O programa vai fechar."""
        if self.gerando:
            self.gerando["parar"] = True
        self._parar_de_medir()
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
                m.nome = nome
                m.dela()
            if arq == self.onde_salva:
                self._por_nome(nome)

    def apagar_guardada(self, g):
        if self.gerando and g.arq == self.onde_salva:
            return self.dizer("Espere o som ficar pronto antes de apagar esta timeline.", True)
        if not messagebox.askyesno("Apagar timeline", f"Apagar “{g.nome}” da lista?\n\nO que você editou nela se perde. Os vídeos e "
                                   "os sons já gerados continuam no lugar.", default="no", parent=self):
            return
        if g.arq == self.onde_salva:
            self._parar_de_medir()
            self.salvar_em = self.carregando = None      # (senão ela voltaria a ser guardada)
            self._fechar_midia(esperar=False)
            self.m = self.tl.m = self.onde_salva = None
            self._vazio()
        self.vivas.pop(g.arq, None)
        self._na_lista(lambda: g.arq.unlink(missing_ok=True))
        if not self.m:
            self._vazio()                                # (a lista da tela vazia, já sem ela)

    def anotar(self, arq):
        """Copia de que capítulos esta timeline foi feita, no formato escolhido na aba da comparação."""
        m = self.m if arq == self.onde_salva else Montagem.ler(arq)
        txt = resumo.anotacao(resumo.titulo(Path(m.original).stem, self._lembra("titulos", {})), resumo.capitulos(m),
                              self._lembra("formato", 0))
        self.clipboard_clear()
        self.clipboard_append(txt)
        self.dizer("Anotação copiada: é só colar.")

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
                self._da_comparacao()
            if self.medindo:
                self.a2_txt["text"] = f"medindo… {self.medindo['f'] * 100:.0f}%"
            elif self.m and self.visivel and self.a_medir - self.sem_jeito:
                self._medir()                            # (mesmo com uma comparação rodando: sem isto, o que se ouve está fora do lugar)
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

    def _comparando(self):
        return bool(getattr(self.app, "busy", False) or getattr(self.app, "queue_running", False))

    def _da_comparacao(self):
        """A comparação que rodava atrás acabou: monta ela, se não há nada aberto. (O andamento aparece em cima, em todas as abas.)"""
        antes, self.ocupado = self.ocupado, self._comparando()
        r = self.app.report
        if antes and not self.ocupado and r is not None and r is not self.relatorio and r.segments:
            if self.m:
                self.dizer("Comparação pronta: use Abrir… para montar.")
            else:
                self.mostrar()

    # ------------------------------------------------ o som no lugar e no volume certos
    def _medir(self):
        """Mede, atrás da janela, o som dos pedaços que ainda não foram medidos (montagem.medir)."""
        self.medindo = g = dict(f=0.0, parar=False, m=self.m, onde=self.onde_salva, deu=None, acabou=threading.Event())
        self.a2_txt["text"], copia = "medindo…", self.m.copia()

        def trabalho():
            erro = None
            try:
                g["deu"] = copia.medir(lambda f: g.update(f=f), lambda: g["parar"])
            except Exception as e:                       # noqa: BLE001 — sem a medida, o som fica junto com a imagem, como antes
                erro = str(e) or type(e).__name__
            finally:
                g["acabou"].set()
            self.fila.put(lambda: self._mediu(g, erro))
        threading.Thread(target=trabalho, daemon=True).start()

    def _parar_de_medir(self):
        if self.medindo:
            self.medindo["parar"], self.medindo, self.a2_txt["text"] = True, None, "é o som final"

    def _mediu(self, g, erro):
        if g is not self.medindo:                        # (outra timeline foi aberta no meio)
            return
        self.medindo, self.a2_txt["text"] = None, "é o som final"
        foram, tapou = self.m.saber(*g["deu"]) if g["deu"] else (0, 0)
        self.sem_jeito = self.m.falta_medir()            # (o que não deu agora não se tenta de novo até ela reabrir)
        self._mudou()
        if erro:
            if Path(self.m.original).is_file():          # (se é o original que sumiu, isso já está dito)
                self.dizer(f"Não consegui medir o som: {erro}. Ele fica junto com a imagem.", True)
            return
        n, ouvir = sum(p.fonte != ORIGINAL for p in self.m.pedacos), len(self.m.duvidas())
        if self.m.encaixa and not self.gerando:
            self.dizer(f"Sincronia fina pronta em {n} pedaço{'s' if n != 1 else ''}."
                       + (f" {foram} corte{'s foram' if foram > 1 else ' foi'} para um lugar melhor." if foram else "")
                       + (f" O português tapou {tapou} buraquinho{'s' if tapou > 1 else ''}." if tapou else "")
                       + (f" Convém ouvir {ouvir if ouvir > 1 else 'um'} deles: na lista." if ouvir else ""))

    def _automatico(self, qual):
        """Liga ou desliga a sincronia fina ou o volume igual."""
        if not self.m:
            return
        sim = not getattr(self.m, qual)
        self.m.ligar(**{qual: sim})
        if qual == "nivela":
            self._gosto(nivela=sim)                      # (vale para as próximas timelines também)
        self._mudou()
        self.dizer({("encaixa", True): "Sincronia fina ligada: o som cai na boca dos atores.",
                    ("encaixa", False): "Sincronia fina desligada: o som fica junto com a imagem do arquivo.",
                    ("nivela", True): "Volume igual ligado: o original toca no volume do português.",
                    ("nivela", False): "Volume igual desligado: o original toca no volume dele."}[qual, sim])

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
        W = self.telas.winfo_width() // (2 if self.duas else 1) - px(12)
        H = self.telas.winfo_height() - self.mon[0].rotulo.winfo_reqheight() - px(16)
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
        nome = p and self.m.nome_do_video(p.fonte)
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
        self.passando, self.a_medir = None, self.m.falta_medir()
        for nome, chave in self.chaves.items():
            chave.por(getattr(self.m, nome))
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
        if ponta and f >= self.m.dur - 1:                # (no fim a agulha para no último frame dele)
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
        self.dizer(f"Copiado: {self.de_ate(*a[1:])}. Ctrl+V cola em outra timeline deste vídeo.")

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
            return self.dizer("Este trecho já está igual aqui." if veio is not None else f"“{de.nome}” não tem som neste trecho.",
                              veio is None)
        self._mudou()
        fora = sorted({Path(x).name for x in self.m.faltam()} & {Path(de.caminho(p.fonte)).name for p in de.pedacos})
        if fora:
            self.dizer("Não encontrei " + ", ".join(fora) + ". Esses pedaços ficam mudos.", True)
        else:
            self.dizer(f"Colado: {self.de_ate(a, z)}, de “{de.nome}”. Ctrl+Z desfaz.")

    def _pedaco(self):
        a = self.tl.alvo()
        return self.m.em(a[1]) if a and a[0] == "pedaco" else None

    def deslizar(self, para, pouco=False):
        """Atrasa (para = 1) ou adianta (-1) o som do pedaço escolhido: 1 frame, ou 10 milésimos de segundo."""
        i = self._pedaco()
        if i is None:
            return self.dizer("Escolha um pedaço para adiantar ou atrasar.", True)
        if self.m.pedacos[i].fonte == ORIGINAL:
            return self.dizer("O som do original já está no lugar dele.", True)
        if self.m.deslizar(i, para * (.01 if pouco else 1 / float(self.m.rate))):
            self._mudou()
            self.dizer(self._a_mao(self.m.pedacos[i]) or "O som voltou para o lugar.")

    @staticmethod
    def _a_mao(p):
        return f"Som {'atrasado' if p.mao > 0 else 'adiantado'} {abs(p.mao) * 1000:.0f} ms à mão." if abs(p.mao) >= .0005 else ""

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
        if self.m:
            self.escolheu()

    def _soltar(self):
        self._lamina(False)
        self.tl.escolher()

    # ------------------------------------------------ o painel do lado
    def _refazer_lista(self):
        """O que está sem som, o que convém ouvir, os cortes que ficam melhores noutro lugar e, no fim, o que já foi completado com
        o original."""
        por_s, self.vao = float(self.m.rate), self.m.melhores()
        self.itens = sorted([(a, z, "buraco") for a, z in self.m.buracos()] + [(a, z, "ouvir") for a, z in self.m.duvidas()]
                            + [(c, c + 1, "corte") for c in self.vao]
                            + [(p.ini, p.fim, "original") for p in self.m.pedacos if p.fonte == ORIGINAL])
        linhas = []
        for tipo, titulo, botao, cor in (("buraco", "SEM SOM", "Completar", FALTA), ("ouvir", "CONVÉM OUVIR", "Já ouvi", AVISO),
                                         ("corte", "MELHOR NO SILÊNCIO", "Mover", AVISO),
                                         ("original", "COM O SOM DO ORIGINAL", "Tirar", AZUL)):
            seus = [(a, z) for a, z, t in self.itens if t == tipo]
            if seus:
                linhas.append((None, [f"{titulo} ({len(seus)})"]))
                linhas += [((tipo, a), [(self.tempo(a, True)[3:] if a < 3600 * por_s else self.tempo(a, True), cor),
                                        (self._para_onde(a, True) if tipo == "corte" else resumo.segundos((z - a) / por_s), cor), botao])
                           for a, z in seus]
        self.lista.por(linhas)
        faltam, ouvir = (sum(t == tipo for *_, t in self.itens) for tipo in ("buraco", "ouvir"))
        self.fa_tit.configure(text="O QUE FALTA" if faltam or ouvir else "TUDO TEM SOM", fg=FRACO if faltam or ouvir else VERDE)
        self.fa_dica["text"] = (
            "Clique num deles, ou em Completar." if faltam else
            "A música não ajudou a acertar o som destes. Ouça e, se precisar, corrija com as teclas , e ." if ouvir else
            "Já dá para gerar. Se quiser, mova estes cortes: a música passa melhor ao lado." if self.vao else
            "Já dá para gerar o som (.mka).")
        self.btn_tudo.ligar(faltam)

    def _para_onde(self, corte, curto=False):
        """Quanto este corte andaria para ficar no silêncio."""
        n = self.vao[corte] - corte
        quanto = f"{abs(n)} frame{'s' if abs(n) > 1 else ''}"
        return (f"{quanto} ▸" if n > 0 else f"◂ {quanto}") if curto else f"{quanto} {'depois' if n > 0 else 'antes'}"

    def proximo(self):
        """O próximo da lista que ainda pede alguma coisa, depois da agulha; do último, volta ao primeiro."""
        f, pedem = self.toc.onde(), [(tipo, a) for a, _, tipo in self.itens if tipo != "original"]
        if not pedem:
            return self.dizer("Tudo tem som, e não há nada para conferir.")
        self.lista.escolher(next((x for x in pedem if x[1] > f), pedem[0]))

    def _da_lista(self, chave):
        """Um clique numa linha: vai para lá, com a timeline perto o bastante para arrastar o original para baixo."""
        tipo, a = chave
        z = next(z for x, z, t in self.itens if (t, x) == chave)
        self.ir(a)
        self.tl.mostrar_perto(a, z, 4, 10)
        self.tl.escolher(tipo if tipo in ("buraco", "corte") else "pedaco", a)
        self.after_idle(self.tl.focus_set)

    def _resolver(self, chave):
        """O botão de uma linha: completa, diz que já ouviu, leva o corte para o silêncio, ou tira o som do original dali."""
        self.lista.escolher(chave)
        if chave[0] == "buraco":
            self.completar()
        elif chave[0] == "original":
            self.apagar()
        elif chave[0] == "corte":
            anda = self._para_onde(chave[1])
            if (novo := self.m.ao_silencio(chave[1])) is not None:
                self.tl.sel = ("corte", novo)
                self._mudou()
                self.dizer(f"O corte andou: ele estava no meio da música e ficou {anda}. Ctrl+Z desfaz.")
        elif self.m.ouvi(self.m.em(chave[1])):
            self._mudou(som=False)

    def escolheu(self):
        """Mostra no painel o que está escolhido, e o que dá para fazer com ele."""
        for w in self.esc_bot.winfo_children():
            w.destroy()
        por_s, a = float(self.m.rate), self.tl.alvo()
        self.agora = "   ·   ".join(self.AGORA["lamina" if self.tl.lamina else a and a[0]])
        self.dica()
        onde = a[1] if a and a[0] in ("buraco", "pedaco", "corte") else None
        self.lista.escolher(*((t, x) for x, _, t in self.itens if x == onde and (t == "corte") == (a[0] == "corte")), avisar=False,
                            rolar=False)
        botoes = []
        if not a:
            txt = "Nada. Clique num pedaço, num corte ou num lugar sem som, na timeline."
        elif a[0] == "buraco":
            txt = f"Sem som: arraste o original para baixo.\n{self.tempo(a[1])} · {_s((a[2] - a[1]) / por_s, 2)}"
            botoes = [("Completar com o original", self.completar, "O mesmo que arrastar o original para baixo (C).")]
        elif a[0] == "corte":
            ant, dep = self.m.fades.get(a[1], (0, 0))
            txt = (f"Fade cruzado −3 dB\n{self.tempo(a[1])} · {ant + dep} frames" if ant + dep else
                   f"Corte sem fade\n{self.tempo(a[1])}"
                   + (f"\nA música passa melhor {self._para_onde(a[1])}." if a[1] in self.vao else ""))
            botoes = [("Tirar o fade", self.apagar, "Só este (Del).") if ant + dep else
                      ("Pôr o fade", self.fade_no_corte, "Só neste (Ctrl+T)."),
                      ("Ouvir", self.ouvir, "Toca de 2 s antes a 2 s depois (/).")]
        elif a[0] == "original":
            txt = f"Original\n{self.tempo(a[1])} · {_s((a[2] - a[1]) / por_s, 2)}"
            if not isinstance(self.tl.desce(a[1]), str):
                botoes = [("Descer para o português", self.completar, "O mesmo que arrastar ele para baixo (C).")]
            else:
                txt = "Original, inteiro. Corte com Ctrl+B o pedaço que\nvocê quer levar para baixo."
        elif a[0] == "trecho":
            txt = f"Trecho\n{self.tempo(a[1])} · {_s((a[2] - a[1]) / por_s, 2)}"
            botoes = [("Copiar", self.copiar, "Para colar noutra timeline deste vídeo (Ctrl+C)."),
                      ("Ouvir", self.ouvir, "Toca de 2 s antes a 2 s depois (/)."),
                      ("Pôr o original", self.completar, "O som do original no trecho inteiro (C).")]
        else:
            i = self.m.em(a[1])
            p, auto = self.m.pedacos[i], self.m.toca(i)[1]
            nome = "Som do original" if p.fonte == ORIGINAL else self.m.nome_do_video(p.fonte)
            db = f" · {p.ganho + auto:+.1f} dB".replace("-", "−").replace(".", ",").replace(",0 ", " ") if p.ganho or auto else ""
            txt = f"{nome}\n{self.tempo(p.ini)} · {_s((p.fim - p.ini) / por_s, 2)}{db}\n{self._do_som(p)}"
            botoes = [("Ouvir", self.ouvir, "Toca de 2 s antes a 2 s depois (/)."),
                      ("− dB", lambda: self.volume(-1), "Mais baixo."), ("+ dB", lambda: self.volume(1), "Mais alto.")]
            if p.fonte != ORIGINAL:
                botoes += [("◂ 1f", lambda: self.deslizar(-1), "Adianta o som deste pedaço 1 frame (,). Com Shift, 10 milésimos."),
                           ("1f ▸", lambda: self.deslizar(1), "Atrasa o som deste pedaço 1 frame (.). Com Shift, 10 milésimos.")]
        self.esc_txt.configure(text=txt, wraplength=0 if a else self.PAINEL_L - px(26))
        for nome, acao, dica in botoes:
            Botao(self.esc_bot, nome, acao, dica=dica, padx=px(7), dicas=self.dica).pack(side="left", padx=(0, px(4)))

    def _do_som(self, p):
        """O que a sincronia fina e a mão fizeram com o som deste pedaço."""
        mao, partes = self._a_mao(p), self.m.atrasos(p)
        if p.fonte == ORIGINAL:
            return "No volume do português." if self.m.nivela and self.m.niveis else ""
        if not self.m.encaixa or not partes:
            return mao
        if mao:
            return mao
        if any(como in ("nada", "video") for _, _, como in partes):
            return "Aqui a música não ajudou: ouça este."
        if abs(partes[0][1]) >= 1:                       # (uma música que se repete: a dos créditos)
            return f"A música daqui estava {_s(abs(partes[0][1]), 1)} {'atrasada' if partes[0][1] > 0 else 'adiantada'}."
        ms = [f"{abs(d) * 1000:.0f} ms {'atrasado' if d > 0 else 'adiantado'}" for _, d, _ in partes if abs(d) >= .0005]
        if len(ms) > 1:
            return f"Corrigido: {ms[0]}, {ms[1].replace(' ms', '')}."
        return f"O som do vídeo estava {ms[0]}." if ms else "O som do vídeo já estava no lugar."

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
        menu.add_checkbutton(label="Gerar também a legenda em português, se houver", variable=self.com_legenda,
                             command=lambda: self._gosto(legenda=self.com_legenda.get()))
        menu.tk_popup(self.btn_gerar.winfo_rootx(), self.btn_gerar.winfo_rooty() + self.btn_gerar.winfo_height() + 2)

    def _da_faixa(self):
        """O nome que a faixa de som leva no arquivo. Vale também para as próximas vezes."""
        nome = " ".join(self.nome_faixa.get().split()) or FAIXA
        self.nome_faixa.set(nome)
        if nome != self._gosto().get("faixa", FAIXA):
            self._gosto(faixa=nome)
        return nome

    def gerar(self, copiando=False, sabe=False):
        """O som final num .mka. copiando: com o português copiado do vídeo, sem reencodar. sabe: já se perguntou dos buracos."""
        if self.gerando:
            self.gerando["parar"] = True
            return
        if not self.m:
            return
        titulo = "Gerar sem reencodar" if copiando else "Gerar o som"
        fora = self.m.faltam()
        if fora:
            return messagebox.showerror(titulo, "Não encontrei " + ", ".join(Path(x).name for x in fora)
                                        + ".\n\nVeja se o disco dele está ligado.", parent=self)
        bs = self.m.buracos()
        if bs and not sabe:
            onde = ", ".join(self.tempo(a, True)[3:] for a, _ in bs[:6]) + ("…" if len(bs) > 6 else "")
            if not messagebox.askyesno(
                    titulo, f"{len(bs)} lugar{'es ainda estão' if len(bs) > 1 else ' ainda está'} sem som: {onde}.\n\n"
                    f"No arquivo, {'eles ficam' if len(bs) > 1 else 'ele fica'} em silêncio. Gerar assim mesmo?",
                    default="no", parent=self):
                return
        o = Path(self.m.original)
        saida = o.with_name(f"{o.stem} ({'áudio sem reencodar' if copiando else 'áudio sincronizado'}).mka")
        tem = [x.name for x in (saida, Path(f"{o.with_suffix('')}{legenda.SAIDA}")) if x.exists() and (x == saida or self.com_legenda.get())]
        if tem and not messagebox.askyesno(
                titulo, (f"“{tem[0]}” já existe. Trocar pelo novo?" if len(tem) == 1 else
                                f"“{tem[0]}” e “{tem[1]}” já existem. Trocar pelos novos?"), default="yes", parent=self):
            return
        self.toc.parar()
        self.salvar()
        self.gerando = g = dict(f=0.0, parar=False)
        este, outro = (self.btn_copiar, self.btn_gerar) if copiando else (self.btn_gerar, self.btn_copiar)
        este.configure(text="Cancelar")
        outro.ligar(False)
        self.dizer("Copiando o som…" if copiando else "Gerando o som…")
        if not self.medindo and self.a_medir - self.sem_jeito:
            self._medir()
        copia, med, nome, com_legenda = self.m.copia(), self.medindo, self._da_faixa(), self.com_legenda.get()
        if med:
            self.dizer("Medindo o som antes de gerar…")

        def trabalho():
            import sem_reencodar
            import tocador
            t = time.monotonic()
            try:
                while med and not med["acabou"].wait(.1):
                    g["f"] = med["f"] * .3
                    if g["parar"]:
                        raise tocador.Parou
                if med and med["deu"]:
                    copia.saber(*med["deu"])
                feito = (sem_reencodar if copiando else tocador).gerar(copia, saida, lambda f: g.update(f=f), lambda: g["parar"], nome)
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
                fim = lambda: self._gerou(saida, feito, abriu, time.monotonic() - t, nome, srts, frase)           # noqa: E731
            except tocador.Parou:
                fim = lambda: self._nao_gerou("Cancelado: nada foi gravado.")                                     # noqa: E731
            except sem_reencodar.NaoDa as e:
                porque = str(e)
                fim = lambda: self._nao_gerou("Este som não dá para copiar.", porque)                             # noqa: E731
            except Exception as e:                       # noqa: BLE001 — o motivo aparece na tela
                msg = f"Não consegui gerar o som: {str(e) or type(e).__name__}"
                fim = lambda: (self._nao_gerou(msg), messagebox.showerror(titulo, msg, parent=self))              # noqa: E731
            self.fila.put(fim)
        threading.Thread(target=trabalho, daemon=True).start()

    def _parou_de_gerar(self):
        self.gerando = None
        self.progresso(0)
        self.btn_gerar.configure(text="Gerar o som (.mka)")
        self.btn_copiar.configure(text="Gerar sem reencodar")
        for w in (self.btn_gerar, self.btn_copiar):
            w.ligar()

    def _nao_gerou(self, msg, porque=None):
        """porque: o motivo de não dar para copiar este som. Aí se oferece o outro jeito."""
        self._parou_de_gerar()
        self.dizer(msg, True)
        if porque and messagebox.askyesno(
                "Gerar sem reencodar", porque + "\n\nGerar do jeito normal, em AAC de 320 kbps?", default="yes", parent=self):
            self.gerar(sabe=True)

    def _gerou(self, saida, feito, abriu, levou, nome, srts=(), frase=""):
        """feito: o sem_reencodar.Feito, ou quantos ms o som ficou fora do lugar. nome: o da faixa. srts, frase: a
        legenda que saiu junto, e o que dizer dela."""
        self._parou_de_gerar()
        copiou = hasattr(feito, "parte")
        fora = feito.fora if copiou else feito
        onde = (f" · {frase}" if frase else "") + (" · já está no MKVToolNix" if abriu else " · clique para ver")
        if copiou:
            diz = f"{int(feito.parte * 100)}% copiado" + onde
            partes = [f"{resumo.segundos(s)} {que}" for nome, que in (
                ("original", "do original"), ("volume", "com o volume mudado"), ("formato", "de vídeos em outro formato"),
                ("corte", "de cortes e fades")) if (s := feito.refeito.get(nome, 0)) >= .5]
            tudo = "   ·   ".join((f"Faixa “{nome}”, em pt-BR", f"{feito.formato}, como no vídeo",
                                   *([f"Refeito: {resumo.em_lista(partes)}"] if partes else []),
                                   f"Nenhum pedaço a mais de {math.ceil(feito.erro * 1000)} ms do lugar", saida.name))
        else:
            diz = f"Pronto em {max(1, levou):.0f} s: {saida.name}" + onde
            tudo = f"Faixa “{nome}”, em pt-BR   ·   {saida.name}"
        self.pronto = saida, diz, tudo
        self.dizer(diz)
        if copiou:
            self.dica(tudo)
        registrar = getattr(self.app, "_record_created_file", None)
        if registrar:
            registrar(saida, "Som sem reencodar, do Editor" if copiou else "Som sincronizado, do Editor")
            for srt in srts:
                registrar(srt, "Legenda em português nos tempos do original")
        if fora is None or abs(fora) >= 5:
            self.dizer(f"{saida.name} está pronto, mas " + ("não consegui conferir se ele ficou no lugar" if fora is None else
                       f"ele ficou {_s(abs(fora) / 1000, 3)} {'atrasado' if fora > 0 else 'adiantado'}") + ". Ouça antes de usar.", True)
