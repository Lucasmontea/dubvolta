"""
montagem — a montagem do Editor: que pedaço de som toca em cada lugar do original.

São as faixas de um editor de vídeo. O original (V1 e A1) está inteiro e não sai do lugar. O português (V2 e A2) são os
pedaços dos vídeos em português, postos onde a comparação achou a mesma cena, e os pedaços do som do original que a pessoa
desceu para a A2, onde faltava português. É a A2 que vira o som final.
Aqui só há contas, em frames do original. Quem toca é o tocador.py, e quem desenha é o editor.py.

  buraco   lugar da A2 sem pedaço nenhum: fica em silêncio até alguém completar
  corte    o frame em que um pedaço da A2 acaba e o seguinte começa. O original também se corta (cortes_a), para tirar dele
           o pedaço que vai descer
  fade     o fade cruzado de um corte. Os dois pedaços tocam juntos enquanto um some e o outro aparece, com o som que
           sobra no arquivo além da ponta de cada um. (Ver curva.)
  medida   o que o encaixe.py descobriu do som de um lugar de um vídeo: quanto ele está atrasado contra a própria imagem.
           Com a sincronia fina ligada (encaixa), cada som anda esse tanto e cai na boca dos atores. A imagem não sai do lugar
  passagem onde o som muda de lugar: num corte, ou no meio de um pedaço. Ela diz onde o corte ficaria melhor (quase sempre no
           silêncio entre duas músicas) e o que calar em volta dele, para um restinho de som não tocar duas vezes. Numa
           montagem nova os cortes vão sozinhos para lá. Naquela em que a pessoa já mexeu, só se ela pedir (ao_silencio)
  nível    o volume dos dois sons ao longo do episódio. Com o volume igual ligado (nivela), o original que desceu para a A2
           toca no volume que o português teria ali. O português nunca muda
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import astuple, dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import NamedTuple

import clipes
import sequencia
import sistema

import numpy as np

from nucleo import fonte_da_copia, nome_da_fonte

ORIGINAL = -1                          # Pedaco.fonte quando o som é o do original
SR = 48000
FAIXA = "Português"                    # o nome da faixa de som gerada, se a pessoa não escolhe outro
FADE = 30                              # frames
EMENDA = 0.005                         # segundos: num corte sem fade os dois sons se cruzam nesse tempo, para não estalar
MINIMO = 2                             # frames: o menor pedaço, e o menor fade
FRESTA = 3                             # frames: um buraco deste tamanho é só arredondamento, e o pedaço ao lado o cobre
DESFAZER = 200                         # quantos passos dá para voltar
NAO_ANDA = 0.001                       # segundos: dois lugares mais perto que isto são o mesmo
MAO = 3.0                              # segundos: o máximo que se adianta ou se atrasa um pedaço à mão
CONTAS = "encaixe-3"                   # as contas do encaixe.py: quando elas mudam, o que se mediu com as velhas é medido de novo
MELHORA, LONGE = 0.04, 0.15            # segundos de som errado a menos para um corte sair do lugar, e mais isto por segundo que ele anda
PROVA = 0.6                            # a parte do som do original num buraco que o português também tem que tocar, para tapar ele
BURACO, A_TOA = -1, -2                 # Passagem.hoje de um buraco, e de um corte em que o som não muda (ele muda em Passagem.corte)
NIVEL, MUDO = 1.6, -990                # segundos de cada nível guardado (em décimos de dB), e o valor de onde não há som
VOLTA, LIMITE = 60.0, 12.0             # segundos em volta que decidem o volume de um lugar; dB: o máximo que ele muda sozinho
CURTO, AO_LADO = 3.0, 3.0              # um pedaço de até tantos segundos toca no volume do que há até tantos segundos dele
GUARDADAS = sistema.MONTAGENS


@dataclass(slots=True)
class Pedaco:
    ini: int                           # frame em que começa
    fim: int                           # frame em que acaba (o primeiro que já não é dele)
    fonte: int                         # ORIGINAL ou a posição do vídeo em Montagem.pts
    entra: float                       # segundos do arquivo no começo do pedaço (já na velocidade do original: Montagem.ritmo)
    ganho: float = 0.0                 # dB
    mao: float = 0.0                   # segundos que o som foi atrasado à mão (menos que zero: adiantado)
    ouvido: bool = False               # a pessoa já ouviu e disse que está bom


class Medida(NamedTuple):
    """Quanto o som de um lugar de um vídeo em português está atrasado contra a própria imagem."""
    fonte: int
    base: float                        # segundo do vídeo menos o do episódio: diz se um pedaço é deste lugar
    a: float                           # de que segundo do episódio
    z: float                           # até qual
    atraso: float                      # segundos
    como: str                          # de onde se tirou: emenda, musica, dentro, video ou nada (veja encaixe.py)

    def mesmo_som(self, m):
        return self.fonte == m.fonte and abs(self.base - m.base) < NAO_ANDA and self.a < m.z and m.a < self.z


class Passagem(NamedTuple):
    """Como o som passa de um lugar para outro, em segundos do episódio (veja encaixe.analisar)."""
    de: tuple                          # (fonte, base) do pedaço de antes
    para: tuple                        # e do de depois (o mesmo, se é no meio dele)
    fim: float                         # onde o de antes acabava quando isto foi medido,
    ini: float                         # e onde o de depois começava (adiante, se havia um buraco)
    cala: float                        # com o corte aí: até onde o de antes toca,
    volta: float                       # e desde onde se ouve o de depois
    corte: float                       # onde o corte fica melhor,
    cala_la: float                     # e as mesmas duas coisas com ele lá
    volta_la: float
    hoje: float                        # segundos de som que incomoda com o corte onde ele estava (ou BURACO, ou A_TOA),
    fica: float                        # e no melhor lugar
    prova: float                       # quanto do que o original toca no buraco o português também tocaria

    @property
    def vale(self):
        """Compensa levar o corte para lá? (Num buraco: o português tapa ele?) Quando os dois lados tocam a mesma coisa, sempre há
        um lugar um pouquinho melhor lá longe, e não é por isso que o corte sai de onde a imagem o pôs."""
        return self.prova >= PROVA if self.hoje < 0 else self.hoje - self.fica >= MELHORA + LONGE * abs(self.corte - self.fim)


@dataclass(slots=True)
class Som:
    """Um pedaço como o tocador o lê: em amostras, já com o que ele toca a mais nos fades."""
    a: int                             # primeira amostra
    z: int                             # primeira que já não é dele
    fonte: int
    entra: int                         # amostra do arquivo que toca em a
    ganho: float                       # multiplicador
    sobe: tuple                        # (começo, fim, é fade): onde ele aparece
    desce: tuple                       # e onde ele some


def curva(x):
    """Quanto se ouve do som que aparece, com x de 0 a 1 dentro do fade; o que some usa curva(1 - x). Cada um está a -9 dB
    no meio, e dois sons iguais somados dão -3 dB, que é o nome do fade."""
    return x ** 1.5


class Montagem:
    def __init__(self, original, pts, rate, dur, pedacos=(), fades=None, tem=None, faixas=None, nome="", veloc=1.0,
                 cortes_a=(), velocs=None, legendas=()):
        self.original, self.pts = str(original), [str(p) for p in pts]
        self.rate, self.dur = Fraction(rate), int(dur)       # frames por segundo e duração do original, em frames
        self.tem = {int(k): float(v) for k, v in (tem or {}).items()}        # segundos que cada fonte tem
        self.faixas = {int(k): int(v) for k, v in (faixas or {}).items()}    # e qual das faixas de som dela toca
        self.nome = nome or Path(self.original).stem
        self.veloc = float(veloc)                            # a do português: 1.0427 = ele toca 4,27% mais rápido
        self.velocs = {int(k): float(v) for k, v in (velocs or {}).items()}  # e a de cada vídeo que veio com outra (trazer)
        self.pedacos = sorted((replace(p) for p in pedacos), key=lambda p: p.ini)
        self.fades = {int(c): (int(a), int(d)) for c, (a, d) in (fades or {}).items()}      # corte: (frames antes, depois)
        self.cortes_a = {int(c) for c in cortes_a}           # onde o original está cortado
        self.legendas = [str(p) for p in legendas]           # os arquivos de legenda que a pessoa escolheu para ela
        self.mexida = False                                  # alguém já mudou alguma coisa nela?
        self.crus = set()                                    # (se mexeram antes da medida) os cortes que ainda vão se acertar: _juntas
        self.encaixa, self.nivela = True, False              # a sincronia fina e o volume igual estão ligados?
        self.medidas = []                                    # [Medida], em ordem
        self.adianta = []                                    # [(segundo, quanto o som do original está adiantado dali em diante)]
        self.niveis = []                                     # [os do original, os do português]
        self.mapa = []                                       # [(fonte, segundo, base)]: onde a comparação viu a imagem (até medir)
        self.passagens, self.contas = [], CONTAS             # [Passagem], e com que contas o som foi medido
        self._voltar, self._refazer, self._tocam = [], [], None
        self._arrumar()

    def copia(self):
        """Outra igual, que não muda quando esta muda."""
        m = Montagem(self.original, self.pts, self.rate, self.dur, self.pedacos, self.fades, self.tem, self.faixas, self.nome,
                     self.veloc, self.cortes_a, self.velocs, self.legendas)
        for x in ("mexida", "crus", "encaixa", "nivela", "medidas", "adianta", "niveis", "mapa", "passagens", "contas"):
            # (as listas se trocam inteiras, nunca por dentro)
            setattr(m, x, getattr(self, x))
        return m

    # ------------------------------------------------------------ perguntas
    def caminho(self, fonte):
        return self.original if fonte == ORIGINAL else self.pts[fonte]

    def nome_do_video(self, fonte):
        """O nome para mostrar, sem a extensão. O de uma cópia com outro fps é o do vídeo de onde ela saiu."""
        return nome_da_fonte(self.caminho(fonte))

    def ritmo(self, fonte):
        return 1.0 if fonte == ORIGINAL else self.velocs.get(fonte, self.veloc)

    def seg(self, frames):
        return float(Fraction(frames) / self.rate)

    def amostra(self, frame):
        return round(Fraction(frame) * SR / self.rate)

    def em(self, frame):
        """A posição, na lista, do pedaço que toca neste frame; None num buraco."""
        return next((i for i, p in enumerate(self.pedacos) if p.ini <= frame < p.fim), None)

    def buracos(self):
        """[(começo, fim)] dos lugares sem som."""
        out, t = [], 0
        for p in self.pedacos:
            if p.ini > t:
                out.append((t, p.ini))
            t = p.fim
        return out + ([(t, self.dur)] if t < self.dur else [])

    def buraco_em(self, frame):
        return next(((a, z) for a, z in self.buracos() if a <= frame < z), None)

    def cortes(self):
        """{frame: posição do pedaço que começa nele}, só onde dois pedaços se encostam."""
        return {b.ini: i for i, (a, b) in enumerate(zip(self.pedacos, self.pedacos[1:]), 1) if a.fim == b.ini}

    def do_original(self):
        """[(começo, fim)] dos pedaços do original que estão na faixa dele: o que desceu para a A2 não está mais lá."""
        out, usados = [], [(p.ini, p.fim) for p in self.pedacos if p.fonte == ORIGINAL]
        pontas = sorted({0, self.dur} | {c for c in self.cortes_a if 0 < c < self.dur} | {v for u in usados for v in u})
        for a, z in zip(pontas, pontas[1:]):
            if not any(i <= a and z <= f for i, f in usados):
                out.append((a, z))
        return out

    def original_em(self, frame):
        return next(((a, z) for a, z in self.do_original() if a <= frame < z), None)

    def emendas(self):
        """Os cortes em que o som muda mesmo. (Um corte no meio do mesmo som não se ouve, e não precisa de fade.)"""
        return [c for c, i in self.cortes().items() if not self.segue(i)]

    def sobra(self, i):
        """(frames de som que o arquivo ainda tem antes do pedaço, e depois dele)."""
        p = self.pedacos[i]
        tem = self.tem.get(p.fonte, math.inf)
        depois = (tem - p.entra) * float(self.rate) - (p.fim - p.ini)
        return max(0, math.floor(p.entra * float(self.rate) + 1e-6)), max(0, math.floor(min(depois, 1e9) + 1e-6))

    def segue(self, i):
        """O pedaço i é a continuação exata do anterior? (corte no meio do mesmo som)"""
        a, b = self.pedacos[i - 1], self.pedacos[i]
        return (a.fim == b.ini and a.fonte == b.fonte and a.ganho == b.ganho and a.mao == b.mao
                and abs(a.entra + self.seg(a.fim - a.ini) - b.entra) < 0.0005)

    # ------------------------------------------------------------ o som no lugar e no volume certos
    def atrasos(self, p):
        """[(segundo do episódio, atraso, como se soube)] do som do pedaço p, do começo dele em diante. [] se nunca foi medido."""
        t0, t1 = self.seg(p.ini), self.seg(p.fim)
        base = p.entra - t0
        deste = [m for m in self.medidas if m.fonte == p.fonte and abs(m.base - base) < NAO_ANDA]
        aqui = [m for m in deste if m.a < t1 - NAO_ANDA and m.z > t0 + NAO_ANDA]
        if deste and not aqui:                               # (o pedaço foi levado para além do que se mediu: vale o mais perto)
            aqui = [min(deste, key=lambda m: max(m.a - t1, t0 - m.z))]
        out = []
        for m in aqui:
            if not out or m.atraso != out[-1][1]:
                out.append((max(t0, m.a) if out else t0, m.atraso, m.como))
        return out

    def nivel(self, a, z):
        """Quantos dB o som do original sobe em [a, z) segundos para tocar no volume que o português teria ali. Quem diz é o que
        os dois têm em volta: quanto um é mais alto que o outro, e quanto isso muda das cenas baixas para as altas. Onde o
        português também toca (o original entrou no lugar dele), não é preciso adivinhar: é o volume dele. Um pedaço curto, como o
        fim de uma música que vai sumindo, não é uma cena baixa: é a continuação do que toca ao lado, no mesmo volume."""
        if not self.niveis:
            return 0.0
        og, pt = (np.array(x, float) / 10 for x in self.niveis)
        t, vale = (np.arange(len(og)) + .5) * NIVEL, (og > -50) & (pt > -50)
        dentro = np.clip(np.minimum(z, t + NIVEL / 2) - np.maximum(a, t - NIVEL / 2), 0, None) * (og > -60)
        lado = vale & (np.maximum(a - t, t - z) < AO_LADO)
        if z - a <= CURTO and lado.any():
            e, f = ((10 ** (v[lado] / 10)).sum() for v in (og, pt))
            return round(float(np.clip(10 * math.log10(f / e), -LIMITE, LIMITE)), 1)
        if vale.sum() < 8 or not dentro.any():
            return 0.0
        aqui = 10 * math.log10((dentro * 10 ** (og / 10)).sum() / dentro.sum())
        tres = lambda v: np.convolve(v, np.ones(3), "same")                          # noqa: E731
        x, y = (10 * np.log10((tres(10 ** (v / 10) * vale) / np.maximum(1, tres(vale)))[vale]) for v in (og, pt))
        longe = np.maximum(0, np.maximum(a - t, t - z))[vale]
        peso = np.exp(-.5 * (longe / VOLTA) ** 2) + .03
        mx, my = np.average(x, weights=peso), np.average(y, weights=peso)
        sobe = np.average((x - mx) * (y - my), weights=peso) / max(1e-6, np.average((x - mx) ** 2, weights=peso))
        db = my + min(1.05, max(.4, sobe)) * (aqui - mx) - aqui
        dois = dentro * vale
        if dois.any():
            e, f = ((dois * 10 ** (v / 10)).sum() for v in (og, pt))
            parte = dois.sum() / dentro.sum()
            db = parte * 10 * math.log10(f / e) + (1 - parte) * db
        return round(float(max(-LIMITE, min(LIMITE, db))), 1)

    def toca(self, i):
        """([(segundo do episódio, base)], dB): de onde sai o som do pedaço i, do começo dele e de cada lugar em que isso muda
        em diante, e quanto o volume dele muda sozinho. (A imagem sai sempre de `entra`.)"""
        if self._tocam is None:
            self._tocam = self._encaixar()
        return self._tocam[i]

    def _passagem(self, a, b, t):
        """A Passagem que se mediu do pedaço a para o b (o mesmo, no meio dele) com o corte no segundo t; None se não se mediu."""
        lugares = [(p.fonte, p.entra - self.seg(p.ini)) for p in (a, b)]
        return next((x for x in self.passagens if min(abs(x.fim - t), abs(x.corte - t)) < NAO_ANDA
                     and all(f == g and abs(u - v) < NAO_ANDA for (f, u), (g, v) in zip((x.de, x.para), lugares))), None)

    def _silencio(self, a, b, t):
        """(até onde o pedaço a toca, desde onde se ouve o b) quando o som passa de um para o outro no segundo t. Quase sempre é t e
        t. Entre os dois há um silêncio quando o vídeo repetiria um restinho do som que acabou de tocar."""
        x = self._passagem(a, b, t) if self.encaixa and not (a.mao or b.mao) else None
        if x is None:
            return t, t
        cala, volta = (x.cala, x.volta) if abs(x.fim - t) < NAO_ANDA else (x.cala_la, x.volta_la)
        cabe = self.seg(a.ini) + .02 < cala and volta < self.seg(b.fim) - .02 and volta - cala >= .01
        return (min(t, cala), max(t, volta)) if cabe else (t, t)

    def silencios(self):
        """[(começo, fim)], em segundos, do que se cala onde o som muda de lugar."""
        out = []
        for i, p in enumerate(self.pedacos):
            antes = self.pedacos[i - 1] if i else None
            if antes and antes.fim == p.ini and p.ini not in self.fades:
                out.append(self._silencio(antes, p, self.seg(p.ini)))
            out += [self._silencio(p, p, t) for t, _ in self.toca(i)[0][1:]]
        return [(a, z) for a, z in out if z > a]

    def _encaixar(self):
        out, i = [], 0
        while i < len(self.pedacos):
            p = self.pedacos[i]
            t0, base, juntos = self.seg(p.ini), p.entra - self.seg(p.ini), [p]
            if p.fonte != ORIGINAL:
                partes = [(t, base + d - p.mao) for t, d, _ in (self.atrasos(p) if self.encaixa else [])] or [(t0, base - p.mao)]
                # uma mudança no meio de um fade passa para a ponta do pedaço
                a = self.seg(p.ini + self.fades.get(p.ini, (0, 0))[1]) + .01
                z = self.seg(p.fim - self.fades.get(p.fim, (0, 0))[0]) - .01
                while len(partes) > 1 and partes[1][0] <= a:
                    partes[:2] = [(t0, partes[1][1])]
                while len(partes) > 1 and partes[-1][0] >= z:
                    partes.pop()
                out.append((partes, 0.0))
            else:                                            # os encostados são um som só: o mesmo lugar e o mesmo volume
                for q in self.pedacos[i + 1:]:
                    if q.fonte != ORIGINAL or q.ini != juntos[-1].fim:
                        break
                    juntos.append(q)
                fim = self.seg(juntos[-1].fim)
                d = next((d for t, d in reversed(self.adianta) if t <= (t0 + fim) / 2), 0.0) if self.encaixa else 0.0
                db = self.nivel(t0, fim) if self.nivela else 0.0
                out += [([(self.seg(q.ini), q.entra - self.seg(q.ini) - d)], db) for q in juntos]
            i += len(juntos)
        return out

    def ligar(self, encaixa=None, nivela=None):
        """Liga ou desliga a sincronia fina e o volume igual."""
        self.encaixa = self.encaixa if encaixa is None else encaixa
        self.nivela = self.nivela if nivela is None else nivela
        self._tocam = None

    def falta_medir(self):
        """Os lugares (vídeo, base) cujo som ainda não foi medido, ou foi com contas que já mudaram."""
        return {(p.fonte, round(p.entra - self.seg(p.ini), 2)) for p in self.pedacos
                if p.fonte != ORIGINAL and (self.contas != CONTAS or not self.atrasos(p))}

    def duvidas(self):
        """[(começo, fim)] dos pedaços que o som não ajudou a pôr no lugar, e que ninguém ouviu nem acertou à mão: convém ouvir."""
        return [(p.ini, p.fim) for p in self.pedacos if p.fonte != ORIGINAL and not (p.mao or p.ouvido) and self.seg(p.fim - p.ini) >= 1
                and any(como in ("nada", "video") for _, _, como in self.atrasos(p))] if self.encaixa else []

    def medir(self, progresso=lambda f: None, parar=lambda: False, calma=True):
        """Mede o som dos pedaços. Lê os vídeos: é para rodar fora da janela, numa copia(). O que devolve é para o saber()."""
        import encaixe
        quais, pecas = [], []
        for p in self.pedacos:
            if p.fonte != ORIGINAL and Path(self.caminho(p.fonte)).is_file():
                t0, t1 = self.seg(p.ini), self.seg(p.fim)
                quais.append((p.fonte, p.entra - t0))
                imagem = [(t, b - quais[-1][1]) for f, t, b in self.mapa if f == p.fonte and t0 <= t < t1]
                pecas.append(encaixe.Peca(t0, t1, self.caminho(p.fonte), self.faixas.get(p.fonte, 0), p.entra, self.ritmo(p.fonte),
                                          [x for x in imagem if abs(x[1]) < .2]))
        r = encaixe.analisar(self.original, self.faixas.get(ORIGINAL, 0), self.seg(self.dur), pecas, progresso, parar, calma, self.seg(1))
        quais = [(fonte, round(base, 6)) for fonte, base in quais]
        return ([Medida(*q, *x) for q, xs in zip(quais, r["pecas"]) for x in xs], r["original"], r["niveis"],
                [Passagem(quais[k], quais[j], *x) for k, j, *x in r["passagens"]])

    def saber(self, medidas, adianta, niveis, passagens=()):
        """Guarda o que o medir() descobriu. Do mesmo som, vale a medida nova. Os cortes de uma montagem nova já vão para onde
        o som passa melhor, menos os que a pessoa mudou enquanto ele era medido.
        Devolve (quantos cortes andaram, quantos buracos o português tapou)."""
        velhas = [m for m in self.medidas if not any(m.mesmo_som(n) for n in medidas)]
        self.medidas = sorted([*velhas, *medidas], key=lambda m: m.a)
        self.adianta, self.niveis, self.mapa, self._tocam = [tuple(x) for x in adianta], niveis, [], None
        self.passagens, self.contas = list(passagens), CONTAS
        livres, self.crus = self.crus if self.mexida else self._juntas(), set()
        return self._acertar_cortes(livres) if self.encaixa and livres else (0, 0)

    def dela(self):
        """A pessoa mexeu nesta montagem. Se o som ainda não foi medido, os cortes ainda não estão no lugar: guarda quais são."""
        if not self.mexida:
            self.mexida, self.crus = True, self._juntas() if self.falta_medir() else set()

    def _juntas(self):
        """Os lugares em que um pedaço dá lugar a outro."""
        return {(a.fonte, a.fim, b.ini, b.fonte) for a, b in zip(self.pedacos, self.pedacos[1:])}

    def _acertar_cortes(self, livres):
        """Leva estes cortes (_juntas) para o melhor lugar, e tapa com o português os buracos em que se provou que o som dele
        continua o mesmo do original. (Não se desfaz: ela nasce assim, e o que dá para desfazer se acerta junto.)"""
        andaram = tapados = 0
        for x in self.passagens:
            i = next((i for i, (a, b) in enumerate(zip(self.pedacos, self.pedacos[1:]), 1)
                      if abs(self.seg(a.fim) - x.fim) + abs(self.seg(b.ini) - x.ini) < NAO_ANDA and x == self._passagem(a, b, x.fim)), None)
            if not x.vale or i is None:
                continue
            a, b = self.pedacos[i - 1:i + 1]
            junta = a.fonte, a.fim, b.ini, b.fonte
            if junta in livres and not (a.mao or b.mao) and self._levar_em_todos(junta, x):
                andaram, tapados = andaram + (x.hoje != BURACO), tapados + (x.hoje == BURACO)
                self._andou(x)
        self._arrumar()
        return andaram, tapados

    def _levar_em_todos(self, junta, x):
        """Leva o corte para o lugar da Passagem x, com o fade dele, aqui e em cada passo que ainda dá para desfazer ou refazer."""
        novo, agora, deu = round(x.corte * self.rate), self._estado(), False
        for passos in (self._voltar, self._refazer, [agora]):
            for k, passo in enumerate(passos):
                self.pedacos, self.fades, self.cortes_a = passo
                i = next((i for i, (a, b) in enumerate(zip(self.pedacos, self.pedacos[1:]), 1)
                          if (a.fonte, a.fim, b.ini, b.fonte) == junta and not (a.mao or b.mao) and self._passagem(a, b, x.fim) == x), None)
                deu = i is not None and self._levar(i, novo)
                if deu:
                    if junta[1] in self.fades:
                        self.fades[novo] = self.fades.pop(junta[1])
                    self._arrumar()
                    passos[k] = self._estado()
        self.pedacos, self.fades, self.cortes_a = agora if not deu else passos[0]
        self._tocam = None
        return deu

    def _andou(self, x):
        """Põe as medidas de acordo com o corte da Passagem x já no lugar novo."""
        todas = list(self.medidas)
        de = [m for m in todas if (m.fonte, m.base) == x.de and m.a < x.fim - NAO_ANDA]
        para = [m for m in todas if (m.fonte, m.base) == x.para and m.z > x.ini + NAO_ANDA]
        muda = [(de, -1, "z"), (para, 0, "a")]
        if x.hoje == A_TOA:                              # o que há entre os dois lugares agora é do outro pedaço, que diz o mesmo dali
            muda.insert(0, (de, -1, "a") if x.corte < x.fim else (para, 0, "z"))
        for lista, k, ponta in muda:
            if lista:
                m = lista.pop(k)
                todas[todas.index(m)] = m._replace(**{ponta: x.corte})
        self.medidas = todas

    def _levar(self, i, frame):
        """O som passa do pedaço i - 1 para o i neste frame. Se havia um buraco entre os dois, ele acaba. False se não cabe."""
        a, b = self.pedacos[i - 1], self.pedacos[i]
        if (not a.ini + MINIMO <= frame <= b.fim - MINIMO or frame - a.fim > self.sobra(i - 1)[1] or b.ini - frame > self.sobra(i)[0]
                or a.fim == b.ini == frame):
            return False
        b.entra += self.seg(frame - b.ini)
        a.fim = b.ini = frame
        return True

    def melhores(self):
        """{corte: para onde ele iria} dos cortes que ficam melhores noutro lugar. Não conta o que a pessoa já moveu, nem aquele em
        que ela pôs um fade."""
        out = {}
        for c, i in self.cortes().items() if self.encaixa else ():
            a, b, t = self.pedacos[i - 1], self.pedacos[i], self.seg(c)
            x = self._passagem(a, b, t) if not (a.mao or b.mao or c in self.fades) else None
            if x and abs(x.fim - t) < NAO_ANDA and x.hoje >= 0 and x.vale:
                menor, maior = self.limites(i, 0)
                if menor <= (novo := round(x.corte * self.rate)) <= maior and novo != c:
                    out[c] = novo
        return out

    def ao_silencio(self, corte):
        """Leva este corte para lá. Devolve onde ele ficou, ou None se ele não tem para onde ir."""
        novo = self.melhores().get(corte)
        return novo if novo is not None and self._mudar(lambda: self._levar(self.cortes()[corte], novo)) else None

    # ------------------------------------------------------------ mudanças (cada uma dá para desfazer)
    def _estado(self):
        return [replace(p) for p in self.pedacos], dict(self.fades), set(self.cortes_a)

    def _mudar(self, fazer):
        """Faz a mudança. False, sem nada a desfazer, se ela não mudou nada."""
        antes, crus = self._estado(), self._juntas() if not self.mexida and self.falta_medir() else self.crus
        fazer()
        self._arrumar()
        if self._estado() == antes:
            return False
        self._voltar = (self._voltar + [antes])[-DESFAZER:]
        self._refazer, self.mexida, self.crus = [], True, crus
        return True

    def desfazer(self):
        return self._trocar(self._voltar, self._refazer)

    def refazer(self):
        return self._trocar(self._refazer, self._voltar)

    def _trocar(self, de, para):
        if not de:
            return False
        para.append(self._estado())
        self.pedacos, self.fades, self.cortes_a = de.pop()
        self._tocam = None
        return True

    def _arrumar(self):
        """Põe tudo em ordem depois de uma mudança, e acerta os fades: eles não passam do pedaço nem do som que há."""
        self.pedacos = sorted((p for p in self.pedacos if p.fim > p.ini), key=lambda p: p.ini)
        cortes, ficam = self.cortes(), {}
        for c in sorted(self.fades):
            if c not in cortes:
                continue
            i = cortes[c]
            a, b = self.pedacos[i - 1], self.pedacos[i]
            ocupado = ficam.get(a.ini, (0, 0))[1]            # (o fade do outro lado do pedaço de antes)
            antes = min(self.fades[c][0], a.fim - a.ini - ocupado, self.sobra(i)[0])
            depois = min(self.fades[c][1], b.fim - b.ini, self.sobra(i - 1)[1])
            if antes + depois >= MINIMO:
                ficam[c] = (max(0, antes), max(0, depois))
        self.fades, self._tocam = ficam, None

    def _tapar_frestas(self):
        """Cobre os buracos de até 3 frames com o pedaço ao lado, se ele tem som sobrando. (Ao nascer; não se desfaz.)"""
        for a, z in self.buracos():
            if z - a > FRESTA:
                continue
            i = next((k for k, p in enumerate(self.pedacos) if p.fim == a), None)
            j = next((k for k, p in enumerate(self.pedacos) if p.ini == z), None)
            if i is not None and self.sobra(i)[1] >= z - a:
                self.pedacos[i].fim = z
            elif j is not None and self.sobra(j)[0] >= z - a:
                p = self.pedacos[j]
                p.ini, p.entra = a, p.entra - self.seg(z - a)
        self._tocam = None
        return self

    def _abrir(self, a, z):
        """Tira o que houver em [a, z)."""
        out = []
        for p in self.pedacos:
            if p.fim <= a or p.ini >= z:
                out.append(p)
                continue
            if p.ini < a:
                out.append(replace(p, fim=a))
            if p.fim > z:
                out.append(replace(p, ini=z, entra=p.entra + self.seg(z - p.ini)))
        self.pedacos = out

    def completar(self, a, z):
        """O som do original em [a, z), no lugar do que houver ali."""
        a, z = max(0, a), min(self.dur, z)

        def fazer():
            self._abrir(a, z)
            self.pedacos.append(Pedaco(a, z, ORIGINAL, self.seg(a)))
        return z > a and self._mudar(fazer)

    def completar_tudo(self):
        """O som do original em todos os buracos. Quantos eram."""
        bs = self.buracos()
        self._mudar(lambda: self.pedacos.extend(Pedaco(a, z, ORIGINAL, self.seg(a)) for a, z in bs))
        return len(bs)

    def cortar(self, frame, a2=True, original=True):
        """Corta o que passa por este frame, em uma das faixas ou nas duas. False se não havia o que cortar."""
        i, o = self.em(frame) if a2 else None, self.original_em(frame) if original else None
        if i is not None and not self.pedacos[i].ini + MINIMO <= frame <= self.pedacos[i].fim - MINIMO:
            i = None

        def fazer():
            if o and o[0] < frame:
                self.cortes_a.add(frame)
            if i is not None:
                p = self.pedacos[i]
                self.pedacos.insert(i + 1, replace(p, ini=frame, entra=p.entra + self.seg(frame - p.ini)))
                p.fim = frame
        return self._mudar(fazer)

    def juntar(self, frame):
        """Desfaz um corte no meio do mesmo som: os dois pedaços voltam a ser um. False se o som muda ali."""
        return self._mudar(lambda: self._juntar(frame))

    def _juntar(self, frame):
        i = self.cortes().get(frame)
        if i is not None and self.segue(i):
            self.pedacos[i - 1].fim = self.pedacos[i].fim
            del self.pedacos[i]

    def juntar_original(self, a, z):
        """Tira os cortes das pontas deste pedaço do original."""
        return self._mudar(lambda: self.cortes_a.difference_update((a, z)))

    def apagar(self, i):
        return self._mudar(lambda: self.pedacos.pop(i))

    def limpar(self, a, z):
        """Tira todo o som de [a, z)."""
        return self._mudar(lambda: self._abrir(a, z))

    # ------------------------------------------------------------ de uma montagem para outra
    def trazer(self, de, a, z):
        """O som que a montagem `de`, do mesmo original, tem em [a, z) entra no mesmo lugar desta, por cima do que houver:
        os pedaços, os cortes e os fades. Onde ela não tem som, nada muda aqui. False se já estava igual; None se ela não tem
        som nenhum ali."""
        z, vem = min(z, self.dur), []
        for p in de.pedacos:
            i, f = max(p.ini, a), min(p.fim, z)
            if i < f:
                vem.append(replace(p, ini=i, fim=f, fonte=self._fonte(de, p.fonte), entra=p.entra + self.seg(i - p.ini)))
        juntos = {p.ini for p in vem} & {p.fim for p in vem}         # (entre dois pedaços que vieram, vale o fade de lá, ou nenhum)
        tinha = {*self.cortes(), *de.cortes()}

        def fazer():
            for p in vem:
                self._abrir(p.ini, p.fim)
                self.pedacos.append(p)
            self.pedacos.sort(key=lambda p: p.ini)
            for c in {a, z} - tinha:                         # (nas pontas em que as duas já eram iguais não fica corte)
                self._juntar(c)
            self.fades = {c: v for c, v in self.fades.items() if c not in juntos}
            self.fades.update({c: v for c, v in de.fades.items() if a <= c <= z})
        if not vem or not self._mudar(fazer):
            return False if vem else None
        # e o que já se mediu do som deles, se foi com as contas de hoje
        daqui = {p.fonte: self._fonte(de, p.fonte) for p in de.pedacos if p.ini < z and p.fim > a and de.contas == CONTAS}
        novas = [m._replace(fonte=daqui[m.fonte]) for m in de.medidas if m.fonte in daqui]
        self.medidas = sorted([*self.medidas, *(n for n in novas if not any(m.mesmo_som(n) for m in self.medidas))], key=lambda m: m.a)
        self.passagens = self.passagens + [x._replace(de=(daqui[x.de[0]], x.de[1]), para=(daqui[x.para[0]], x.para[1]))
                                           for x in de.passagens if x.de[0] in daqui and x.para[0] in daqui]
        self._tocam = None
        return True

    def _fonte(self, de, k):
        """A posição do vídeo k de outra montagem nesta. Ele entra na lista, se não estava."""
        if k == ORIGINAL:
            return k
        path, faixa, veloc = igual = de.pts[k], de.faixas.get(k, 0), de.ritmo(k)
        j = next((j for j, p in enumerate(self.pts) if j in self.tem and (p, self.faixas.get(j, 0), self.ritmo(j)) == igual), None)
        if j is not None:
            return j
        j = next((j for j, p in enumerate(self.pts) if p == path and j not in self.tem), len(self.pts))
        self.pts[j:j + 1] = [path]
        self.faixas[j] = faixa
        if k in de.tem:
            self.tem[j] = de.tem[k]
        if veloc != self.veloc:
            self.velocs[j] = veloc
        return j

    def limites(self, i, lado):
        """Até onde a ponta do pedaço i pode ir: (menor frame, maior frame). lado: 0 = começo, 1 = fim. Se há outro pedaço
        encostado, o corte anda entre os dois; se há um buraco, a ponta entra nele."""
        p = self.pedacos[i]
        j = i - 1 if lado == 0 else i + 1
        viz = self.pedacos[j] if 0 <= j < len(self.pedacos) else None
        antes, depois = self.sobra(i)
        if lado == 0:
            menor, maior = p.ini - antes, p.fim - MINIMO
            if viz and viz.fim == p.ini:
                menor, maior = max(menor, viz.ini + MINIMO), min(maior, viz.fim + self.sobra(j)[1])
            else:
                menor = max(menor, viz.fim if viz else 0)
        else:
            menor, maior = p.ini + MINIMO, p.fim + depois
            if viz and viz.ini == p.fim:
                menor, maior = max(menor, viz.ini - self.sobra(j)[0]), min(maior, viz.fim - MINIMO)
            else:
                maior = min(maior, viz.ini if viz else self.dur)
        return min(menor, p.ini if lado == 0 else p.fim), max(maior, p.ini if lado == 0 else p.fim)

    def aparar(self, i, lado, frame):
        """Leva o começo (lado 0) ou o fim (lado 1) do pedaço i para este frame. O som de nenhum dos dois sai do lugar."""
        menor, maior = self.limites(i, lado)
        frame = min(maior, max(menor, frame))
        p = self.pedacos[i]
        velho = p.ini if lado == 0 else p.fim
        j = i - 1 if lado == 0 else i + 1
        viz = self.pedacos[j] if 0 <= j < len(self.pedacos) else None

        def fazer():
            if lado == 0:
                p.ini, p.entra = frame, p.entra + self.seg(frame - velho)
                if viz and viz.fim == velho:
                    viz.fim = frame
            else:
                p.fim = frame
                if viz and viz.ini == velho:
                    viz.ini, viz.entra = frame, viz.entra + self.seg(frame - velho)
            if velho in self.fades and frame != velho:       # o fade anda junto com o corte
                self.fades[frame] = self.fades.pop(velho)
        return self._mudar(fazer)

    def deslizar(self, i, segundos):
        """Toca o som do pedaço i mais tarde (segundos > 0) ou mais cedo, sem mexer nos cortes nem na imagem. O original não
        desliza."""
        p = self.pedacos[i]
        if p.fonte == ORIGINAL:
            return False

        def fazer():
            p.mao = round(max(-MAO, min(MAO, p.mao + segundos)), 5)
        return self._mudar(fazer)

    def volume(self, i, db):
        def fazer():
            self.pedacos[i].ganho = round(max(-40.0, min(20.0, db)), 1)
        return self._mudar(fazer)

    def ouvi(self, i):
        """A pessoa ouviu este pedaço, e ele está bom."""
        def fazer():
            self.pedacos[i].ouvido = True
        return self._mudar(fazer)

    # ------------------------------------------------------------ fades
    def planejar(self, dur, cortes=None):
        """({corte: (antes, depois)} dos fades que cabem, quantos cortes não têm som sobrando). cortes: só nestes; None = em
        todos em que o som muda. Um pedaço com fade novo nas duas pontas dá metade do espaço livre para cada um."""
        todos = self.cortes()
        querem = set(self.emendas() if cortes is None else cortes)
        novos = {c: i for c, i in todos.items() if c not in self.fades and c in querem}
        livre, quantos = [], []
        for p in self.pedacos:
            livre.append(p.fim - p.ini - self.fades.get(p.ini, (0, 0))[1] - self.fades.get(p.fim, (0, 0))[0])
            quantos.append((p.ini in novos) + (p.fim in novos))
        out, sem = {}, 0
        for c, i in novos.items():
            ea, eb = livre[i - 1] // quantos[i - 1], livre[i] // quantos[i]
            dir_, esq = self.sobra(i - 1)[1], self.sobra(i)[0]
            meio = max(0, min(dur // 2, ea, eb, dir_, esq))
            antes, depois = meio, meio
            if 2 * meio < min(dur, 6):                       # um dos dois não tem som sobrando: o fade fica de um lado só
                d, a = min(dur, dir_, eb), min(dur, esq, ea)
                if d > 2 * meio and d >= a:
                    antes, depois = 0, d
                elif a > 2 * meio:
                    antes, depois = a, 0
            if antes + depois >= MINIMO:
                out[c] = (antes, depois)
            else:
                sem += 1
        return out, sem

    def por_fades(self, dur=FADE, cortes=None):
        """(quantos fades entraram, quantos cortes ficaram sem)."""
        novos, sem = self.planejar(dur, cortes)
        self._mudar(lambda: self.fades.update(novos))
        return len(novos), sem

    def tirar_fades(self, cortes=None):
        """Quantos saíram."""
        fora = [c for c in self.fades if cortes is None or c in cortes]
        self._mudar(lambda: [self.fades.pop(c) for c in fora])
        return len(fora)

    # ------------------------------------------------------------ para tocar
    def sons(self):
        """[Som] em ordem. Pedaços que são a continuação um do outro viram um só: um corte sem fade no meio do mesmo som não
        se ouve. Onde o som muda de lugar no meio de um pedaço, são dois."""
        meia, out, antes = round(EMENDA * SR / 2), [], None
        for i, p in enumerate(self.pedacos):
            partes, db = self.toca(i)
            db += p.ganho
            for k, (t, base) in enumerate(partes):
                c0 = round(t * SR) if k else self.amostra(p.ini)
                c1 = round(partes[k + 1][0] * SR) if k + 1 < len(partes) else self.amostra(p.fim)
                ant, dep = self.fades.get(p.ini, (0, 0)) if not k else (0, 0)
                if (antes and not ant + dep and antes[:3] == (c0, p.fonte, db) and abs(antes[3] - base) < .0005):
                    out[-1].z, out[-1].desce = c1 + meia, (c1 - meia, c1 + meia, False)
                else:
                    volta = c0
                    if antes and antes[0] == c0 and not ant + dep:     # (o som muda aqui, e pode haver um silêncio em volta)
                        cala, volta = (c0 + round((x - t) * SR) for x in self._silencio(p if k else self.pedacos[i - 1], p, t))
                        if volta > cala:
                            out[-1].z, out[-1].desce = cala + meia, (cala - meia, cala + meia, False)
                    sobe = ((self.amostra(p.ini - ant), self.amostra(p.ini + dep), True) if ant + dep
                            else (volta - meia, volta + meia, False))
                    out.append(Som(sobe[0], c1 + meia, p.fonte, round((t + base) * SR) - (c0 - sobe[0]), 10 ** (db / 20), sobe,
                                   (c1 - meia, c1 + meia, False)))
                antes = c1, p.fonte, db, base
            if p.fim in self.fades:
                ant, dep = self.fades[p.fim]
                out[-1].desce = (self.amostra(p.fim - ant), self.amostra(p.fim + dep), True)
                out[-1].z = out[-1].desce[1]
        return out

    # ------------------------------------------------------------ guardar
    def guardar(self, arquivo=None):
        f = Path(arquivo or lugar(self.original))
        f.parent.mkdir(parents=True, exist_ok=True)
        d = dict(versao=1, nome=self.nome, mexida=self.mexida, original=self.original, pts=self.pts, rate=str(self.rate), dur=self.dur,
                 tem=self.tem, faixas=self.faixas, veloc=self.veloc, pedacos=[astuple(p) for p in self.pedacos],
                 fades=[[c, a, z] for c, (a, z) in sorted(self.fades.items())], cortes_a=sorted(self.cortes_a), velocs=self.velocs,
                 encaixa=self.encaixa, nivela=self.nivela, medidas=self.medidas, adianta=self.adianta, niveis=self.niveis, mapa=self.mapa,
                 passagens=self.passagens, contas=self.contas, crus=sorted(self.crus), legendas=self.legendas)
        tmp = f.with_suffix(f".{os.getpid()}.part")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        sistema.trocar(tmp, f)
        return f

    @classmethod
    def ler(cls, arquivo):
        d = json.loads(Path(arquivo).read_text(encoding="utf-8"))
        if d.get("versao") != 1:
            raise ValueError("Esta montagem foi salva por outra versão do programa.")
        # (uma cópia com outro fps que foi apagada: o vídeo de onde ela saiu tem o mesmo som, nos mesmos lugares)
        pts = [x if Path(x).is_file() else fonte_da_copia(x) for x in map(sistema.achar, d["pts"])]
        m = cls(sistema.achar(d["original"]), pts, d["rate"], d["dur"], [Pedaco(*p) for p in d["pedacos"]],
                {c: (a, z) for c, a, z in d["fades"]}, d["tem"], d["faixas"], d["nome"], d["veloc"],
                d["cortes_a"], d.get("velocs"), map(sistema.achar, d.get("legendas", ())))
        m.mexida, m.crus = d["mexida"], {tuple(x) for x in d.get("crus", ())}
        m.encaixa, m.nivela = d.get("encaixa", True), d.get("nivela", False)      # (as de antes de 30/12/2026 não têm nada disto)
        m.medidas = [Medida(*x) for x in d.get("medidas", ())]
        m.adianta, m.mapa = ([tuple(x) for x in d.get(k, ())] for k in ("adianta", "mapa"))
        m.niveis, m.contas = d.get("niveis", []), d.get("contas", "")
        m.passagens = [Passagem(tuple(de), tuple(para), *x) for de, para, *x in d.get("passagens", ())]
        return m

    def faltam(self):
        """Os vídeos usados que não estão mais no lugar."""
        usados = {self.original} | {self.caminho(p.fonte) for p in self.pedacos}
        return sorted(x for x in usados if not Path(x).is_file())


def mesmo_original(a, b):
    """As duas (Montagem ou Guardada) são do mesmo vídeo original? Ele pode ter mudado de pasta."""
    return (Path(a.original).name.lower() == Path(b.original).name.lower() and abs(a.dur - b.dur) <= FRESTA
            and abs(float(a.rate / b.rate) - 1) < 1e-4)


# ------------------------------------------------------------ as guardadas: uma por arquivo
@dataclass(slots=True)
class Guardada:
    quando: float                      # a hora em que foi mexida
    nome: str
    arq: Path
    original: str
    pts: list
    rate: Fraction
    dur: int
    vazios: int                        # lugares sem som
    mexida: bool                       # se não, ela é só o que saiu de uma comparação


_lidas = {}                            # {arquivo: (hora dele, Guardada)}: a lista é pedida a toda hora, e quase nada muda


def _ficha(arq):
    """O que a lista mostra desta montagem; None se o arquivo não serve."""
    try:
        hora = arq.stat().st_mtime
        if _lidas.get(arq, (None,))[0] != hora:
            d, t, vazios = json.loads(arq.read_text(encoding="utf-8")), 0, 0
            for ini, fim, *_ in d["pedacos"]:
                vazios, t = vazios + (ini > t), fim
            _lidas[arq] = hora, Guardada(hora, d["nome"], arq, d["original"], d["pts"], Fraction(d["rate"]), d["dur"],
                                         vazios + (t < d["dur"]), d["mexida"])
        return _lidas[arq][1]
    except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError):
        return None


def guardadas():
    """[Guardada], da mais nova para a mais velha."""
    return sorted(filter(None, map(_ficha, GUARDADAS.glob("*.json"))), key=lambda g: -g.quando)


def lugar(original):
    """Onde fica a primeira montagem deste original."""
    return GUARDADAS / (hashlib.sha1(sistema.identidade(original).encode()).hexdigest()[:16] + ".json")


def _sem_numero(nome):
    return re.sub(r" \(\d+\)$", "", nome)


def nome_livre(nome, fora=None):
    """Este nome, ou ele com um número, se outra timeline já o usa. fora: o arquivo que não conta."""
    usados, base, n = {g.nome for g in guardadas() if g.arq != fora}, _sem_numero(nome), 2
    while nome in usados:
        nome, n = f"{base} ({n})", n + 1
    return nome


def _arquivo_novo(original):
    f = lugar(original)
    return f if not f.exists() else f.with_name(f"{f.stem}-{time.time_ns() // 1_000_000}.json")


def vaga(m, nome=None):
    """(arquivo, nome) para uma montagem que acabou de nascer: os da que saiu dos mesmos vídeos, se ninguém mexeu nela, ou
    outros. Nada do que a pessoa editou, nem do que veio de outros vídeos, sai da lista. nome: como ela vai se chamar; sem ele,
    o que ela já tem, que é o do arquivo."""
    nome = nome or m.nome
    quais = lambda x: list(map(sistema.identidade, x.pts))   # noqa: E731
    for g in guardadas():
        if not g.mexida and quais(g) == quais(m) and lugar(g.original) == lugar(m.original):
            if _sem_numero(g.nome) == _sem_numero(nome):
                return g.arq, g.nome
            if _sem_numero(g.nome) == _sem_numero(m.nome):             # (a que ainda tinha o nome do arquivo ganha o novo)
                return g.arq, nome_livre(nome, g.arq)
    return _arquivo_novo(m.original), nome_livre(nome)


def duplicar(arq):
    """Mais uma igual a esta, com outro nome. Devolve o arquivo dela."""
    m = Montagem.ler(arq)
    m.nome = nome_livre(m.nome)
    m.dela()
    return m.guardar(_arquivo_novo(m.original))


def renomear(arq, nome):
    """Troca o nome de uma guardada, sem mudar a hora em que ela foi mexida. Devolve o nome com que ficou."""
    m, hora = Montagem.ler(arq), arq.stat().st_mtime_ns
    m.nome = nome_livre(nome, arq)
    m.dela()
    m.guardar(arq)
    os.utime(arq, ns=(hora, hora))
    _lidas.pop(arq, None)
    return m.nome


def quando(segundos):
    """"hoje às 17:10", "ontem às 9:05" ou "27/12 às 14:30"."""
    t, h = time.localtime(segundos), time.localtime()
    dias = (time.mktime((*h[:3], 12, 0, 0, 0, 0, -1)) - time.mktime((*t[:3], 12, 0, 0, 0, 0, -1))) / 86400
    dia = {0: "hoje", 1: "ontem"}.get(round(dias), time.strftime("%d/%m", t))
    return f"{dia} às {t.tm_hour}:{t.tm_min:02d}"


# ------------------------------------------------------------ de onde ela vem
def _faixas_pt(paths):
    """{posição: qual faixa de som é a do português}, lendo os vídeos ao mesmo tempo."""
    with ThreadPoolExecutor(6) as ex:
        return dict(zip(paths, ex.map(clipes.faixa, paths.values())))


def da_comparacao(report):
    """A montagem de uma comparação: um pedaço por trecho contínuo."""
    parts = report.pt_parts()
    with ThreadPoolExecutor(6) as ex:
        a = ex.submit(clipes.midia, report.a)
        Bs = list(ex.map(lambda p: clipes.midia(p["path"]), parts))
    A = a.result()
    ra, rb = A["rate"], Bs[0]["rate"]
    veloc = clipes.global_speed(report.segments, getattr(report, "speed", 1.0))
    cl = clipes.posicoes(parts, clipes.planejar(report.segments, veloc), Bs, ra, rb)
    usados = {c["k"]: parts[c["k"]]["path"] for c in cl}
    m = Montagem(report.a, [p["path"] for p in parts], ra, round(A["dur"] * ra),
                 [Pedaco(c["o"], c["e"], c["k"], float(c["b0"] / rb) / veloc) for c in cl],
                 tem={ORIGINAL: A["dur"], **{k: Bs[k]["dur"] / veloc for k in usados}}, faixas=_faixas_pt(usados),
                 veloc=veloc, legendas=getattr(report, "legendas", ()))._tapar_frestas()
    if veloc == 1.0:                                         # onde a comparação viu a imagem, segundo a segundo: ajuda a medir o som
        for s in report.segments:
            if s.get("map"):
                k, dentro = sequencia.locate(parts, s["a0"] + s["c"] + .01)
                zero = s["a0"] + s["c"] + .01 - dentro
                m.mapa += [(k, round(t, 2), round(o - zero, 4)) for t, o in s["map"] if s["a0"] - 1 <= t <= s["a1"] + 1]
    return m
