"""
sem_reencodar — o som final da montagem com o português copiado do vídeo como ele está, byte a byte.

O tocador.gerar() mistura tudo e faz um som novo do começo ao fim. Aqui, os pacotes do português vão direto do vídeo para o
arquivo final. Só é refeito o que não existe pronto em lugar nenhum: os fades, os cortes, o som do original que a pessoa pôs
na A2, um pedaço com o volume mudado e o silêncio dos buracos. O arquivo sai no formato do português, seja ele qual for.

  pacote   um pedacinho de som já codificado: 21 ms no AAC a 48 kHz, 32 ms no Dolby Digital
  grade    o arquivo final toca um pacote atrás do outro, sem folga. Um pedaço copiado só cabe num lugar dela, a no máximo
           meio pacote de onde devia estar. O começo da grade é o que deixa os pedaços mais perto do lugar
  bloco    o som de um lugar da grade. Quem toca precisa de dois pacotes para montar cada bloco: o dele e o de antes. Por
           isso um pacote só é copiado quando os dois blocos em que ele entra são de um pedaço só, inteiro
  refeito  um trecho entre dois copiados, misturado já na grade
  emenda   entre um pacote copiado e um refeito. O bloco dela é metade de cada um, e só sai certo se os dois lados usarem a
           mesma janela. Há codificadores de uma e de outra: o que refaz é o que combina com o vídeo (Fonte.combina), e a
           emenda cai no primeiro lugar em que o bloco, medido, sai igual ao do vídeo (_emendar)
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from fractions import Fraction
from functools import cached_property
from itertools import zip_longest
from pathlib import Path
from typing import NamedTuple

import av
import numpy as np

import sistema
import tocador
from montagem import FAIXA, ORIGINAL, SR, curva
from tocador import FOLGA, Fluxo, Parou, SemVideo

NOMES = {"aac": "AAC", "ac3": "Dolby Digital", "eac3": "Dolby Digital Plus"}
OUTROS = {"mp3float": "MP3", "mp2float": "MP2", "dca": "DTS", "vorbis": "Vorbis", "opus": "Opus", "truehd": "Dolby TrueHD"}
AMOSTRAS = {"aac": 1024, "ac3": 1536, "eac3": 1536}      # em cada pacote
QUEM_FAZ = {"aac": ("aac_at", "aac"), "ac3": ("ac3",), "eac3": ("eac3",)}        # (o primeiro é o da Apple)
ATRASO = {"aac_at": 2112, "aac": 1024, "ac3": 256, "eac3": 256}      # amostras: quanto antes do som começa o 1º pacote de cada um
AQUECE = 4                             # pacotes: o codificador começa um pouco antes do que vale
CURTO = 12                             # pacotes: copiar menos que isto entre dois trechos refeitos não paga a emenda
PROCURA = 24                           # pacotes: até onde uma emenda pode se afastar do trecho refeito
BOA, SURDO = 10 ** -2.8, 1e-8          # uma emenda serve se o erro dela está 28 dB abaixo do som, ou abaixo de -80 dB
PERTO = 0.12                           # de pacote: no meio de um pedaço, o relógio do vídeo pode passar isto de meio pacote
RAMPA = 0.005                          # segundos: onde o vídeo perdeu ou repetiu um pacote, o som some e volta sem estalar
PULO = 20.0                            # segundos sem uso no meio de um vídeo que já vale a pena pular
LOTE = 96                              # pacotes refeitos por vez


class NaoDa(Exception):
    """O som desta montagem não tem como ser copiado; a mensagem diz por quê."""


HZ = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350)      # na ordem do AAC


def _do_asc(extra):
    """(tipo de AAC, posição em HZ, canais) do cabeçalho que o MP4 e o MKV guardam."""
    v = int.from_bytes(extra[:2].ljust(2, b"\0"), "big")
    return v >> 11, v >> 7 & 15, v >> 3 & 15


def _do_adts(dados):
    """O mesmo cabeçalho, tirado de um pacote que traz o dele."""
    v = int.from_bytes(dados[:4].ljust(4, b"\0"), "big")
    return ((v >> 14 & 3) + 1 << 11 | (v >> 10 & 15) << 7 | (v >> 6 & 7) << 3).to_bytes(2, "big") if v >> 20 == 0xFFF else b""


def _com_adts(dados, asc):
    tipo, hz, canais = asc
    return (0xFFF1 << 40 | tipo - 1 << 38 | hz << 34 | canais << 30 | len(dados) + 7 << 13 | 0x7FF << 2).to_bytes(7, "big") + dados


class Formato(NamedTuple):
    codec: str
    hz: int
    layout: str

    @property
    def n(self):
        return AMOSTRAS[self.codec]

    @property
    def canais(self):
        return len(av.AudioLayout(self.layout).channels)

    def __str__(self):
        quantos = {"stereo": "estéreo", "mono": "mono"}.get(self.layout, self.layout.split("(")[0])
        return f"{NOMES[self.codec]} {quantos} de {f'{self.hz / 1000:g}'.replace('.', ',')} kHz"


class Fonte:
    """Os pacotes de som de um vídeo, como estão nele: em que segundo cada um toca e os bytes dele."""

    def __init__(self, path, faixa):
        self.path, self.faixa, self.t, self.dados, self.formato, self.taxa = str(path), faixa, [], [], None, 0
        with av.open(self.path) as arq:
            if faixa >= len(arq.streams.audio):
                self.nao = "não tem som"
                return
            som = arq.streams.audio[faixa]
            cc = som.codec_context
            self.codec, self.extra, self.adts = cc.name, bytes(cc.extradata or b""), False
            self.nao = "" if self.codec in AMOSTRAS else f"está em {OUTROS.get(self.codec, self.codec.split('_')[0].upper())}"
            if self.nao:
                return
            self.formato = Formato(self.codec, cc.sample_rate, cc.layout.name)
            for k, p in enumerate(arq.demux(som)):
                if not p.size:
                    break
                dados = bytes(p)
                if self.codec == "aac" and not self.extra:       # num .ts, é cada pacote que diz como ele é
                    self.extra, self.adts = _do_adts(dados), True
                q = self._abrir().decode(av.Packet(self._limpo(dados)))
                if q or k > 3:                                   # (o que o arquivo diz nem sempre é o que sai)
                    self.nao = self._defeito(q[0] if q else None)
                    break

    def _defeito(self, q):
        """O que impede de copiar pacotes deste som ("" = nada)."""
        if self.codec == "aac":
            tipo, _, canais = _do_asc(self.extra)
            if tipo in (5, 29) or q and q.samples > AMOSTRAS["aac"]:
                return "está em HE-AAC"
            if tipo != 2 or not canais:
                return "está num tipo raro de AAC"
        if not q or q.samples != self.formato.n or q.sample_rate != self.formato.hz:
            return f"está num tipo raro de {NOMES[self.codec]}"
        return ""

    def _limpo(self, dados):
        return dados[7 if dados[1] & 1 else 9:] if self.adts else dados

    def _abrir(self):
        d = av.CodecContext.create(self.codec, "r")
        if self.extra:
            d.extradata = self.extra
        return d

    def ler(self, trechos, parar=lambda: False):
        """Lê os pacotes destes trechos do vídeo: [(segundo, segundo)]."""
        juntos = []
        for a, z in sorted(trechos):
            a, z = max(0.0, a - .5), z + .5
            if juntos and a <= juntos[-1][1] + PULO:
                juntos[-1][1] = max(juntos[-1][1], z)
            else:
                juntos.append([a, z])
        with av.open(self.path) as arq:
            som, zero = arq.streams.audio[self.faixa], (arq.start_time or 0) / av.time_base
            for a, z in juntos:
                if a > 0:
                    arq.seek(int((a + zero) * av.time_base), backward=True)
                for k, p in enumerate(arq.demux(som)):
                    if not p.size or p.pts is None:
                        continue
                    t = float(p.pts * p.time_base) - zero
                    if t > z:
                        break
                    if t >= a - .1 and (not self.t or t > self.t[-1]):
                        self.t.append(t)
                        self.dados.append(self._limpo(bytes(p)))
                    if k % 512 == 0 and parar():
                        raise Parou
        return self

    @cached_property
    def combina(self):
        """O codificador que usa as mesmas janelas deste vídeo: o que faz as melhores emendas com ele."""
        quem, n = QUEM_FAZ[self.codec], 10
        if len(quem) == 1 or len(self.dados) < 6 * n:
            return quem[0]
        erro = dict.fromkeys(quem, 0.0)
        for f in (.1, .3, .5, .7, .9):
            i = int(f * (len(self.dados) - 2 * n)) + n // 2
            x = self.blocos(i - AQUECE, i + n, 0, len(self.dados))
            for nome in quem:
                try:
                    novos = _codificar(self.formato, nome, 320000, lambda a, z: _fatia(x, a, z), AQUECE, AQUECE + n - 4)
                except (av.error.FFmpegError, RuntimeError, ValueError):
                    erro[nome] = math.inf
                    continue
                for k in range(AQUECE + 1, AQUECE + n - 4):
                    y = self.par(self.dados[i - AQUECE + k - 1], novos[k])
                    certo = _fatia(x, k * self.formato.n, (k + 1) * self.formato.n)
                    erro[nome] += math.inf if y is None else float(((y - certo) ** 2).mean())
        return min(quem, key=erro.get)

    def par(self, antes, este):
        """O bloco que sai de `este` pacote quando o de antes é `antes`."""
        d = self._abrir()
        try:
            d.decode(av.Packet(antes))
            q = d.decode(av.Packet(este))
        except av.error.FFmpegError:
            return None
        return q[0].to_ndarray() if q else None

    def corridas(self):
        """[(primeiro, depois do último, segundo em que o primeiro toca)] dos pacotes que se seguem sem salto no relógio."""
        passo, t = self.formato.n / self.formato.hz, np.array(self.t)
        d, i, out = t - np.arange(len(t)) * passo, 0, []
        while i < len(d):
            w = 256
            while True:                                      # (a janela cresce: quase sempre a corrida vai até o fim)
                longe = np.abs(d[i:i + w] - d[i]) > FOLGA
                if longe.any() or i + w >= len(d):
                    break
                w *= 4
            f = i + int(longe.argmax()) if longe.any() else len(d)
            out.append((i, f, float(d[i:f].mean()) + i * passo))
            i = f
        return out

    def blocos(self, i, j, de, ate):
        """O som dos blocos [i, j), como um tocador os monta: (canais, n x (j - i)). Fora de [de, ate) é silêncio."""
        n = self.formato.n
        out = np.zeros((self.formato.canais, n * (j - i)), np.float32)
        a, z = max(i, de), min(j, ate)
        if a >= z:
            return out
        d = self._abrir()
        for k in range(max(0, a - 1), z):                    # (o de antes só completa o primeiro)
            try:
                q = d.decode(av.Packet(self.dados[k]))
            except av.error.FFmpegError:                     # um pacote estragado vira silêncio
                continue
            if k >= a and q:
                out[:, n * (k - i):n * (k - i + 1)] = q[0].to_ndarray()
        return out


def _fatia(x, a, z):
    """x[:, a:z], com silêncio onde x não chega."""
    out = np.zeros((len(x), z - a), np.float32)
    i, f = max(a, 0), min(z, x.shape[1])
    if i < f:
        out[:, i - a:f - a] = x[:, i:f]
    return out


def _volume_da_fala(codec, dados):
    """O "dialnorm" de um pacote Dolby Digital: as TVs abaixam o som por ele, e o que é refeito tem que levar o mesmo."""
    v, p = int.from_bytes(dados[:12].ljust(12, b"\0"), "big"), 0

    def bits(k):
        nonlocal p
        p += k
        return v >> (96 - p) & (1 << k) - 1
    if codec == "eac3":
        bits(45)
    else:
        bits(48)
        modo = bits(3)                                       # (os canais; alguns modos têm 2 bits a mais cada um)
        bits(2 * (bool(modo & 1 and modo != 1) + bool(modo & 4) + (modo == 2)) + 1)
    return -(bits(5) or 31)


@dataclass(slots=True)
class Peca:
    """Um som na grade. As posições são em amostras do arquivo final, e podem ser quebradas."""
    a: float
    z: float
    sobe: tuple                        # (começo, fim, é fade)
    desce: tuple
    ganho: float
    som: object                        # o montagem.Som de onde saiu
    fonte: Fonte = None                # None: o som não está no formato do arquivo final, e é todo refeito
    desl: int = 0                      # o pacote i da fonte fica no lugar i + desl da grade
    de: int = 0
    ate: int = 0                       # os pacotes dela: [de, ate)
    erro: float = 0.0                  # segundos que ela fica adiantada (menos que zero: atrasada)

    def volume(self, a, z):
        n = np.arange(a, z) + .5
        g = np.where((n >= self.a) & (n < self.z), self.ganho, 0.0)
        for (r0, r1, fade), sobe in ((self.sobe, True), (self.desce, False)):
            if r1 > a and r0 < z:
                x = np.clip((n - r0) / (r1 - r0), 0, 1)
                x = x if sobe else 1 - x
                g *= curva(x) if fade else x
        return g.astype(np.float32)


class Plano:
    """O que se copia e o que se refaz."""

    def __init__(self, m, parar=lambda: False, anda=lambda f: None):
        self.m, self.sons, self.fontes, self.zero = m, m.sons(), {}, tocador.comeco(m.original)
        usa = {}                                             # {fonte: segundos dela que dá para copiar}
        for s in self.sons:
            if m.ritmo(s.fonte) == 1.0 and s.ganho == 1:
                usa[s.fonte] = usa.get(s.fonte, 0) + (s.z - s.a) / SR
        pts = {s.fonte for s in self.sons if s.fonte != ORIGINAL}
        for f in usa:
            try:
                self.fontes[f] = Fonte(m.caminho(f), m.faixas.get(f, 0))
            except (av.error.FFmpegError, OSError) as e:
                raise SemVideo(f"Não consegui abrir {Path(m.caminho(f)).name}. Veja se ele continua na mesma pasta "
                               "e se o disco dele está ligado.") from e
        quanto = {}
        for f, s in usa.items():
            if f != ORIGINAL and not self.fontes[f].nao:
                quanto[self.fontes[f].formato] = quanto.get(self.fontes[f].formato, 0) + s
        if not quanto:
            raise NaoDa(self._motivo(pts))
        self.formato = fm = max(quanto, key=quanto.get)
        boas = {f: x for f, x in self.fontes.items() if x.formato == fm and not x.nao}
        self.modelo = max((f for f in boas if f != ORIGINAL), key=usa.get)
        boas = {f: x for f, x in boas.items() if fm.codec != "aac" or x.extra[:2] == boas[self.modelo].extra[:2]}
        self.n, self.hz, self.passo = fm.n, fm.hz, fm.n / fm.hz
        for k, (f, x) in enumerate(boas.items()):
            x.ler([(s.entra / SR, (s.entra + s.z - s.a) / SR) for s in self.sons if s.fonte == f], parar)
            anda((k + 1) / len(boas))
        self._encaixar(boas)
        self._repartir()

    def _motivo(self, pts):
        """Por que não há nada para copiar."""
        if not pts:
            return "Esta timeline não tem nenhum pedaço em português para copiar."
        if all(self.m.ritmo(f) != 1.0 for f in pts):
            return "O português desta timeline toca em outra velocidade, e isso só se faz criando o som de novo."
        ruins = [f for f in pts if f in self.fontes and self.fontes[f].nao]
        if not ruins:
            return "Todos os pedaços em português estão com o volume mudado, e isso só se faz criando o som de novo."
        nome, x = Path(self.m.caminho(ruins[0])).name, self.fontes[ruins[0]].nao
        return f"O som de “{nome}” {x}, e só dá para copiar AAC comum e Dolby Digital."

    def _encaixar(self, boas):
        """Escolhe o começo da grade e põe cada som nela."""
        passo = self.passo
        partes = []                          # [(som, [(primeiro pacote, depois do último, segundo do episódio do primeiro, peso)])]
        corridas = {f: x.corridas() for f, x in boas.items()}
        for s in self.sons:
            minhas = []
            if s.fonte in boas and s.ganho == 1:
                base, a, z = (s.entra - s.a) / SR, s.entra / SR, (s.entra + s.z - s.a) / SR
                for i, f, t in corridas[s.fonte]:
                    dentro = min(z, t + (f - i) * passo) - max(a, t)
                    if dentro > 0:
                        minhas.append((i, f, t - base, dentro))
            partes.append((s, minhas))
        volta = sum(p * np.exp(2j * np.pi * (x / passo % 1)) for _, ps in partes for _, _, x, p in ps)
        g0 = float(np.angle(volta) / (2 * np.pi) % 1 * passo) if volta else 0.0
        self.g0 = math.ceil((self.zero + g0) * 1000 - .5) / 1000 - self.zero       # segundos (o MKVToolNix atrasa por milissegundos)
        em = lambda v: (v / SR - self.g0) * self.hz                                  # noqa: E731 — amostra da timeline → da grade
        self.pecas = []
        for s, ps in partes:
            sobe, desce = ((em(r0), em(r1), f) for r0, r1, f in (s.sobe, s.desce))
            grupos = []
            for i, f, x, _ in ps:
                desl = round((x - self.g0) / passo) - i
                if grupos:
                    antes = grupos[-1].desl
                    if abs(x - self.g0 - (i + antes) * passo) <= (.5 + PERTO) * passo:
                        desl = antes
                erro = x - self.g0 - (i + desl) * passo
                if grupos and grupos[-1].desl == desl and grupos[-1].ate == i:
                    grupos[-1].ate = f
                    grupos[-1].erro = max(grupos[-1].erro, erro, key=abs)
                else:
                    grupos.append(Peca(em(s.a), em(s.z), sobe, desce, s.ganho, s, boas[s.fonte], desl, i, f, erro))
            for u, v in zip(grupos, grupos[1:]):             # o vídeo pulou um pacote (ou repetiu): o som some e volta ali
                r = RAMPA * self.hz
                u.z = float(min(u.ate + u.desl, v.de + v.desl) * self.n)
                v.a = float((v.de + v.desl) * self.n)
                u.desce, v.sobe = (u.z - r, u.z, False), (v.a, v.a + r, False)
            for g in grupos or [Peca(em(s.a), em(s.z), sobe, desce, s.ganho, s)]:
                antes = self.pecas[-1] if self.pecas else None
                if (antes and g.fonte and antes.fonte is g.fonte and antes.desl == g.desl and antes.ate == g.ate and antes.de == g.de
                        and not antes.desce[2] and not g.sobe[2] and abs(antes.desce[0] - g.sobe[0]) < 1):
                    antes.z, antes.desce = g.z, g.desce      # na grade, os dois são o mesmo som sem parar: não há corte
                    antes.erro = max(antes.erro, g.erro, key=abs)
                else:
                    self.pecas.append(g)

    def _repartir(self):
        """copia[k]: o pacote k da grade é copiado? dono[k]: a peça de onde ele vem."""
        n, total = self.n, self.m.amostra(self.m.dur) / SR
        self.k = k = max(1, math.ceil((total - self.g0) / self.passo))
        soam, dono = np.zeros(k + 2, np.int32), np.full(k + 2, -1, np.int32)
        for j, p in enumerate(self.pecas):
            soam[max(0, math.floor(p.a / n)):max(0, math.ceil(p.z / n))] += 1
            if p.fonte:
                a = max(math.ceil(max(p.a, p.sobe[1]) / n), p.de + p.desl + 1, 0)
                z = min(math.floor(min(p.z, p.desce[0]) / n), p.ate + p.desl, k + 2)
                if z > a:
                    dono[a:z] = j
        puro = (soam == 1) & (dono >= 0)
        self.soa, self.dono = soam[:k] > 0, dono
        copia = (puro[:-1] & puro[1:] & (dono[:-1] == dono[1:]))[:k]
        beira = np.flatnonzero(np.diff(np.r_[False, copia, False]))
        for a, z in zip(beira[::2], beira[1::2]):
            if z - a < CURTO:
                copia[a:z] = False
        self.copia = copia

    def taxa(self):
        """bits por segundo do que é refeito."""
        fm, x = self.formato, self.fontes[self.modelo]
        if fm.codec == "aac":                                # (o AAC não passa de 6 bits por amostra)
            return min({1: 160000, 2: 320000}.get(fm.canais, 640000), 5 * fm.hz * fm.canais)
        return round(len(x.dados[len(x.dados) // 2]) * 8 / self.passo / 1000) * 1000         # (o Dolby Digital é igual o tempo todo)

    def pacote(self, k):
        """O pacote do vídeo que cabe no lugar k da grade."""
        p = self.pecas[self.dono[k]]
        return p.fonte.dados[k - p.desl]

    def bloco(self, k):
        """O som do vídeo no lugar k da grade."""
        p = self.pecas[self.dono[k]]
        return p.fonte.blocos(k - p.desl, k - p.desl + 1, p.de, p.ate)

    def motivos(self):
        """{por que se refez: segundos}. Os motivos: "corte" (e fade), "original", "volume" e "formato"."""
        porque, n = np.zeros(self.k, np.int8), self.n            # (num bloco com dois sons vale o maior destes números)
        nomes = ("original", "formato", "volume", "corte")
        for p in self.pecas:
            q = 3 if p.fonte else 0 if p.som.fonte == ORIGINAL else 2 if p.ganho != 1 else 1
            a, z = max(0, math.floor(p.a / n)), max(0, math.ceil(p.z / n))
            porque[a:z] = np.maximum(porque[a:z], q)
        quais = ~self.copia & self.soa
        return {nome: float((quais & (porque == q)).sum()) * self.passo for q, nome in enumerate(nomes) if (quais & (porque == q)).any()}

    def refazer(self):
        """[(primeiro, depois do último, quanto a emenda pode se afastar antes dele, e depois)] dos trechos da grade que não se
        copiam."""
        b = np.r_[0, np.flatnonzero(np.diff(np.r_[False, ~self.copia, False])), self.k].tolist()
        return [(a, z, min(PROCURA, (a - antes) // 2), min(PROCURA, (depois - z) // 2))
                for antes, a, z, depois in zip(b[::2], b[1::2], b[2::2], b[3::2])]


class _Mistura:
    """O som da grade, em sequência."""

    def __init__(self, plano):
        self.p, self.fluxos = plano, {}

    def ler(self, a, z):
        p, n = self.p, self.p.n
        out = np.zeros((p.formato.canais, z - a), np.float32)
        for j, x in enumerate(p.pecas):
            i, f = max(a, math.floor(x.a)), min(z, math.ceil(x.z))
            if i >= f:
                if j in self.fluxos and x.z <= a:
                    self.fluxos.pop(j).fechar()
                continue
            if x.fonte:
                b0, b1 = math.floor(i / n), math.ceil(f / n)
                y = x.fonte.blocos(b0 - x.desl, b1 - x.desl, x.de, x.ate)[:, i - b0 * n:f - b0 * n]
            else:
                y = self._fluxo(j, x, i).ler(f - i)
            y = y * x.volume(i, f)
            out[:, i - a:f - a] += tocador._sem_estourar(y) if x.ganho > 1 else y
        return out

    def _fluxo(self, j, x, i):
        m, s, hz = self.p.m, x.som, self.p.hz
        quer = round((self.p.g0 + i / hz + (s.entra - s.a) / SR) * hz)
        f = self.fluxos.get(j)
        if f is None or abs(f.prox - quer) > 1:              # (até 1 é só o arredondamento)
            if f:
                f.fechar()
            try:
                f = Fluxo(m.caminho(s.fonte), m.faixas.get(s.fonte, 0), quer, veloc=m.ritmo(s.fonte), hz=hz, layout=self.p.formato.layout)
            except (av.error.FFmpegError, OSError) as e:
                raise SemVideo(f"Não consegui abrir {Path(m.caminho(s.fonte)).name}. Veja se ele continua na mesma pasta "
                               "e se o disco dele está ligado.") from e
            self.fluxos[j] = f
        return f

    def fechar(self):
        for f in self.fluxos.values():
            f.fechar()
        self.fluxos = {}


def _codificador(formato, nome, taxa, ajuste=None):
    cc = av.CodecContext.create(nome, "w")
    tipos = [f.name for f in cc.codec.audio_formats]
    cc.format = next((f for f in ("fltp", "flt", "s16") if f in tipos), tipos[0])
    cc.sample_rate, cc.layout, cc.bit_rate, cc.time_base = formato.hz, formato.layout, taxa, Fraction(1, formato.hz)
    cc.options = ajuste or {}
    cc.open()
    return cc


def _codificar(formato, nome, taxa, ler, a, z, ajuste=None, passou=lambda: None):
    """{lugar da grade: pacote} de [a, z), feitos do som que ler(amostra, amostra) dá."""
    cc = _codificador(formato, nome, taxa, ajuste)
    n, tipo = formato.n, cc.format.name
    sobra, adiante = ATRASO[nome] % n, ATRASO[nome] // n + 2
    out = {}

    def guardar(ps):
        for p in ps:
            k = round(p.pts / n)
            if a <= k < z:
                out[k] = bytes(p)
    for k0 in range(a - AQUECE, z + adiante, LOTE):
        k1 = min(k0 + LOTE, z + adiante)
        x = np.clip(ler(k0 * n + sobra, k1 * n + sobra), -1, 1)
        for k in range(k0, k1):
            y = x[:, (k - k0) * n:(k - k0 + 1) * n]
            if tipo != "fltp":
                y = y.T.reshape(1, -1)
                y = (y * 32767).astype(np.int16) if tipo == "s16" else y
            q = av.AudioFrame.from_ndarray(np.ascontiguousarray(y), format=tipo, layout=formato.layout)
            q.sample_rate, q.pts, q.time_base = formato.hz, k * n + sobra, Fraction(1, formato.hz)
            guardar(cc.encode(q))
        passou()
    guardar(cc.encode(None))
    if len(out) != z - a:
        raise RuntimeError(f"o codificador fez {len(out)} pacotes, e eram {z - a}")
    return out


def _emendar(plano, lugares, antes, depois):
    """O primeiro destes lugares em que a emenda sai igual ao vídeo, ou o que chega mais perto. A emenda no lugar k junta o
    pacote antes(k - 1) com o depois(k)."""
    melhor = math.inf, None
    for k in lugares:
        x, y = plano.bloco(k), plano.pecas[plano.dono[k]].fonte.par(antes(k - 1), depois(k))
        e = math.inf if y is None else float(((y - x) ** 2).mean())
        if e <= max(SURDO, BOA * float((x ** 2).mean())):
            return k
        if e < melhor[0] or melhor[1] is None:
            melhor = e, k
    return melhor[1]


def _refazer(plano, mistura, trecho, taxa, passou=lambda: None):
    """{lugar da grade: pacote} de um trecho de Plano.refazer(), com as emendas já escolhidas."""
    a, z, folga_a, folga_z = trecho
    lados = [k for k, f in ((a, folga_a), (z, folga_z)) if f]
    if lados:                                                # combina com os vídeos dos lados, ou com o do mais alto dos dois
        k = max(lados, key=lambda k: float((plano.bloco(k) ** 2).mean()))
        fonte = plano.pecas[plano.dono[k]].fonte
    else:
        fonte = plano.fontes[plano.modelo]
    quem = [fonte.combina, *(q for q in QUEM_FAZ[plano.formato.codec] if q != fonte.combina)]
    ajuste = {"dialnorm": str(_volume_da_fala(fonte.codec, fonte.dados[0]))} if fonte.codec != "aac" and fonte.dados else None
    for nome in quem:
        try:
            novos = _codificar(plano.formato, nome, taxa, mistura.ler, a - folga_a, z + folga_z, ajuste, passou)
            break
        except (av.error.FFmpegError, ValueError) as e:
            erro = e
    else:
        raise NaoDa(f"O português está em {plano.formato}, e aqui não há como refazer os fades e os cortes nesse formato.") from erro
    if folga_a:
        a = _emendar(plano, range(a, a - folga_a, -1), plano.pacote, novos.get)
    if folga_z:
        z = _emendar(plano, range(z, z + folga_z), novos.get, plano.pacote)
    plano.copia[a:z] = False
    return {k: novos[k] for k in range(a, z)}


@dataclass
class Feito:
    copiado: float                     # segundos copiados sem mexer
    refeito: dict                      # {por quê: segundos com som que foram feitos de novo}
    mudo: float                        # segundos em silêncio
    erro: float                        # segundos: o mais longe que um pedaço copiado ficou do lugar
    formato: str
    fora: float | None = None          # ms: medido no arquivo pronto

    @property
    def parte(self):
        """Quanto do som é cópia, de 0 a 1."""
        return self.copiado / max(1e-9, self.copiado + sum(self.refeito.values()))


def montar(m, parar=lambda: False, progresso=lambda f: None):
    """(o plano, os pacotes do arquivo final em ordem)."""
    plano = Plano(m, parar, lambda f: progresso(f * .4))
    taxa = plano.taxa()
    pacotes, mistura = [None] * plano.k, _Mistura(plano)
    trechos, feitos = plano.refazer(), 0
    total = sum(z - a for a, z, *_ in trechos) or 1

    def passou():
        if parar():
            raise Parou
    try:
        for x in trechos:
            for k, dados in _refazer(plano, mistura, x, taxa, passou).items():
                pacotes[k] = dados
            feitos += x[1] - x[0]
            progresso(.4 + feitos / total * .45)
    finally:
        mistura.fechar()
    for k in np.flatnonzero(plano.copia).tolist():
        pacotes[k] = plano.pacote(k)
    return plano, pacotes


def _provas(plano):
    """{segundo do arquivo final: som que tem que estar ali}, tirado dos vídeos em português."""
    out = {}
    ks = np.flatnonzero(plano.copia)
    dura = round(1.5 / plano.passo)
    for f in (.03, .2, .4, .6, .8, .96):
        k = int(ks[int(f * (len(ks) - 1))]) if len(ks) else -1
        if k < 0 or k + dura >= plano.k or not plano.copia[k:k + dura].all() or plano.dono[k] != plano.dono[k + dura]:
            continue
        p = plano.pecas[plano.dono[k]]
        x = p.fonte.blocos(k - p.desl, k - p.desl + dura, p.de, p.ate)
        if plano.hz != SR:
            q = av.AudioFrame.from_ndarray(np.ascontiguousarray(x), format="fltp", layout=plano.formato.layout)
            q.sample_rate = plano.hz
            muda = av.AudioResampler(format="fltp", layout=plano.formato.layout, rate=SR)
            x = np.concatenate([y.to_ndarray() for z in (q, None) for y in muda.resample(z)], 1)
        canais = tuple(c.name for c in av.AudioLayout(plano.formato.layout).channels)
        out[plano.zero + plano.g0 + k * plano.passo] = tocador._mistura(canais) @ x if len(canais) > 2 else x
    return out


def gerar(m, saida, progresso=lambda f: None, cancelar=lambda: False, nome=FAIXA):
    """Grava em `saida` (.mka) o som da montagem, com o português copiado, numa faixa com este nome. Devolve um Feito. O arquivo
    só aparece quando está pronto e conferido."""
    saida = Path(saida)
    plano, pacotes = montar(m, cancelar, progresso)
    fm = plano.formato
    cru, tmp = (saida.with_name(f".{saida.stem}.{os.getpid()}.{x}") for x in (fm.codec, "mka"))
    try:
        with open(cru, "wb") as f:                           # um pacote atrás do outro, sem relógio: quem embala põe
            asc = _do_asc(plano.fontes[plano.modelo].extra)
            f.writelines(_com_adts(x, asc) if fm.codec == "aac" else x for x in pacotes)
        progresso(.9)
        if cancelar():
            raise Parou
        provas, comeca = _provas(plano), (plano.zero + plano.g0) * 1000
        comum = ("--aac-is-sbr", "0:0") if fm.codec == "aac" else ()     # (abaixo de 44 kHz o mkvmerge suporia HE-AAC)
        tocador._embalar(cru, tmp, -comeca, *comum, nome=nome)
        fora = tocador.conferir(tmp, provas)
        if fora is not None and abs(fora) >= 1:
            tocador._embalar(cru, tmp, fora - comeca, *comum, nome=nome)
            fora = tocador.conferir(tmp, provas)
        with av.open(str(tmp)) as arq:                       # os pacotes saíram como entraram, e no mesmo formato?
            som = arq.streams.audio[0]
            saiu = (bytes(p) for p in arq.demux(som) if p.size)
            if som.codec_context.sample_rate != fm.hz or any(x != y for x, y in zip_longest(saiu, pacotes)):
                raise RuntimeError("o arquivo pronto não ficou igual ao que foi copiado")
        sistema.trocar(tmp, saida)
        progresso(1.0)
    finally:
        cru.unlink(missing_ok=True)
        tmp.unlink(missing_ok=True)
    return Feito(float(plano.copia.sum()) * plano.passo, plano.motivos(), float((~plano.copia & ~plano.soa).sum()) * plano.passo,
                 max((abs(p.erro) for p in plano.pecas if p.fonte), default=0.0), str(fm), fora)
