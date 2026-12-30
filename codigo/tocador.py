"""
tocador — toca a montagem do Editor (montagem.py) e grava o som dela.

Leve de propósito: nada é convertido nem copiado antes. Cada vídeo é lido só no ponto em que está tocando, a imagem já sai
no tamanho do monitor, e o que está parado não gasta nada.

  Fluxo     o som de um arquivo, em sequência, no relógio do próprio arquivo
  Mesa      a mistura: os pedaços, os fades e as duas faixas (o original e o português)
  Saida     o alto-falante, pelo Windows mesmo (waveOut)
  Imagem    os frames de uma faixa: a do original, ou a dos vídeos em português
  Tocador   tudo junto: tocar, parar, ir para um frame, dizer em que frame está
  Ondas     o desenho do som, lido aos poucos em segundo plano
  Miniaturas  os quadrinhos das faixas de vídeo, idem
  gerar     a mesma mistura, gravada num .mka pronto para o MKVToolNix

O relógio de tudo é o do som que sai do alto-falante: a imagem é que segue ele.
"""
from __future__ import annotations

import bisect
import ctypes
import hashlib
import math
import os
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from ctypes import wintypes as w
from functools import lru_cache
from pathlib import Path

import av
import numpy as np
from PIL import Image

import nucleo
import sistema
from montagem import FAIXA, ORIGINAL, SR, curva
from sistema import sem_pressa, subprocess

# As queixas do leitor de vídeo não interessam a ninguém. Tem que ser None: com qualquer nível, mesmo o mais alto, cada
# queixa pede a trava do Python, e um vídeo que se fecha nessa hora espera por ela segurando a mesma trava: tudo congela.
av.logging.set_level(None)
LOTE = 24                                              # pacotes de som lidos por vez (meio segundo)
FOLGA = 0.002                                          # segundos: até aqui, o relógio de um pacote só está arredondado
ANTES = 0.15                                           # o som é lido desde um pouco antes: o 1º pacote sai pela metade


# ------------------------------------------------------------------ som
@lru_cache(maxsize=16)
def _mistura(canais, para=("FL", "FR")):
    """A matriz que põe estes canais nos outros (em dois, quando não se diz quais). Em dois, o do centro e os de trás vão para
    os dois lados, 3 dB mais baixos, como manda a norma. (As falas de um original 5.1 ficam no
    do centro.)"""
    if para != ("FL", "FR"):
        return _em_outros(canais, para)
    m, meio = np.zeros((2, len(canais)), np.float32), math.sqrt(.5)
    lados = {"FL": (1, 0), "FR": (0, 1), "FC": (meio, meio), "BC": (.5, .5), "SL": (meio, 0), "SR": (0, meio), "BL": (meio, 0),
             "BR": (0, meio), "FLC": (meio, 0), "FRC": (0, meio), "DL": (1, 0), "DR": (0, 1)}
    for k, c in enumerate(canais):
        m[:, k] = lados.get(c, (0, 0))
    if not m.any():                                    # canais sem nome: os dois primeiros
        m[0, 0] = m[1, min(1, len(canais) - 1)] = 1
    return m


def _em_outros(canais, para):
    """O canal que existe nos dois lados passa inteiro, e o resto vai para onde iria em dois canais. Em mono, é a média dos dois."""
    if len(para) == 1:
        return (_mistura(canais) if len(canais) > 1 else np.ones((2, 1), np.float32)).mean(0, keepdims=True)
    iguais = {"SL": "BL", "BL": "SL", "SR": "BR", "BR": "SR"}
    m, dois = np.zeros((len(para), len(canais)), np.float32), _mistura(canais)
    for k, c in enumerate(canais if len(canais) > 1 else ("FC",)):
        la = c if c in para else iguais.get(c)
        if la in para:
            m[para.index(la), k] = 1
        elif "FL" in para and "FR" in para and len(canais) > 1:
            m[para.index("FL"), k], m[para.index("FR"), k] = dois[:, k]
    return m


def _estereo(q, para=("FL", "FR")):
    """Um quadro de som em (2, n), de -1 a 1. para: outros canais, no lugar dos dois."""
    x, canais = q.to_ndarray(), tuple(c.name for c in q.layout.channels)
    if not q.format.is_planar:
        x = x.reshape(-1, len(canais)).T
    if x.dtype != np.float32:
        x = (x.astype(np.float32) / {np.dtype(np.int16): 2 ** 15, np.dtype(np.int32): 2 ** 31}.get(x.dtype, 1)
             if x.dtype != np.uint8 else (x.astype(np.float32) - 128) / 128)
    if para != ("FL", "FR"):
        return x if canais == para else _mistura(canais, para) @ x
    return x if len(canais) == 2 else np.repeat(x, 2, 0) if len(canais) == 1 else _mistura(canais) @ x


class Fluxo:
    """O som de um arquivo a partir de uma amostra (48 kHz, contada no relógio do arquivo), lido em sequência. Cada pacote
    fica no tempo que o arquivo diz: os capítulos baixados aos pedaços têm um pequeno salto em cada emenda."""

    def __init__(self, path, faixa, amostra, absoluto=False, veloc=1.0, hz=SR, layout="stereo"):
        """absoluto: conta do zero do relógio do arquivo, e não de onde ele começa. veloc: a velocidade do som (1.04 = 4% mais
        rápido); as amostras são contadas já nela. hz e layout: como o som sai daqui."""
        self.arq, self.veloc, self.hz, self.layout = av.open(str(path)), veloc, hz, layout
        self.canais = tuple(c.name for c in av.AudioLayout(layout).channels)
        self.prox = self.ate = amostra                  # a próxima a entregar, e até onde já há som lido
        self.fila, self.corrida, self.acabou = deque(), None, False
        try:
            self.som = self.arq.streams.audio[faixa]
        except IndexError:                              # um vídeo sem som: silêncio
            self.som, self.acabou = None, True
            return
        self.zero = 0.0 if absoluto else (self.arq.start_time or 0) / av.time_base
        self.desde = amostra / hz * veloc + self.zero - ANTES
        if self.desde > 0:
            self.arq.seek(int(self.desde * av.time_base), backward=True)
        self.pacotes = self.arq.demux(self.som)

    def _quadros(self):
        """Os próximos quadros de som: [(segundos, som em estéreo, amostras por segundo)]."""
        out = []
        for p in self.pacotes:
            fim = p.dts is None and not p.size           # (o último, vazio: o leitor entrega o que ainda guardava)
            if not fim and p.pts is not None and float((p.pts + (p.duration or 0)) * p.time_base) < self.desde:
                continue
            try:
                for q in p.decode():
                    if q.pts is not None:
                        out.append(((float(q.pts * q.time_base) - self.zero) / self.veloc, _estereo(q, self.canais),
                                    q.sample_rate * self.veloc))
            except av.error.FFmpegError:                 # um pacote estragado vira silêncio
                pass
            if len(out) >= LOTE:
                return out
        self.acabou = True
        return out

    def _lote(self):
        corridas = []                                    # pedaços seguidos: [hz, começo de cada pacote, som]
        for t, x, hz in self._quadros():
            c = self.corrida
            if corridas:
                hz0, t0, xs, n = corridas[-1]
                if hz == hz0 and abs(t - (t0[0] + n / hz)) <= FOLGA:
                    t0.append(t - n / hz)
                    xs.append(x)
                    corridas[-1][3] += x.shape[1]
                    continue
            elif c and c["hz"] == hz and abs(t - (c["t"] + c["n"] / hz)) <= FOLGA:
                corridas.append([hz, [c["t"]], [x], c["n"] + x.shape[1]])
                continue
            corridas.append([hz, [t], [x], x.shape[1]])
            if len(corridas) == 1:
                self._encerrar()
        for k, (hz, ts, xs, n) in enumerate(corridas):
            if k:
                self._encerrar()
            if self.corrida is None:                     # (a média tira o arredondamento do relógio, de 1 ms no MKV)
                t = float(np.mean(ts))
                muda = av.AudioResampler(format="fltp", layout=self.layout, rate=self.hz) if round(hz) != self.hz else None
                self.corrida = dict(hz=hz, t=t, n=0, muda=muda, k=round(t * self.hz))
            self.corrida["n"] = n
            self._por(np.concatenate(xs, 1))
        if self.acabou:
            self._encerrar()

    def _encerrar(self):
        if self.corrida and self.corrida["muda"]:
            self._sair(self.corrida["muda"].resample(None))
        self.corrida = None

    def _por(self, x):
        c = self.corrida
        if not c["muda"]:
            return self._guardar(x)
        q = av.AudioFrame.from_ndarray(np.ascontiguousarray(x), format="fltp", layout=self.layout)
        q.sample_rate = round(c["hz"])
        self._sair(c["muda"].resample(q))

    def _sair(self, quadros):
        for q in quadros:
            self._guardar(q.to_ndarray())

    def _guardar(self, x):
        k = self.corrida["k"]
        self.corrida["k"] += x.shape[1]
        if k + x.shape[1] <= self.ate:
            return
        if k < self.ate:                                 # (o que já foi lido fica; a sobra do novo entra depois)
            x, k = x[:, self.ate - k:], self.ate
        self.fila.append((k, x))
        self.ate = k + x.shape[1]

    def ler(self, n):
        """As próximas n amostras: (canais, n). O que o arquivo não tem é silêncio."""
        out, a, z = np.zeros((len(self.canais), n), np.float32), self.prox, self.prox + n
        while self.ate < z and not self.acabou:
            self._lote()
        for k, x in self.fila:
            i, f = max(a, k), min(z, k + x.shape[1])
            if i < f:
                out[:, i - a:f - a] = x[:, i - k:f - k]
        while self.fila and self.fila[0][0] + self.fila[0][1].shape[1] <= z:
            self.fila.popleft()
        self.prox = z
        return out

    def fechar(self):
        self.arq.close()


def envelope(s, a, z):
    """O volume do som s em cada amostra de [a, z)."""
    g = np.full(z - a, s.ganho, np.float32)
    for (r0, r1, fade), sobe in ((s.sobe, True), (s.desce, False)):
        i, f = max(a, r0), min(z, r1)
        if i < f:
            x = (np.arange(i, f, dtype=np.float64) + .5 - r0) / (r1 - r0)
            x = x if sobe else 1 - x
            g[i - a:f - a] *= (curva(x) if fade else x).astype(np.float32)
    return g


def _sem_estourar(x, de=.85):
    """Um som que foi aumentado: os picos que passariam do máximo se achatam aos poucos, em vez de estalar."""
    alto = np.abs(x)
    if alto.max(initial=0) <= de:
        return x
    return np.where(alto > de, np.sign(x) * (de + (1 - de) * np.tanh((alto - de) / (1 - de))), x)


class SemVideo(Exception):
    """Um dos vídeos da montagem não abre (saiu do lugar, ou o disco dele não está ligado)."""


class Mudo:
    """No lugar de um arquivo que não abre: silêncio."""

    def __init__(self, amostra):
        self.prox = amostra

    def ler(self, n):
        self.prox += n
        return np.zeros((2, n), np.float32)

    def fechar(self):
        pass


class Mesa:
    """A mistura da montagem, em sequência, a partir de uma amostra da timeline. falta(caminho): chamada quando um vídeo não
    abre, e ele fica em silêncio; sem ela, dá erro (o som final não pode sair com um pedaço mudo sem ninguém saber)."""
    ADIANTE = 3 * SR                                     # o arquivo do próximo pedaço é aberto antes de ele começar

    def __init__(self, m, amostra=0, ligadas=("portugues",), falta=None):
        self.falta = falta
        self.m, self.prox, self.sons = m, amostra, m.sons()
        self.sons = [s for s in self.sons if s.z > amostra]
        self.ligadas = set(ligadas)
        self.volumes = {f: float(f in self.ligadas) for f in ("original", "portugues")}
        self.fluxos, self.inteiro = {}, None             # os abertos (ou se abrindo), e o do original inteiro
        self.abre = ThreadPoolExecutor(1)

    def _abrir(self, fonte, amostra):
        try:
            f = Fluxo(self.m.caminho(fonte), self.m.faixas.get(fonte, 0), amostra, veloc=self.m.ritmo(fonte))
            while f.ate < amostra + SR // 2 and not f.acabou:
                f._lote()
            return f
        except (av.error.FFmpegError, OSError) as e:
            if self.falta is None:
                raise SemVideo(f"Não consegui abrir {Path(self.m.caminho(fonte)).name}. Veja se ele continua na mesma pasta "
                               "e se o disco dele está ligado.") from e
            self.falta(self.m.caminho(fonte))
            return Mudo(amostra)

    def proximo(self, n):
        a, z = self.prox, self.prox + n
        out = np.zeros((2, n), np.float32)
        for faixa, ler in (("portugues", self._pedacos), ("original", self._original)):
            v0, v1 = self.volumes[faixa], float(faixa in self.ligadas)
            if v0 or v1:
                x = ler(a, z)
                out += x * v1 if v0 == v1 else x * np.linspace(v0, v1, n, dtype=np.float32)     # (ligar e desligar não estala)
            self.volumes[faixa] = v1
        self.prox = z
        return out

    def _original(self, a, z):
        if self.inteiro is None or self.inteiro.prox != a:
            if self.inteiro:
                self.inteiro.fechar()
            self.inteiro = self._abrir(ORIGINAL, a)
        return self.inteiro.ler(z - a)

    def _pedacos(self, a, z):
        out = np.zeros((2, z - a), np.float32)
        while self.sons and self.sons[0].z <= a:
            self._soltar(self.sons.pop(0))
        for s in self.sons:
            if s.a >= z + self.ADIANTE:
                break
            if s.a >= z:
                if id(s) not in self.fluxos:
                    self.fluxos[id(s)] = self.abre.submit(self._abrir, s.fonte, s.entra)
                continue
            i, f = max(a, s.a), min(z, s.z)
            fluxo, daqui = self.fluxos.get(id(s)), s.entra + i - s.a
            if isinstance(fluxo, Future):
                fluxo = fluxo.result()
            if fluxo is None or fluxo.prox != daqui:
                if fluxo:
                    fluxo.fechar()
                fluxo = self._abrir(s.fonte, daqui)
            self.fluxos[id(s)] = fluxo
            x = fluxo.ler(f - i) * envelope(s, i, f)
            out[:, i - a:f - a] += _sem_estourar(x) if s.ganho > 1 else x
        return out

    def _soltar(self, s):
        f = self.fluxos.pop(id(s), None)
        if f is not None:
            (f.result() if isinstance(f, Future) else f).fechar()

    def fechar(self):
        self.abre.shutdown(wait=True, cancel_futures=True)
        for f in self.fluxos.values():
            if not isinstance(f, Future):
                f.fechar()
            elif not f.cancelled() and not f.exception():
                f.result().fechar()
        self.fluxos = {}
        if self.inteiro:
            self.inteiro.fechar()
            self.inteiro = None


# ------------------------------------------------------------------ alto-falante
class _Formato(ctypes.Structure):
    """WAVEFORMATEX"""
    _pack_, _layout_ = 1, "ms"
    _fields_ = [("tipo", w.WORD), ("canais", w.WORD), ("hz", w.DWORD), ("por_s", w.DWORD), ("por_quadro", w.WORD), ("bits", w.WORD),
                ("mais", w.WORD)]


class _Bloco(ctypes.Structure):
    """WAVEHDR"""
    _fields_ = [("som", ctypes.c_void_p), ("tem", w.DWORD), ("gravado", w.DWORD), ("dono", ctypes.c_size_t), ("sinais", w.DWORD),
                ("voltas", w.DWORD), ("prox", ctypes.c_void_p), ("nada", ctypes.c_size_t)]


class _Hora(ctypes.Structure):
    """MMTIME"""
    _fields_ = [("tipo", w.UINT), ("valor", w.DWORD), ("resto", w.DWORD)]


@lru_cache(maxsize=1)
def _winmm():
    mm = ctypes.WinDLL("winmm")
    P, U, B = ctypes.c_void_p, w.UINT, ctypes.POINTER(_Bloco)
    for nome, *args in (("waveOutOpen", ctypes.POINTER(P), U, ctypes.POINTER(_Formato), P, P, w.DWORD), ("waveOutPrepareHeader", P, B, U),
                        ("waveOutUnprepareHeader", P, B, U), ("waveOutWrite", P, B, U), ("waveOutReset", P), ("waveOutClose", P),
                        ("waveOutGetPosition", P, ctypes.POINTER(_Hora), U), ("timeBeginPeriod", U), ("timeEndPeriod", U)):
        f = getattr(mm, nome)
        f.argtypes, f.restype = args, U
    k = sistema.k32
    k.CreateEventW.argtypes, k.CreateEventW.restype = (P, w.BOOL, w.BOOL, w.LPCWSTR), P
    k.WaitForSingleObject.argtypes, k.SetEvent.argtypes = (P, w.DWORD), (P,)
    return mm


class SemSaida(RuntimeError):
    """O Windows não aceitou tocar som agora."""


class Saida:
    """O alto-falante. fonte(n) dá as próximas n amostras, (2, n); é chamada de uma thread só."""
    BLOCO, BLOCOS = 2400, 5                              # 5 blocos de 50 ms na fila

    def __init__(self, fonte):
        self.fonte, self.parou, self.tocando = fonte, False, False
        self.mm, self.fila = _winmm(), ctypes.c_void_p()
        self.trava, self.altura, self.quer = threading.Lock(), 1.0, 1.0
        self.bruto, self.soma, self.visto, self.maior = 0, 0, (0.0, 0.0), 0.0          # o relógio (ver tocadas)
        self.sinal = sistema.k32.CreateEventW(None, False, False, None)                # o Windows avisa por ele que um bloco já tocou
        for self.tipo, bits in ((3, 32), (1, 16)):       # em float; se a placa não aceita, em 16 bits
            self.por_quadro = bits // 4
            quadro = _Formato(self.tipo, 2, SR, SR * self.por_quadro, self.por_quadro, bits, 0)
            erro = self.mm.waveOutOpen(ctypes.byref(self.fila), 0xFFFFFFFF, ctypes.byref(quadro), self.sinal, None, 0x50000)
            if not erro:
                break
        else:
            sistema.k32.CloseHandle(self.sinal)
            raise SemSaida("este computador está sem saída de som" if erro in (2, 6) else
                           f"o Windows não abriu a saída de som (código {erro})")
        self.thread = threading.Thread(target=self._alimentar, daemon=True)
        self.blocos = []
        try:
            for _ in range(self.BLOCOS):
                memoria = ctypes.create_string_buffer(self.BLOCO * self.por_quadro)
                b = _Bloco(som=ctypes.addressof(memoria), tem=len(memoria))
                b.memoria = memoria                      # (para ela não sumir enquanto toca)
                erro = self.mm.waveOutPrepareHeader(self.fila, ctypes.byref(b), ctypes.sizeof(b))
                if erro:
                    raise SemSaida(f"o Windows não preparou a saída de som (código {erro})")
                self.blocos.append(b)
            self.prontos = [fonte(self.BLOCO) for _ in self.blocos]                    # (ler os vídeos é o que demora)
        except BaseException:
            self.parar()
            raise

    def _tocar(self, b, x):
        """Põe este som na fila. False se já mandaram parar, ou se a placa sumiu."""
        v, self.altura = self.altura, self.quer
        if (v, self.altura) != (1.0, 1.0):               # (mudar o volume aos poucos, dentro do bloco, não estala)
            x = x * np.linspace(v, self.altura, x.shape[1], dtype=np.float32)
        x = np.clip(x, -1, 1).T
        x = np.ascontiguousarray(x, np.float32) if self.tipo == 3 else np.ascontiguousarray(np.rint(x * 32767), np.int16)
        ctypes.memmove(b.som, x.ctypes.data, x.nbytes)
        with self.trava:
            return not self.parou and not self.mm.waveOutWrite(self.fila, ctypes.byref(b), ctypes.sizeof(b))

    def _alimentar(self):
        k = 0
        while not self.parou:
            sistema.k32.WaitForSingleObject(self.sinal, 1000)
            while not self.parou and self.blocos[k].sinais & 1:                        # WHDR_DONE: já tocou
                if not self._tocar(self.blocos[k], self.fonte(self.BLOCO)):
                    return
                k = (k + 1) % self.BLOCOS

    def comecar(self):
        self.mm.timeBeginPeriod(1)                       # (sem isso as esperas do Windows são de 16 em 16 ms, e a imagem treme)
        self.tocando = True
        for b, x in zip(self.blocos, self.prontos):
            if not self._tocar(b, x):
                raise SemSaida("a saída de som parou de responder")
        self.prontos = ()
        self.thread.start()

    def volume(self, v):
        """De 0 a 1, só no alto-falante."""
        self.quer = float(v)

    def tocadas(self):
        """Quantas amostras já saíram. O Windows só diz isso a cada 10 ms ou mais; no meio, conta o tempo que passou."""
        with self.trava:
            h = _Hora(4)                                 # TIME_BYTES; se ele responde em outra medida, diz qual
            if not self.parou and not self.mm.waveOutGetPosition(self.fila, ctypes.byref(h), ctypes.sizeof(h)):
                por = {4: 1 / self.por_quadro, 2: 1, 1: SR / 1000}.get(h.tipo, 0)
                self.soma += ((h.valor - self.bruto + (1 << 31)) & 0xFFFFFFFF) - (1 << 31)     # (a conta dele dá a volta em 3 horas)
                self.bruto, agora = h.valor, time.perf_counter()
                if self.soma * por != self.visto[0]:
                    self.visto = self.soma * por, agora
                passou = min((agora - self.visto[1]) * SR, SR * .02) if self.soma else 0
                self.maior = max(self.maior, self.visto[0] + passou)
            return self.maior

    def parar(self):
        if self.parou:
            return
        self.parou = True
        with self.trava:
            self.mm.waveOutReset(self.fila)
        sistema.k32.SetEvent(self.sinal)
        if self.thread.is_alive() and self.thread is not threading.current_thread():
            self.thread.join(2)
        for b in self.blocos:
            self.mm.waveOutUnprepareHeader(self.fila, ctypes.byref(b), ctypes.sizeof(b))
        self.mm.waveOutClose(self.fila)
        sistema.k32.CloseHandle(self.sinal)
        if self.tocando:
            self.mm.timeEndPeriod(1)


# ------------------------------------------------------------------ imagem
class Video:
    """A imagem de um arquivo, em sequência a partir de qualquer ponto. Os tempos são os do arquivo, em segundos."""
    PERTO = 2.0                                          # segundos: até aqui é mais rápido seguir lendo do que procurar

    def __init__(self, path, threads=4, rascunho=False):
        """rascunho: gasta uns 40% menos, para uma imagem que vai aparecer pequena."""
        self.path, self.arq = str(path), av.open(str(path))
        try:
            self.v = self.arq.streams.video[0]
        except IndexError:
            self.arq.close()
            raise SemVideo(f"{Path(path).name} não tem imagem") from None
        self.v.thread_type, self.v.thread_count = "AUTO", threads
        if rascunho:
            self.v.codec_context.options = {"skip_loop_filter": "all"}
            self.v.codec_context.skip_frame = "NONREF"
        self.zero = (self.arq.start_time or 0) / av.time_base
        self.passo = float(1 / (self.v.average_rate or 30))
        self.forma = float(self.v.width * (self.v.sample_aspect_ratio or 1) / self.v.height)
        self.quadros, self.t = None, None                # de onde vêm os próximos, e o tempo do último

    def _tempo(self, q):
        return float(q.pts * q.time_base) - self.zero

    def procurar(self, seg, desistir=lambda: False):
        """(tempo, quadro) do frame que aparece neste segundo; None se não há mais. desistir(): pediram outro, serve o que
        está perto."""
        if self.quadros is None or self.t is None or not 0 < seg - self.t <= self.PERTO:
            onde = max(0.0, seg + self.zero - self.passo * .3)
            self.arq.seek(int(onde / self.v.time_base), stream=self.v, backward=True)
            self.quadros = self.arq.decode(self.v)
        ant = None
        for q in self.quadros:
            if q.pts is None:
                continue
            self.t = self._tempo(q)
            if self.t >= seg - self.passo / 2 or desistir():
                return self.t, q
            ant = q
        self.quadros = None
        return (self.t, ant) if ant is not None else None

    def chave(self, a, z):
        """(tempo, quadro) do primeiro quadro-chave de [a, z), que sai na hora; None se não há nenhum ali."""
        self.quadros = self.t = None
        try:
            self.arq.seek(int(max(0.0, a + self.zero) / self.v.time_base), stream=self.v, backward=False)
            q = next(q for q in self.arq.decode(self.v) if q.pts is not None)
        except (av.error.FFmpegError, StopIteration):    # (não há mais nenhum até o fim)
            return None
        t = self._tempo(q)
        return (t, q) if a - self.passo / 2 <= t < z else None

    def proximo(self):
        """O quadro seguinte; None no fim."""
        if self.quadros is None:
            return None
        q = next((q for q in self.quadros if q.pts is not None), None)
        if q is None:
            self.quadros = None
            return None
        self.t = self._tempo(q)
        return self.t, q

    def fechar(self):
        self.quadros = None
        self.arq.close()


def _no_tamanho(q, tamanho, forma, como):
    """O quadro como imagem, inteiro dentro do tamanho pedido (com barras pretas, se a forma é outra). Em RGBA, que a janela
    copia direto; a passagem por RGB evita uma conversão do FFmpeg que riscava a borda esquerda da imagem."""
    W, H = tamanho
    w, h = (W, H) if abs(forma - W / H) < .02 else (W, round(W / forma)) if forma > W / H else (round(H * forma), H)
    w, h = max(2, w // 2 * 2), max(2, h // 2 * 2)
    cor = "ITU709" if q.height >= 720 else "ITU601"
    r = q.reformat(width=w, height=h, format="rgb24", interpolation=como, src_colorspace=cor, dst_colorspace=cor)
    p = r.planes[0]
    im = Image.frombuffer("RGB", (w, h), bytes(p), "raw", "RGB", p.line_size, 1).convert("RGBA")
    if (w, h) != (W, H):
        fundo = Image.new("RGBA", (W, H), (0, 0, 0, 255))
        fundo.paste(im, ((W - w) // 2, (H - h) // 2))
        im = fundo
    return im


class Imagem:
    """A imagem de uma faixa, no tamanho do monitor. trechos: [(começo, fim, arquivo, segundo em que entra, velocidade)], em
    frames da timeline; fora deles não há imagem. Uma thread só lê: ou procura um frame (parado), ou vai lendo os seguintes
    (tocando), com os próximos trechos já abertos para a troca não travar."""
    FILA = 6                                             # frames prontos à frente
    ABERTOS = 3                                          # trechos seguintes já no ponto, e vídeos abertos ao procurar

    def __init__(self, trechos, rate, tamanho=(854, 480)):
        self.trechos, self.rate, self.tamanho = list(trechos), float(rate), tamanho
        self.cond = threading.Condition()
        self.pedido, self.tocando, self.fim, self.ligada = None, False, False, True
        self.achado, self.fila = None, deque()           # (frame, imagem ou None) do último procurado; os que vão tocar
        self.relogio = lambda: 0
        self.atual, self.video, self.guardados = None, None, {}       # o trecho e o vídeo de agora; os abertos ao procurar
        self.prontos, self.abre = {}, ThreadPoolExecutor(1)           # {começo do trecho: Future do vídeo no ponto}
        self.thread = threading.Thread(target=self._rodar, daemon=True)
        self.thread.start()

    # --- pedidos (da janela)
    def ir(self, frame):
        with self.cond:
            self.pedido, self.tocando = frame, False
            self.fila.clear()
            self.cond.notify()

    def tocar(self, frame, relogio):
        with self.cond:
            self.relogio, self.tocando, self.pedido = relogio, True, frame
            self.fila.clear()
            self.cond.notify()

    def mudar(self, trechos, rate=None):
        with self.cond:
            self.trechos, self.rate = list(trechos), float(rate or self.rate)

    def mudar_tamanho(self, tamanho):
        with self.cond:
            self.tamanho = tamanho

    def ligar(self, sim):
        """Desligada, ela não lê nada."""
        with self.cond:
            self.ligada = sim
            self.cond.notify()

    def pegar(self, frame):
        """A imagem para mostrar agora: (frame, imagem ou None = preto), ou None se nada mudou. Tocando, a última que já
        chegou a hora; parado, a que foi achada."""
        with self.cond:
            sai, self.achado = self.achado, None
            while self.tocando and self.fila and self.fila[0][0] <= frame:
                sai = self.fila.popleft()
            self.cond.notify()
        return sai

    def fechar(self):
        with self.cond:
            self.fim = True
            self.cond.notify()
        self.thread.join(3)

    # --- leitura (da thread)
    def _rodar(self):
        while True:
            with self.cond:
                while not self.fim and not (self.ligada and (self.pedido is not None
                                                             or self.tocando and self.no is not None and len(self.fila) < self.FILA)):
                    self.cond.wait()
                if self.fim:
                    break
                pedido, self.pedido = self.pedido, None
                tocando = self.tocando
            try:
                if pedido is not None:
                    self._procurar(pedido, tocando)
                else:
                    self._seguinte()
            except (av.error.FFmpegError, OSError, SemVideo, StopIteration, ValueError):      # um vídeo que não abre
                self._largar()
                self._por((pedido if pedido is not None else self.no, None), achado=pedido is not None)
                if pedido is None:
                    self._pular_trecho()
        self._largar()
        for v in self.guardados.values():
            v.fechar()
        self._soltar_prontos()
        self.abre.shutdown(wait=False, cancel_futures=True)

    no = None                                            # o próximo frame da timeline a mostrar, tocando (None = acabou)

    def _trecho(self, frame):
        """O trecho que está neste frame, ou None."""
        return next((x for x in self.trechos if x[0] <= frame < x[1]), None)

    def _segundo(self, x, frame):
        return (x[3] + (frame - x[0]) / self.rate) * x[4]

    def _frame(self, x, seg):
        return x[0] + round((seg / x[4] - x[3]) * self.rate)

    def _por(self, pronta, achado):
        with self.cond:
            if achado:
                self.achado = pronta
            elif self.tocando:
                self.fila.append(pronta)

    def _largar(self):
        """O vídeo de agora volta para os guardados (procurar perto dele de novo é rápido)."""
        v, self.video, self.atual = self.video, None, None
        if v is not None:
            velho = self.guardados.pop(v.path, None)
            if velho is not None:
                velho.fechar()
            self.guardados[v.path] = v
            while len(self.guardados) > self.ABERTOS:
                self.guardados.pop(next(iter(self.guardados))).fechar()

    def _procurar(self, frame, tocando):
        x = self._trecho(frame)
        if self.atual is not None and (x is None or x[2] != self.video.path):
            self._largar()
        self._soltar_prontos()
        self.no = frame
        if x is None:
            self._por((frame, None), achado=True)
            if tocando:
                self._pular_trecho()
            return
        if self.video is None:
            self.video = self.guardados.pop(x[2], None) or Video(x[2])
        self.atual = x
        r = self.video.procurar(self._segundo(x, frame), lambda: self.pedido is not None)
        self._por((frame, r and _no_tamanho(r[1], self.tamanho, self.video.forma, "BICUBIC")), achado=True)
        self.no = frame + 1
        if tocando:
            self._preparar()

    def _preparar(self):
        """Deixa os próximos trechos abertos, no primeiro frame deles."""
        for x in [x for x in self.trechos if x[0] >= (self.no or 0)][:self.ABERTOS]:
            if x[0] not in self.prontos:
                self.prontos[x[0]] = self.abre.submit(self._no_ponto, x)

    def _no_ponto(self, x):
        v = Video(x[2], threads=2)
        try:
            return v, v.procurar(self._segundo(x, x[0]))
        except BaseException:
            v.fechar()
            raise

    def _soltar_prontos(self):
        for f in self.prontos.values():
            if not f.cancel() and not f.exception():
                f.result()[0].fechar()
        self.prontos = {}

    def _pular_trecho(self):
        """Vai para o trecho seguinte. Antes dele, se há um vão, a imagem fica preta."""
        daqui = self.atual[1] if self.atual else self.no
        x = next((x for x in self.trechos if x[0] >= daqui), None)
        antes = self.video
        self.video = self.atual = None
        if antes is not None:
            antes.fechar()
        if x is None or x[0] > daqui:
            self._por((daqui, None), achado=False)
        if x is None:
            self.no = None
            return
        self.no = x[0]
        pronto = self.prontos.pop(x[0], None)
        self.video, r = pronto.result() if pronto else self._no_ponto(x)
        self.atual = x
        if r:
            self._por((x[0], _no_tamanho(r[1], self.tamanho, self.video.forma, "BILINEAR")), achado=False)
        self.no = x[0] + 1
        self._preparar()

    def _seguinte(self):
        if self.atual is None:
            return self._pular_trecho()
        r = self.video.proximo()
        n = self._frame(self.atual, r[0]) if r else self.atual[1]
        if n >= self.atual[1]:
            return self._pular_trecho()
        self.no = n + 1
        if n + 1 < self.relogio():                       # atrasado: não perde tempo com um frame que não vai aparecer
            return
        self._por((n, _no_tamanho(r[1], self.tamanho, self.video.forma, "BILINEAR")), achado=False)


def forma(path):
    """Largura dividida pela altura, como a imagem aparece."""
    try:
        with av.open(str(path)) as arq:
            v = arq.streams.video[0]
            return float(v.width * (v.sample_aspect_ratio or 1) / v.height)
    except (av.error.FFmpegError, OSError, IndexError, ZeroDivisionError):
        return 16 / 9


# ------------------------------------------------------------------ tudo junto
class Tocador:
    """imagens: a do original e a do português, cada uma no seu monitor. As que não estão à vista não são lidas."""

    def __init__(self, m, tamanho=(854, 480), avisar=lambda erro: None, ver=("original",)):
        self.m, self.avisar = m, avisar
        self.ligadas, self.altura = {"portugues"}, 1.0   # as faixas que se ouvem, e o volume do alto-falante
        self.imagens = {nome: Imagem([], m.rate, tamanho) for nome in ("original", "portugues")}
        self.imagens["original"].mudar([(0, m.dur, m.original, 0.0, 1.0)])
        self.parado, self.tocando = 0, False
        self.saida = self.mesa = None
        self.vez, self.trava = 0, threading.RLock()
        self.faltou = set()                              # os vídeos que não abriram, e tocaram como silêncio
        self.ver(ver)

    def trocar(self, m):
        """Passa para outra montagem, parado no começo dela. As mesmas threads servem, e os vídeos que já estão abertos também."""
        self.parar(imagem=False)
        self.m, self.parado, self.faltou = m, 0, set()
        self.imagens["original"].mudar([(0, m.dur, m.original, 0.0, 1.0)], m.rate)
        self.imagens["portugues"].mudar(self._trechos(), m.rate)

    def _trechos(self):
        m, out, f = self.m, [], 0
        for p in m.pedacos:
            if p.fonte == ORIGINAL:
                continue
            if self.fundo and p.ini > f:
                out.append((f, p.ini, m.original, f / float(m.rate), 1.0))
            out.append((p.ini, p.fim, m.caminho(p.fonte), p.entra, m.ritmo(p.fonte)))
            f = p.fim
        if self.fundo and f < m.dur:
            out.append((f, m.dur, m.original, f / float(m.rate), 1.0))
        return out

    def ver(self, quais, fundo=False):
        """Quais imagens estão à vista. fundo: onde não há português, a imagem dele mostra o original que está embaixo."""
        self.vistas, self.fundo = set(quais), fundo
        self.imagens["portugues"].mudar(self._trechos())
        for nome, im in self.imagens.items():
            im.ligar(nome in self.vistas)
        self._imagens(self.onde())

    def _imagens(self, frame):
        for im in self.imagens.values():
            im.tocar(frame, self.onde) if self.tocando else im.ir(frame)

    def tamanho(self, tam):
        for im in self.imagens.values():
            im.mudar_tamanho(tam)
        if not self.tocando:
            self._imagens(self.parado)

    def espiar(self, frame):
        """Mostra um frame sem ir para ele; None volta para o de agora."""
        if not self.tocando:
            self._imagens(self.parado if frame is None else max(0, min(self.m.dur - 1, frame)))

    def onde(self):
        """O frame em que está."""
        s = self.saida
        if not self.tocando or s is None:
            return self.parado
        return min(self.m.dur, int((self.comecou + s.tocadas()) / SR * float(self.m.rate) + 1e-6))

    def falta(self):
        """Tocando: em quantos ms muda o frame. A janela só precisa olhar de novo aí."""
        s = self.saida
        if s is None:
            return 8
        x = (self.comecou + s.tocadas()) / SR * float(self.m.rate) + 1e-6
        return max(2, math.ceil((1 - x % 1) / float(self.m.rate) * 1000))

    def ir(self, frame):
        frame = max(0, min(self.m.dur - 1, int(frame)))
        toca = self.tocando
        self.parar(imagem=False)
        self.parado = frame
        if toca:
            self.tocar()
        else:
            self._imagens(frame)

    def tocar(self):
        if self.tocando:
            return
        if self.parado >= self.m.dur - 1:                # no fim: volta ao começo
            self.parado = 0
        with self.trava:
            self.vez += 1
            self.tocando = True
        threading.Thread(target=self._comecar, args=(self.vez, self.parado), daemon=True).start()

    def _comecar(self, vez, frame):
        mesa = saida = None
        try:
            self._imagens(frame)
            amostra = self.m.amostra(frame)
            mesa = Mesa(self.m, amostra, self.ligadas, self.faltou.add)
            mesa.ligadas = self.ligadas                  # (o mesmo conjunto: ligar e desligar vale na hora)
            saida = Saida(mesa.proximo)
            saida.volume(self.altura)
            with self.trava:
                if vez != self.vez:                      # já mandaram parar
                    raise InterruptedError
                saida.comecar()
                self.comecou, self.saida, self.mesa = amostra, saida, mesa
        except Exception as e:                           # noqa: BLE001 — sem som, a janela continua de pé
            if saida:
                saida.parar()
            if mesa:
                mesa.fechar()
            with self.trava:
                if vez == self.vez:
                    self.tocando = False
                    self._imagens(frame)
                    self.avisar(e)

    def parar(self, imagem=True):
        """Para, e fica no frame em que estava."""
        with self.trava:
            if not self.tocando:
                return
            self.parado = min(self.onde(), self.m.dur - 1)
            self.vez += 1
            self.tocando = False
            saida, mesa, self.saida, self.mesa = self.saida, self.mesa, None, None
        if saida:
            saida.parar()
            mesa.fechar()
        if imagem:
            self._imagens(self.parado)

    def volume(self, v):
        self.altura = v
        if self.saida:
            self.saida.volume(v)

    def ligar(self, faixa, sim):
        (self.ligadas.add if sim else self.ligadas.discard)(faixa)

    def mudou(self):
        """A montagem mudou: o que está tocando recomeça do mesmo lugar, já com ela nova."""
        self.imagens["portugues"].mudar(self._trechos())
        if self.tocando:
            self.parar(imagem=False)
            self.tocar()
        else:
            self._imagens(self.parado)

    def fechar(self):
        self.parar(imagem=False)
        for im in self.imagens.values():
            im.fechar()


# ------------------------------------------------------------------ os quadrinhos das faixas de vídeo
def _quem(m, fonte):
    """(arquivo, faixa de som, velocidade): o que distingue uma fonte das outras, seja qual for a montagem."""
    return m.caminho(fonte), m.faixas.get(fonte, 0), m.ritmo(fonte)


class Miniaturas:
    """As imagens pequenas da V1 e da V2. Uma thread só, com o que sobra do processador, lê o que aparece na tela; enquanto
    toca ou se arrasta a agulha, ela espera. De longe serve um quadro-chave de dentro do lugar, que sai em 10 ms."""
    LONGE, GUARDA, ABERTOS = 1.5, 1500, 3                # segundos por quadrinho; quantos ficam guardados; vídeos abertos

    def __init__(self, m, avisar, tamanho=(85, 48)):
        self.m, self.avisar, self.tamanho = m, avisar, tamanho
        self.cond = threading.Condition()
        self.feitas, self.ordem = {}, deque()            # {_quem(m, fonte): ([segundos em ordem], [imagens])}
        self.falta, self.pausa, self.fim, self.abertos, self.ruins = [], False, False, {}, set()
        self.thread = threading.Thread(target=self._rodar, daemon=True)
        self.thread.start()

    def trocar(self, m):
        """Passa para outra montagem. O que já foi lido dos vídeos que as duas têm continua servindo."""
        self.m = m
        self.pedir([])

    def medir(self, tamanho):
        with self.cond:
            if tamanho != self.tamanho:
                self.tamanho, self.feitas, self.falta = tamanho, {}, []
                self.ordem.clear()

    def pegar(self, fonte, a, z):
        """(imagem, é dali mesmo) para o lugar que vai do segundo a ao z da fonte. Se a dele ainda não foi lida, a mais perto
        que houver, ou None."""
        qual = _quem(self.m, fonte)
        ts, ims = self.feitas.get(qual, ((), ()))
        i = bisect.bisect_left(ts, a - .02)
        if i < len(ts) and ts[i] < z:
            return ims[i], True
        perto = min((k for k in (i - 1, i) if 0 <= k < len(ts)), key=lambda k: abs(ts[k] - a), default=None)
        return (ims[perto] if perto is not None and abs(ts[perto] - a) < 2 * (z - a) else None), qual[0] in self.ruins

    def pedir(self, falta):
        """[(fonte, a, z)]: o que ler agora. O pedido de antes é esquecido."""
        with self.cond:
            self.falta = [(_quem(self.m, fonte), a, z) for fonte, a, z in falta]
            self.cond.notify()

    def esperar(self, sim):
        if sim != self.pausa:
            with self.cond:
                self.pausa = sim
                self.cond.notify()

    def fechar(self):
        with self.cond:
            self.fim = True
            self.cond.notify()
        self.thread.join(3)

    def _rodar(self):
        sem_pressa()
        while True:
            with self.cond:
                while not self.fim and (self.pausa or not self.falta):
                    self.cond.wait()
                if self.fim:
                    break
                (qual, a, z), tam = self.falta.pop(0), self.tamanho
            try:
                t, im = self._ler(qual[0], qual[2], a, z, tam)
            except (av.error.FFmpegError, OSError, SemVideo, ValueError):
                self.ruins.add(qual[0])
                continue
            with self.cond:
                if tam != self.tamanho or t is None:
                    continue
                ts, ims = self.feitas.setdefault(qual, ([], []))
                i = bisect.bisect_left(ts, t)
                ts.insert(i, t)
                ims.insert(i, im)
                self.ordem.append((qual, t))
                while len(self.ordem) > self.GUARDA:     # as mais velhas saem
                    f, t = self.ordem.popleft()
                    ts, ims = self.feitas[f]
                    i = bisect.bisect_left(ts, t)
                    del ts[i], ims[i]
            self.avisar()
        for v in self.abertos.values():
            v.fechar()

    def _ler(self, path, k, a, z, tam):
        if path in self.ruins:
            return None, None
        v = self.abertos.pop(path, None) or Video(path, threads=1, rascunho=True)
        self.abertos[path] = v
        while len(self.abertos) > self.ABERTOS:
            self.abertos.pop(next(iter(self.abertos))).fechar()
        r = (v.chave(a * k, z * k) if z - a >= self.LONGE else None) or v.procurar(a * k)
        if r is None:
            return None, None
        # (o tempo guardado fica dentro do lugar pedido, mesmo quando o vídeo acaba antes)
        return max(a, min(r[0] / k, z - 1e-3)), np.asarray(_no_tamanho(r[1], tam, v.forma, "AREA"))[..., :3]


def capa(path, tamanho=(64, 36), onde=.3):
    """Um quadrinho do vídeo, para a lista de timelines; None se não há."""
    v = Video(path, threads=1, rascunho=True)
    try:
        dura = (v.arq.duration or 0) / av.time_base
        r = v.chave(dura * onde, dura + 1)
        return _no_tamanho(r[1], tamanho, v.forma, "AREA").convert("RGB") if r else None
    finally:
        v.fechar()


# ------------------------------------------------------------------ desenho do som
class Ondas:
    """O volume de cada fonte a cada 5 ms (0 a 255), lido em segundo plano e guardado no cache. pegar() devolve o que já
    há; avisar() é chamado (de outra thread) quando chega mais."""
    POR_S = 200
    PASSO = 20 * POR_S                                   # 20 segundos por leitura
    NADA = 255                                           # ainda não foi lido

    def __init__(self, m, avisar=lambda: None):
        self.m, self.avisar, self.fim = m, avisar, False
        self.tudo, self.lidos, self.trava = {}, {}, threading.Lock()  # {_quem(m, fonte): ...}
        self.vagas, self.pedidos = ThreadPoolExecutor(3), []
        self.falta = 0

    def trocar(self, m):
        """Passa para outra montagem. O que já foi lido fica, e o que nem começou a ser lido para a de antes espera."""
        with self.trava:
            self.m = m
            for f, qual, ks in self.pedidos:
                if f.cancel():
                    self.lidos[qual].difference_update(ks)
                    self.falta -= len(ks)
            self.pedidos = []

    def _arquivo(self, qual):
        p = Path(qual[0])
        st = p.stat()
        chave = f"{sistema.identidade(p)}|{st.st_size}|{st.st_mtime}|{qual[1]}|{qual[2]}|{self.POR_S}|onda-1"
        return nucleo.CACHE / f"{hashlib.sha1(chave.encode()).hexdigest()[:16]}.onda"

    def _abrir(self, fonte):
        qual = _quem(self.m, fonte)
        if qual in self.tudo:
            return qual, self.tudo[qual]
        n = max(1, math.ceil(self.m.tem.get(fonte, 0) * self.POR_S) + 1)
        x = np.full(n, self.NADA, np.uint8)
        try:
            velho = np.fromfile(self._arquivo(qual), np.uint8)
            if len(velho) == n:
                x = velho
        except OSError:
            pass
        self.tudo[qual] = x
        self.lidos[qual] = {k for k in range(0, n, self.PASSO) if (x[k:k + self.PASSO] != self.NADA).all()}
        return qual, x

    def pedir(self, trechos):
        """trechos: [(fonte, segundo do começo, segundo do fim)]. Lê, na ordem, o que ainda falta deles."""
        for fonte, a, z in trechos:
            with self.trava:
                try:
                    qual, x = self._abrir(fonte)
                except OSError:
                    continue
                i = max(0, int(a * self.POR_S)) // self.PASSO * self.PASSO
                faltam = [k for k in range(i, min(len(x), max(i + 1, math.ceil(z * self.POR_S))), self.PASSO)
                          if k not in self.lidos[qual]]
                self.lidos[qual].update(faltam)
                self.falta += len(faltam)
                juntos = []                              # leituras seguidas viram uma: procurar no arquivo custa mais que ler
                for k in faltam:
                    if juntos and juntos[-1][-1] + self.PASSO == k and len(juntos[-1]) < 15:
                        juntos[-1].append(k)
                    else:
                        juntos.append([k])
                self.pedidos = [q for q in self.pedidos if not q[0].done()] + [
                    (self.vagas.submit(self._ler, qual, ks), qual, ks) for ks in juntos]

    def _ler(self, qual, ks):
        fluxo, por = None, SR // self.POR_S
        try:
            for k in ks:
                if self.fim:
                    return
                x = self.tudo[qual]
                n = min(self.PASSO, len(x) - k)
                try:
                    fluxo = fluxo or Fluxo(qual[0], qual[1], k * por, veloc=qual[2])
                    som = np.abs(fluxo.ler(n * por)).max(0).reshape(n, por).max(1)
                except (av.error.FFmpegError, OSError):
                    som = np.zeros(n, np.float32)
                x[k:k + n] = np.minimum(254, som * 254).astype(np.uint8)
                with self.trava:
                    self.falta -= 1
                self.avisar()
        finally:
            if fluxo:
                fluxo.fechar()
        if not self.falta:
            self.guardar()

    def pegar(self, fonte, a, z, n):
        """n colunas do desenho de [a, z) segundos da fonte: o maior volume em cada uma, de 0 a 1; -1 = ainda não lido."""
        x = self.tudo.get(_quem(self.m, fonte))
        if x is None or n <= 0:
            return np.full(max(0, n), -1, np.float32)
        b = np.linspace(a * self.POR_S, z * self.POR_S, n + 1)
        i = np.clip(np.floor(b).astype(np.int64), 0, len(x) - 1)
        i0, i1 = i[:-1], np.maximum(i[:-1] + 1, i[1:])
        lo, hi = int(i0[0]), int(min(len(x), i1[-1]))
        y = x[lo:hi]
        nada = y == self.NADA
        y = np.where(nada, 0, y)
        fora = (b[1:] <= 0) | (b[:-1] >= len(x))
        corte = np.minimum(i0 - lo, len(y) - 1)
        out = np.maximum.reduceat(y, corte).astype(np.float32) / 254 if n > 1 else np.array([y.max() / 254], np.float32)
        if nada.any():
            out[np.minimum.reduceat(nada, corte) if n > 1 else np.array([nada.all()])] = -1
        out[fora] = 0
        return out

    def guardar(self):
        with self.trava:
            itens = list(self.tudo.items())
        for qual, x in itens:
            f = self._arquivo(qual)
            tmp = f.with_suffix(f".{os.getpid()}.{threading.get_ident()}.part")
            try:
                f.parent.mkdir(parents=True, exist_ok=True)
                x.tofile(tmp)
                sistema.trocar(tmp, f)
            except OSError:                              # sem o cache, a próxima vez só demora mais
                sistema.apagar(tmp)

    def fechar(self):
        self.fim = True
        self.vagas.shutdown(wait=False, cancel_futures=True)


# ------------------------------------------------------------------ gravar
class Parou(Exception):
    """Cancelado no meio."""


def _desvio(quer, tem, folga=SR // 10):
    """Quantas amostras `tem` está atrasado em relação a `quer`, que começa `folga` antes; None se não dá para saber."""
    n = 2 * len(tem)
    g = np.fft.irfft(np.fft.rfft(tem, n) * np.conj(np.fft.rfft(quer, n)))
    k = int(np.argmax(g[:2 * folga]))
    forca = g[k] / max(1e-9, math.sqrt(float((quer ** 2).sum()) * float((tem ** 2).sum())))
    return k - folga if forca > .5 else None


def comeco(path):
    """Em que segundo do próprio relógio o arquivo começa (quase sempre 0)."""
    with av.open(str(path)) as arq:
        return (arq.start_time or 0) / av.time_base


def conferir(arquivo, amostras):
    """Em que milissegundo do relógio do arquivo ficou o começo do som. amostras: {segundo: som que devia estar ali}."""
    out = []
    for t, x in amostras.items():
        folga = SR // 10
        f = Fluxo(arquivo, 0, round(t * SR) - folga, absoluto=True)
        try:
            d = _desvio(x.mean(0), f.ler(x.shape[1] + 2 * folga).mean(0), folga)
        finally:
            f.fechar()
        if d is not None:
            out.append(d / SR * 1000)
    return float(np.median(out)) if out else None


def _rodar(cmd):
    r = subprocess.run([str(x) for x in cmd], capture_output=True, text=True)
    if r.returncode not in (0, 1):                       # (o mkvmerge devolve 1 quando só tem avisos)
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1] if r.stderr or r.stdout else "erro desconhecido")


def _matar(p):
    p.kill()
    try:
        p.stdin.close()
    except OSError:                                      # (o que ainda ia para ele não tem mais para onde ir)
        pass
    p.wait()


def _embalar(m4a, mka, atraso, *mais, nome=FAIXA):
    """O .m4a num .mka com este nome de faixa e em pt-BR. atraso: ms a descontar. mais: outras opções do mkvmerge para ele."""
    mkvmerge = sistema.mkvmerge()
    if mkvmerge:
        _rodar([mkvmerge, "-o", mka, *(["--sync", f"0:{-round(atraso)}"] if round(atraso) else []), "--track-name", f"0:{nome}",
                "--language", "0:pt-BR", "--default-track-flag", "0:yes", *mais, m4a])
    else:
        _rodar(["ffmpeg", "-y", "-v", "error", "-nostdin", *(["-itsoffset", f"{-atraso / 1000:.3f}"] if round(atraso) else []),
                "-i", m4a, "-c", "copy", "-metadata:s:a:0", f"title={nome}", "-metadata:s:a:0", "language=por",
                "-disposition:a:0", "default", mka])


def gerar(m, saida, progresso=lambda f: None, cancelar=lambda: False, nome=FAIXA):
    """Grava o som da montagem em `saida` (.mka, AAC de 320 kbps), numa faixa com este nome. Devolve quantos ms ele ficou fora do
    lugar, medidos no arquivo pronto (None = não deu para medir). O arquivo só aparece quando está pronto.
    O lugar é o do relógio do original: no MKVToolNix os dois ficam lado a lado, sem atraso para acertar."""
    saida = Path(saida)
    if saida.exists():
        try:                                             # (antes de começar: no Windows, um arquivo aberto não pode ser trocado)
            saida.rename(saida)
        except PermissionError:
            raise RuntimeError(f"{saida.name} está aberto em outro programa. Feche ele e tente de novo.") from None
    m4a, tmp = saida.with_name(f".{saida.stem}.{os.getpid()}.m4a"), saida.with_name(f".{saida.stem}.{os.getpid()}.mka")
    total, feito = m.amostra(m.dur), 0
    mesa, provas = Mesa(m), {}
    onde = {round(total * f / SR) for f in (.03, .2, .4, .6, .8, .96)}
    try:
        p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "pipe:0", "-c:a", "aac",
                              "-b:a", "320k", str(m4a)], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            while feito < total:
                if cancelar():
                    raise Parou
                x = mesa.proximo(min(2 * SR, total - feito))
                if feito // SR in onde or feito // SR + 1 in onde:
                    provas[feito / SR] = x
                p.stdin.write(np.clip(x, -1, 1).T.astype(np.float32).tobytes())
                feito += x.shape[1]
                progresso(feito / total * .97)
            p.stdin.close()
            if p.wait():
                raise BrokenPipeError
        except OSError as e:
            _matar(p)
            raise RuntimeError("o ffmpeg não conseguiu gravar o som. Veja se há espaço no disco.") from e
        except BaseException:
            _matar(p)
            raise
        _embalar(m4a, tmp, 0, nome=nome)
        fora, certo = conferir(tmp, provas), comeco(m.original) * 1000
        if fora is not None and abs(fora - certo) >= 1:  # o codificador atrasa o som, e nem sempre o arquivo diz quanto
            _embalar(m4a, tmp, fora - certo, nome=nome)
            fora = conferir(tmp, provas)
        sistema.trocar(tmp, saida)
        progresso(1.0)
        return None if fora is None else fora - certo
    finally:
        mesa.fechar()
        sistema.apagar(m4a, tmp)


def esperar(condicao, segundos=5.0):
    """Espera até a condição valer (para os testes)."""
    fim = time.monotonic() + segundos
    while time.monotonic() < fim:
        if condicao():
            return True
        time.sleep(.005)
    return False
