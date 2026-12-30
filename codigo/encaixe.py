"""
encaixe — põe o som em português na boca dos atores, e o do original no volume do português.

A comparação casa as imagens. Só que, dentro de um vídeo, o som pode estar fora da própria imagem, e aí não basta pôr o som
junto com ela: é preciso saber quanto ele está atrasado ali. A imagem continua sendo a base. O que se mede aqui é só o que
falta, sempre bem perto do lugar que ela dá.

  emenda   Um capítulo baixado de certos serviços é feito de partes, uma por intervalo comercial. O som da primeira chega 57 ms depois da
           imagem, e em cada emenda entra um pacote de som a mais (23,2 ms): na última parte ele já passa de 150 ms. Isso não
           se adivinha pelo som, se lê no arquivo: há um quadro-chave a cada tantos quadros, e o ritmo só quebra nas emendas.
           Medido em 29/12/2026 em 20 capítulos (031 a 050) de três jeitos que concordam: onde o som de cada parte começa, os
           lábios dos atores (1.935 fechamentos de boca: 57,5 ± 2 ms) e a música do original (com esta conta o som em
           português fica a uma distância só dela o episódio inteiro; sem ela, mudava até 200 ms de um bloco para o outro).
  musica   Os outros vídeos. A música e os efeitos são os mesmos nas duas versões, e a correlação diz onde eles batem, sem
           erro de um milésimo. As falas ficam no meio do estéreo, e no lado (o que muda de uma caixa para a outra) quase só há
           música: compara-se o meio com o meio e o lado com o lado, e basta que um dos dois veja. Às vezes o lugar muda no meio
           de um clipe (faltam uns quadros na gravação): ali o som também muda. O som do original pode não estar em cima da
           própria imagem: nos pedaços com emenda se vê quanto, e se desconta.
  dentro   Um episódio já pronto leva as duas faixas, a do português e a do original. Num pedaço curto demais para medir
           aqui (as cenas do capítulo anterior), mede-se lá, uma contra a outra, em volta do mesmo lugar.
  video    Onde nada disso dá certo, vale a medida mais comum dos outros pedaços do mesmo vídeo.
  nada     Sem nenhuma, o som fica junto com a imagem, e o pedaço entra na lista dos que convém ouvir.

Os pedaços do original que tapam buracos andam junto: tocam onde a música deles continua a do português.

Falta saber onde o som passa de um lugar para o outro. O corte da imagem quase nunca é o melhor lugar: em 30/12/2026, oito
episódios montados à mão mostraram que a pessoa leva o corte para o silêncio entre duas músicas. O _passar faz essa conta. Nos
créditos, de imagem parada, quem diz o lugar é a música que já vinha da última cena (_continua). E um corte que caiu no meio de
uma música, onde o som não muda nada, vai para onde ele muda: o começo ou o fim dela (_a_toa).
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path

import av
import numpy as np

import nucleo
import sistema
from montagem import CONTAS, MUDO, NIVEL
from tocador import SR, Fluxo, sem_pressa

PACOTE = 1024                          # amostras num pacote AAC
PRIMEIRO = 0.057                       # segundos que o som da primeira parte chega depois da imagem
HZ = 16000                             # a leitura das medidas
JANELA, PASSO, ALCANCE = 4.0, 2.0, 0.36      # segundos: cada comparação, de quanto em quanto, e até onde se procura
CENTRO = 0.09                          # segundos: a procura é em volta daqui (o som costuma chegar depois da imagem)
BLOCO = int(HZ * .4)                   # amostras: o volume é medido de 0,4 em 0,4 segundo
CASA = 4                               # amostras: a precisão com que as janelas se juntam (0,25 ms)
CERTO = 14.0, 16.0, 14.0, 9.0          # a força mínima, com nenhuma, 1, 2 ou mais janelas que batem (o ruído chega a 12)
MUDAR = 16.0                           # quanto a força tem que ganhar para valer uma mudança de lugar
PERTO = 0.045                          # segundos: mudança que a imagem não teria como mostrar (pouco mais que um quadro)
IGUAL = 0.0025                         # segundos: lugares mais perto que isso são o mesmo
QUASE = 0.006                          # e até aqui não se ouve a diferença: só se separam trechos longos
CALADO = 3e-4, 3e-5                    # abaixo disto o meio e o lado estão em silêncio
LEITORES = 3                           # vídeos lidos ao mesmo tempo
MESMO = 0.7                            # a semelhança a partir da qual dois sons são um só (com falas por cima não se chega aí)
PULO = 80                              # amostras: os instantes em que uma passagem pode cair (5 ms)
PERTO_DO_CORTE = 3.5                   # segundos: até onde o corte pode ir, para um lado e para o outro
SEGUIDAS = 3.0                         # segundos: duas peças com um buraco até este tamanho entre elas são seguidas
LONGE = 0.7                            # segundos: a procura, quando se testa se o som de um lado do corte segue do outro
OUTRO_LUGAR = 20.0                     # segundos: até onde vai um corte em que o som não muda, atrás do lugar em que ele muda


_travas: dict[str, threading.Lock] = {}    # a mesma medida nunca é feita duas vezes ao mesmo tempo


class Parou(Exception):
    """Cancelado no meio."""


@dataclass(slots=True)
class Peca:
    """Um pedaço do português na linha do tempo do original (tudo em segundos)."""
    t0: float
    t1: float
    path: str
    faixa: int
    entra: float                       # que segundo do vídeo toca em t0, já na velocidade do original
    veloc: float = 1.0
    imagem: list = field(default_factory=list)       # [(segundo do episódio, quanto a imagem ali está fora de `entra`)]


@dataclass(slots=True)
class Trecho:
    """Um trecho de uma peça em que os dois sons batem sempre no mesmo lugar."""
    t0: float
    t1: float
    onde: float                        # segundos: o som do original bate com o do português tanto depois do lugar da imagem
    forca: float
    medido: float                      # segundos de som que confirmam isso
    cobre: float                       # e que parte das janelas dele confirma
    inteiro: dict = field(default_factory=dict)      # {lugar de outro trecho: o som todo saiu dele e veio para cá?}


# ------------------------------------------------------------------ as emendas de um capítulo
_travas = {}


def degraus(path, faixa=0):
    """[(segundo do vídeo, quantos segundos o som chega depois da imagem dali em diante)] de um capítulo feito de partes;
    [] se este vídeo não é um. Fica no cache. (Uma cópia com outro fps tem outros quadros-chave: vale o vídeo de onde ela saiu.)"""
    p = Path(nucleo.fonte_da_copia(path))
    st = p.stat()
    chave = hashlib.sha1(f"{p.resolve()}|{st.st_size}|{st.st_mtime}|{faixa}|degraus-2".encode()).hexdigest()[:16]
    f = nucleo.CACHE / f"{chave}.emendas"
    with _travas.setdefault(chave, threading.Lock()):
        try:
            out = [tuple(x) for x in json.loads(f.read_text())]
            os.utime(f)                                # usado agora: é o último a sair do cache
            return out
        except (OSError, ValueError):
            pass
        try:
            out = _degraus(p, faixa)
        except (av.error.FFmpegError, OSError, IndexError, ValueError, ZeroDivisionError):
            return []
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(f".{os.getpid()}.part")
            tmp.write_text(json.dumps(out))
            sistema.trocar(tmp, f)
        except OSError:
            pass
        return out


def _degraus(path, faixa):
    with av.open(str(path)) as arq:
        v, s = arq.streams.video[0], arq.streams.audio[faixa]
        if s.codec_context.name != "aac":
            return []
        hz, zero = s.rate, (arq.start_time or 0) / av.time_base
        arq.seek(int(((arq.duration or 0) / av.time_base * .5 + zero) / v.time_base), stream=v)       # (o índice só é lido aí)
        chaves = np.array([float(e.timestamp * v.time_base) - zero for e in v.index_entries if e.is_keyframe])
        onde = _quebras(chaves, float(v.average_rate or 30))
        if not onde:
            return []
        arq.seek(0)
        onde = _com_saltos(onde, chaves, _relogio(arq, s, zero), PACOTE / hz)
    passo = PACOTE / hz
    if not _comeca_mudo(path, faixa) or not _confere(path, faixa, onde, passo):
        return []
    return [(0.0, PRIMEIRO)] + [(t, PRIMEIRO + passo * n) for n, t in enumerate(onde, 1)]


def _quebras(chaves, fps):
    """Os quadros-chave que quebram o ritmo dos outros; [] se eles não têm um ritmo só."""
    if len(chaves) < 60:
        return []
    chaves = np.sort(chaves)
    q = np.rint(np.diff(chaves) * fps).astype(int)
    comum = np.bincount(q).argmax()
    fora = np.flatnonzero(q[:-1] != comum)             # (o último intervalo acaba onde o vídeo acaba)
    return [float(chaves[i + 1]) for i in fora] if len(fora) <= min(12, len(q) * .01) else []


def _relogio(arq, s, zero, limite=4.0):
    """O tempo de cada pacote de som. Num disco lento, só os do começo: o resto do arquivo custaria caro demais."""
    ts, comecou = [], time.monotonic()
    for p in arq.demux(s):
        if p.pts is not None:
            ts.append(float(p.pts * p.time_base) - zero)
        if len(ts) % 2000 == 0 and time.monotonic() - comecou > limite:
            break
    return np.array(ts)


def _com_saltos(onde, chaves, ts, passo):
    """Mais as emendas que caíram bem no ritmo dos quadros-chave (1 em 30): o relógio do som salta logo depois delas."""
    out = set(onde)
    for i in np.flatnonzero(np.abs(np.diff(ts) - passo) > .0016) + 1:
        k = chaves[chaves <= ts[i] + .002]
        if len(k) and ts[i] - k[-1] < .4 and min(abs(k[-1] - t) for t in out) > .01:
            out.add(float(k[-1]))
    return sorted(out)


def _pedaco_do_som(path, faixa, a, dura):
    fluxo = Fluxo(path, faixa, max(0, round(a * SR)))
    try:
        return np.abs(fluxo.ler(round(dura * SR))).max(0)
    finally:
        fluxo.fechar()


def _comeca_mudo(path, faixa):
    """O capítulo desses serviços abre com 5 segundos pretos, em silêncio digital, e o som entra logo depois."""
    x = _pedaco_do_som(path, faixa, 0, 5.3)
    return x[:round(5.01 * SR)].max() < 1e-5 and x.max() > 3e-4


def _confere(path, faixa, onde, passo):
    """O som de cada parte começa mesmo onde a conta diz? Entre uma parte e outra há um instante de silêncio digital."""
    certas = vistas = 0
    for n, t in enumerate(onde, 1):
        x = _pedaco_do_som(path, faixa, t - .1, .35)
        db = 20 * np.log10(x[:len(x) // 48 * 48].reshape(-1, 48).max(1) + 1e-9)          # de 1 em 1 ms
        chao = float(np.median(db[250:300]))
        meio = db[60:290]
        fundo = 60 + int(meio.argmin())
        if db[fundo] > chao - 8:                       # não se vê o silêncio nesta: não conta
            continue
        vistas += 1
        sobe = next((k for k in range(fundo, len(db) - 10) if (db[k:k + 10] > chao - 7).all()), None)
        certas += sobe is not None and -.05 <= (sobe - 100) / 1000 - (PRIMEIRO + passo * n) <= .015
    return vistas > 0 and certas >= .6 * vistas


# ------------------------------------------------------------------ comparar os dois sons
def _z(c):
    m = np.median(c)
    return (c - m) / (np.median(np.abs(c - m)) * 1.4826 + 1e-12)


@lru_cache(maxsize=8)
def _tamanho_bom(n):
    """O menor tamanho >= n que a FFT faz depressa."""
    return min(2 ** a * 3 ** b * 5 ** c for a in range(20) for b in range(4) for c in range(4) if 2 ** a * 3 ** b * 5 ** c >= n)


@lru_cache(maxsize=8)
def _hanning(n):
    return np.hanning(n).astype(np.float32)


def _curva(x, y):
    """A semelhança de x com cada posição de y, só pela fase (GCC-PHAT): a voz é outra, e o que sobra é a música."""
    n = _tamanho_bom(len(y))
    f = np.fft.rfft(y, n) * np.conj(np.fft.rfft(x * _hanning(len(x)), n))
    f /= np.abs(f) + 1e-9
    f[:int(80 * n / HZ)] = 0                           # (ronco de fundo)
    return _z(np.fft.irfft(f, n)[:len(y) - len(x) + 1])


def _pico(z):
    """(posição, com fração, e altura) do ponto mais alto."""
    k = int(z.argmax())
    f = 0.0
    if 0 < k < len(z) - 1:
        d = z[k - 1] - 2 * z[k] + z[k + 1]
        f = .5 * (z[k - 1] - z[k + 1]) / d if d < 0 else 0.0
    return k + f, float(z[k])


def _mono(fluxo, n):
    """As próximas n amostras (a 16 kHz), num canal só."""
    return _dois(fluxo, n)[0]


def _dois(fluxo, n):
    """As próximas n amostras (a 16 kHz): (o meio, o lado). O meio é o que as duas caixas tocam juntas, e o lado, o que muda de
    uma para a outra. As falas ficam no meio, tanto num episódio dublado como no original. No lado sobram a música e os efeitos."""
    x = fluxo.ler(n * 3)
    return np.stack([x[0] + x[1], x[0] - x[1]]).reshape(2, n, 3).mean(2) / 2


def _curvas(u, v):
    """A semelhança do meio com o meio, e do lado com o lado; None onde um deles está em silêncio."""
    return [_curva(x, y) if x.std() > calado and y.std() > calado else None for x, y, calado in zip(u, v, CALADO)]


def _maior(zs):
    """Das curvas que há, a mais alta em cada lugar: basta que uma delas veja."""
    zs = [z for z in zs if z is not None]
    return None if not zs else zs[0] if len(zs) == 1 else np.maximum(*zs)


@lru_cache(maxsize=1)
def _peso():
    """Quanto cada frequência conta no volume que se ouve (a curva K da norma BS.1770), em blocos de 0,4 s."""
    z = np.exp(-2j * np.pi * np.fft.rfftfreq(BLOCO, 1 / HZ) / 48000)
    agudo = ((1.53512485958697 - 2.69169618940638 * z + 1.19839281085285 * z ** 2)
             / (1 - 1.69065929318241 * z + .73248077421585 * z ** 2))
    grave = (1 - 2 * z + z ** 2) / (1 - 1.99004745483398 * z + .99007225036621 * z ** 2)
    return np.abs(agudo * grave) ** 2


def _energia(x):
    """A energia que se ouve em cada 0,4 s."""
    x = x[:len(x) // BLOCO * BLOCO].reshape(-1, BLOCO)
    p = np.abs(np.fft.rfft(x, axis=1)) ** 2 * _peso()
    return ((2 * p.sum(1) - p[:, 0] - p[:, -1]) / BLOCO ** 2).astype(np.float32)


@dataclass(slots=True)
class Leitura:
    """O que se leu de uma peça."""
    centros: np.ndarray                # segundos do episódio no meio de cada janela
    casas: np.ndarray                  # [janela, casa]: a força em cada lugar, de 0,25 em 0,25 ms
    meio: np.ndarray                   # o mesmo, só do meio dos dois sons (onde estão as falas)
    picos: np.ndarray                  # [janela, (lugar em segundos, força)]
    blocos: np.ndarray                 # [bloco, (segundo do episódio, energia do original, energia do português)]


def _ler(p, original, faixa, parar=lambda: False, de=None, a0=None, janela=JANELA, passo=PASSO, alcance=ALCANCE):
    """Compara os dois sons de uma peça em janelas; None se ela é curta demais.
    de, a0: em vez do som do episódio, a outra faixa do próprio vídeo, a partir deste segundo dele."""
    m, h = round(alcance * HZ), round(passo * HZ)
    t0, t1 = p.t0 + .05, p.t1 - .05
    n = int((t1 - t0) * HZ)
    if n < HZ:
        return None
    w = min(round(janela * HZ), n)
    ia = round(t0 * SR) if de is None else round((a0 + t0 - p.t0) * SR)
    ib = round((t0 + p.entra - p.t0 + CENTRO - alcance) * SR)
    # (onde a procura começa, com o arredondamento para a amostra: é o que volta para a conta no fim)
    real = ib / SR - (t0 + p.entra - p.t0) - (ia / SR - (t0 if de is None else a0 + t0 - p.t0))
    a = b = None
    centros, casas, meio, picos, blocos = [], [], [], [], []
    em_casas = lambda z: (np.zeros((2 * m + 1) // CASA, np.float32) if z is None                       # noqa: E731
                          else z[:len(z) // CASA * CASA].reshape(-1, CASA).max(1).astype(np.float32))
    try:
        a = Fluxo(original, faixa, ia) if de is None else Fluxo(p.path, de, ia, veloc=p.veloc)
        b = Fluxo(p.path, p.faixa, ib, veloc=p.veloc)
        x, y = np.zeros((2, 0), np.float32), _dois(b, 2 * m)     # (o que há na mão, a partir da amostra `daqui`)
        daqui, lidos, i = 0, 0, 0
        while lidos < n:
            if parar():
                raise Parou
            k = min(30 * HZ, n - lidos)
            mais_x, mais_y = _dois(a, k), _dois(b, k)
            x, y = np.concatenate([x, mais_x], 1), np.concatenate([y, mais_y], 1)
            ex, ey = _energia(mais_x[0]), _energia(y[0, lidos - daqui + m:lidos - daqui + m + k])
            q = min(len(ex), len(ey))
            blocos.append(np.stack([t0 + (lidos + BLOCO * (np.arange(q) + .5)) / HZ, ex[:q], ey[:q]], 1))
            lidos += k
            while i + w <= lidos:
                zs = _curvas(x[:, i - daqui:i - daqui + w], y[:, i - daqui:i - daqui + w + 2 * m])
                z = _maior(zs)
                centros.append(t0 + (i + w / 2) / HZ)
                casas.append(em_casas(z))
                meio.append(em_casas(zs[0]))
                onde, forca = (0.0, 0.0) if z is None else _pico(z)
                picos.append((onde / HZ + real if forca else 0.0, forca))
                if i == n - w:
                    break
                i = min(i + h, n - w)                    # (a última janela vai até o fim da peça)
            x, y, daqui = x[:, i - daqui:], y[:, i - daqui:], i
    finally:
        for f in (a, b):
            if f:
                f.fechar()
    if not centros:
        return None
    return Leitura(np.array(centros), np.array(casas), np.array(meio), np.array(picos), np.concatenate(blocos))


# ------------------------------------------------------------------ onde os dois batem, ao longo de uma peça
def _lugar_da_casa(b):
    return (b * CASA + (CASA - 1) / 2) / HZ + CENTRO - ALCANCE


def _seguir(leitura):
    """[(primeira janela, última, lugar, força)]: o caminho que mais convence, janela a janela, do começo ao fim. Mudar de
    lugar custa caro: só vale a pena se o novo convence por si. [] se nada convence."""
    c = leitura.casas
    n = len(c)
    # os lugares que valem a pena: o melhor de cada janela que se destaca, e o melhor da soma de cada tantas
    votos = {}
    for (onde, forca) in leitura.picos:
        if forca >= 7.5:
            b = min(c.shape[1] - 1, max(0, round((onde - CENTRO + ALCANCE) * HZ) // CASA))
            votos[b] = votos.get(b, 0) + forca
    for k in range(0, n, 5):
        s = c[k:k + 10]
        if len(s) > 2:
            soma = (s - s.mean(1, keepdims=True)).sum(0) / math.sqrt(len(s))
            b = int(soma.argmax())
            if soma[b] >= 8:
                votos[b] = votos.get(b, 0) + float(soma[b])
    lugares = []
    for b, _ in sorted(votos.items(), key=lambda x: -x[1]):
        if all(abs(b - q) > 4 for q in lugares):
            lugares.append(b)
    lugares = lugares[:40]
    if not lugares:
        return []
    # a força de cada lugar em cada janela (o ruído dá uns 2,5)
    e = np.stack([c[:, max(0, b - 1):b + 2].max(1) for b in lugares], 1)
    e = np.clip(e - 2.5, 0, 30)
    b = np.array(lugares, float)
    custo = np.where(np.abs(b[:, None] - b[None]) * CASA / HZ <= .004, 8.0, MUDAR)
    np.fill_diagonal(custo, 0)
    total, veio = e[0].copy(), np.zeros((n, len(lugares)), int)
    for i in range(1, n):
        q = total[None] - custo
        veio[i] = q.argmax(1)
        total = q.max(1) + e[i]
    k = int(total.argmax())
    quem = [k]
    for i in range(n - 1, 0, -1):
        k = int(veio[i][k])
        quem.append(k)
    quem = quem[::-1]
    out, i = [], 0
    while i < n:
        j = i
        while j + 1 < n and quem[j + 1] == quem[i]:
            j += 1
        bb = lugares[quem[i]]
        out.append([i, j, *_firme(leitura, i, j, bb)])
        i = j + 1
    return out


def _firme(leitura, i, j, casa):
    """(lugar, força) das janelas i a j em volta desta casa: o lugar exato vem dos picos delas."""
    perto = np.abs(leitura.picos[i:j + 1, 0] - _lugar_da_casa(casa)) < .0008
    f = leitura.picos[i:j + 1, 1] * perto
    onde = float(np.average(leitura.picos[i:j + 1, 0], weights=np.minimum(f, 50) + 1e-9)) if f.sum() > 0 else _lugar_da_casa(casa)
    s = leitura.casas[i:j + 1, max(0, casa - 1):casa + 2].max(1)
    junta = float((s - 2.0).sum() / math.sqrt(len(s)))
    return onde, max(junta, float(f.max(initial=0)))


def _trechos(p, leitura):
    """[Trecho] de uma peça, com tudo o que se destaca; quais valem é o _escolher que diz."""
    out, c = [], leitura.centros
    for i, j, onde, forca in _seguir(leitura):
        bons = sum(abs(o - onde) < .001 and f >= 7 for o, f in leitura.picos[i:j + 1])
        if forca < CERTO[min(bons, 3)]:
            continue
        out.append((i, j, Trecho(p.t0 if i == 0 else (c[i - 1] + c[i]) / 2, p.t1 if j == len(c) - 1 else (c[j] + c[j + 1]) / 2,
                                 onde, forca, bons * PASSO, bons / (j - i + 1))))
    for i, j, x in out:                                # (no meio estão as falas: se ele também bate aqui, e nada ficou para trás...)
        aqui = _no_lugar(leitura.meio[i:j + 1], x.onde)
        x.inteiro = {y.onde: bool(np.median(aqui) >= 20 and (_no_lugar(leitura.meio[i:j + 1], y.onde) >= 6).mean() <= .25)
                     for _, _, y in out if y is not x}
    return [x for *_, x in out]


def _no_lugar(casas, onde):
    """A força de cada janela neste lugar."""
    b = round((onde - CENTRO + ALCANCE) * HZ) // CASA
    return casas[:, max(0, b - 1):b + 2].max(1) if 0 <= b < casas.shape[1] else np.zeros(len(casas))


def _na_imagem(p, a, z):
    """Quanto a imagem está fora de `entra` em [a, z): a mediana do que a comparação mediu ali; None se ela mediu pouco."""
    v = [x for t, x in p.imagem if a <= t < z]
    return float(np.median(v)) if len(v) >= 3 else None


def _escolher(pecas, medidas, k):
    """[Trecho] da peça k, só com as mudanças de lugar que são de verdade. O que não é: uma música que a dublagem pôs um
    pouco fora, com as vozes e os ruídos no lugar de sempre."""
    p, tr = pecas[k], [replace(x) for x in medidas[k]]

    def vizinha(lado):
        """O lugar da peça ao lado, do mesmo vídeo, contado a partir desta: a comparação pode ter posto o corte longe demais."""
        q = pecas[k + lado] if 0 <= k + lado < len(pecas) else None
        if q is None or not medidas[k + lado] or (q.path, q.faixa) != (p.path, p.faixa):
            return None
        if abs(p.t1 - q.t0 if lado > 0 else q.t1 - p.t0) > 3:
            return None
        return medidas[k + lado][0 if lado > 0 else -1].onde + (q.entra - q.t0) - (p.entra - p.t0)

    def vale(i):
        x = tr[i]
        antes, depois = tr[i - 1] if i else None, tr[i + 1] if i + 1 < len(tr) else None
        v = max((y for y in (antes, depois) if y), key=lambda y: y.medido)
        muda = x.onde - v.onde
        if x.inteiro.get(v.onde):                        # tudo saiu do lugar, e não só a música (na imagem parada não se vê)
            return True
        for y, lado in ((antes, -1), (depois, 1)):       # é o lugar da peça ao lado, que começa antes do corte?
            if y is None and (q := vizinha(lado)) is not None and abs(q - x.onde) < .006:
                return True
        aqui, la = _na_imagem(p, x.t0, x.t1), _na_imagem(p, v.t0, v.t1)
        if aqui is not None and la is not None:          # a imagem também andou, e mais ou menos o mesmo tanto?
            anda = aqui - la
            if abs(anda) > .02 and abs(anda - muda) < abs(anda):
                return True
            if abs(muda) > .07:
                return False
        if antes and depois and abs(antes.onde - depois.onde) < .003:    # foi e voltou ao mesmo lugar
            return False
        if abs(muda) <= PERTO:
            return x.medido >= 6 or x.medido >= 4 and x.forca >= 40
        return x.medido >= 30 or x.medido >= 6 and x.cobre >= .7

    while len(tr) > 1:
        maior = max(x.medido for x in tr)
        ruins = [i for i, x in enumerate(tr) if (x.medido < maior or maior == 0) and not vale(i)]
        if not ruins:
            break
        tr.pop(min(ruins, key=lambda i: tr[i].medido))
        tr = _juntar(tr)
    tr = _juntar(tr)
    if tr:
        tr[0].t0, tr[-1].t1 = p.t0, p.t1
    return tr


def _juntar(tr):
    """Trechos seguidos que tocam no mesmo lugar são um só."""
    out = []
    for x in tr:
        d = abs(out[-1].onde - x.onde) if out else 1
        if d < IGUAL or d < QUASE and min(x.medido, out[-1].medido) < 20:
            y = out[-1]
            m = x if x.medido > y.medido else y
            out[-1] = Trecho(y.t0, x.t1, m.onde, max(x.forca, y.forca), x.medido + y.medido, max(x.cobre, y.cobre), m.inteiro)
        else:
            out.append(x)
    return out


# ------------------------------------------------------------------ a passagem: onde o som passa de um lugar para outro
@dataclass(slots=True)
class Fonte:
    """De onde sai um som: o vídeo, a faixa, a velocidade, e quantos segundos somar ao segundo do episódio."""
    path: str
    faixa: int
    veloc: float
    lugar: float

    def ler(self, a, n):
        """n amostras (a 16 kHz) do meio e do lado, a partir do segundo `a` do episódio."""
        f = Fluxo(self.path, self.faixa, round((a + self.lugar) * SR), veloc=self.veloc)
        try:
            return _dois(f, n)
        finally:
            f.fechar()

    def mesma(self, f):
        return (self.path, self.faixa, self.veloc) == (f.path, f.faixa, f.veloc)


def _fonte(p, onde):
    return Fonte(p.path, p.faixa, p.veloc, p.entra - p.t0 + onde)


def _planar(x):
    """O mesmo som com todas as frequências na mesma altura (de 100 a 7000 Hz): assim um grave não esconde o resto."""
    n = _tamanho_bom(len(x))
    f = np.fft.rfft(x, n)
    m, k, i = np.abs(f), max(3, 40 * n // HZ), np.arange(n // 2 + 1)
    s, a, z = np.concatenate([[0], np.cumsum(m)]), np.maximum(0, i - k), np.minimum(len(m), i + k + 1)
    f /= (s[z] - s[a]) / (z - a) + 1e-9
    f[(i * HZ < 100 * n) | (i * HZ > 7000 * n)] = 0
    return np.fft.irfft(f, n)[:len(x)]


def _somas(x, w):
    """A soma de x em w amostras em volta de cada instante (um a cada PULO)."""
    s, t = np.concatenate([[0], np.cumsum(x, dtype=np.float64)]), np.arange(0, len(x) + 1, PULO)
    return s[np.minimum(len(x), t + w // 2)] - s[np.maximum(0, t - w // 2)]


def _iguais(x, y, w):
    """Quanto x e y são o mesmo som em volta de cada instante: 1 se são iguais, perto de 0 se não têm nada a ver."""
    return _somas(x * y, w) / np.sqrt(_somas(x * x, w) * _somas(y * y, w) + 1e-12)


def _identicos(x, y):
    """Quanto x e y são o mesmo som, segundo a segundo. A leitura de um MKV começa com até um décimo de milésimo de erro, e uma fração
    de amostra já basta para dois agudos iguais parecerem outros: vale a melhor posição até 2 amostras em volta."""
    n = min(len(x), len(y)) // HZ * HZ
    u, v = (np.fft.rfft(s[:n].reshape(-1, HZ)) for s in (x, y))
    anda = np.exp(2j * np.pi / HZ * np.arange(HZ // 2 + 1)[:, None] * np.arange(-2, 2.01, .125))
    return ((u.conj() * v) @ anda).real.max(1) / np.sqrt((np.abs(u) ** 2).sum(1) * (np.abs(v) ** 2).sum(1) + 1e-9)


def _altura(x):
    """Quanto se ouve em cada instante: de 0 (45 dB abaixo do mais alto dali) a 1 (a 10 dB dele)."""
    db = 10 * np.log10(_somas((x ** 2).sum(0), HZ // 50) / (HZ // 50) + 1e-10)
    return np.clip((db - max(-45, np.quantile(db, .95)) + 45) / 35, 0, 1)


def _no_ponto(o, y, ate=16):
    """y no lugar exato contra o, os dois já planos: a leitura de um MKV começa com até um décimo de milésimo de erro, e isso já
    basta para dois sons iguais parecerem outros."""
    n = o.shape[1]
    c = [sum(float(np.dot(u[ate:n - ate], v[ate + k:n - ate + k])) for u, v in zip(o, y)) for k in range(-ate, ate + 1)]
    k = int(np.argmax(c)) - ate
    if not k or max(c) < 6 * np.median(np.abs(c)):
        return y
    return np.stack([np.concatenate([v[k:], np.zeros(k, v.dtype)]) if k > 0 else np.concatenate([np.zeros(-k, v.dtype), v[:k]])
                     for v in y])


@dataclass(slots=True)
class Passagem:
    """Como o som passa de um lugar para outro (em segundos do episódio): o de antes toca até `cala`, e o de depois desde `volta`.
    Quase sempre os dois são o mesmo instante. Quando o vídeo repete um pedaço, pode haver um silêncio no meio (veja _passar)."""
    corte: float
    cala: float
    volta: float
    defeito: float


def _passar(original, faixa, de, para, lo, hi, c0, c1, quadro=0.0):
    """Onde o som passa melhor da Fonte `de` para a Fonte `para`, entre lo e hi: (a melhor Passagem, a melhor com o corte onde ele
    está, quanto do que o original toca de c0 a c1 seria mesmo ouvido). De c0 a c1 é o corte da imagem, ou o buraco dele. quadro:
    os cortes só caem em múltiplos deste tanto de segundos.

    Para cada saída se conta o defeito, em segundos de som que incomoda:
      pior     o que se ouve do som que bate menos com o do original, enquanto o outro bateria mais; e o que se ouve onde o
               original está quieto
      dobra    num salto para trás dentro do mesmo vídeo, o que se ouve duas vezes. Uma batida que se repete incomoda mais do que
               uma nota comprida. Num salto para a frente, o que se perde. Num silêncio, nem uma coisa nem outra
      estalo   a altura do som bem na passagem, se os dois não são o mesmo som ali
      longe    a distância do corte da imagem, que pesa mais onde só há falas: a boca dos atores está na imagem
      pausa    o que se ouve no original enquanto o português cala, e a altura do som que o silêncio interrompe
    É o que a pessoa faz à mão: entre o fim de uma música e o começo da outra, o corte vai para o silêncio do meio. E o restinho da
    primeira que tocaria de novo depois dele não toca: só se cala o que já se ouviu, então nenhuma fala se perde."""
    nada = Passagem((lo + hi) / 2, (lo + hi) / 2, (lo + hi) / 2, 0.0)
    n, dt = int((hi - lo) * HZ), PULO / HZ
    if n < HZ // 2:
        return nada, nada, 0.0
    o, a, b = Fonte(original, faixa, 1.0, 0.0).ler(lo, n), de.ler(lo, n), para.ler(lo, n)
    po, pa, pb = (np.stack([_planar(y) for y in x]) for x in (o, a, b))
    pa, pb = _no_ponto(po, pa), _no_ponto(po, pb)
    ia, ib = ([_iguais(u, v, HZ // 10) for u, v in zip(po, x)] for x in (pa, pb))
    muito = [max(.25, float(np.quantile(np.maximum(u, v), .8))) for u, v in zip(ia, ib)]       # (quanto dá aqui quando é o mesmo)
    bate_a, bate_b = (np.maximum(*(np.clip((u / m - .25) / .6, 0, 1) for u, m in zip(x, muito))) for x in (ia, ib))
    wo, wa, wb = _altura(o), _altura(a), _altura(b)
    w, liso = np.maximum(wo, np.maximum(wa, wb)), lambda x: np.convolve(x, np.ones(5) / 5, "same")
    soma = lambda x: np.concatenate([[0], np.cumsum(x)]) * dt                                         # noqa: E731
    # tudo em somas corridas: o que se junta desde lo até cada instante
    de_a, de_b = (soma(w * np.maximum(0, y - x) + np.maximum(0, v - wo - .1) * (1 - x))
                  for x, y, v in ((bate_a, bate_b, wa), (bate_b, bate_a, wb)))
    de_b, pausa = de_b[-1] - de_b, soma(wo * (.4 + .6 * np.maximum(bate_a, bate_b)))
    sobe = np.maximum(0, wa - np.concatenate([np.full(8, wa[0]), wa[:-8]]) - .15)                     # (as batidas: o que cresce em 40 ms)
    salto = para.lugar - de.lugar if de.mesma(para) and abs(para.lugar - de.lugar) <= .6 else 0.0
    r, dobra = round(abs(salto) / dt), soma(wa ** 1.5 + (.15 / .04 * sobe if salto < 0 else 0))
    crus = _somas((a * b).sum(0), HZ // 25) / np.sqrt(_somas((a * a).sum(0), HZ // 25) * _somas((b * b).sum(0), HZ // 25) + 1e-12)
    estalo = .04 * liso(np.maximum(wa, wb)) * (1 - np.clip(crus, 0, 1))
    anda, t = soma(.03 + .1 * np.maximum(wa, wb) * (np.maximum(bate_a, bate_b) < .3))[:-1], np.arange(len(w)) * dt
    longe = np.maximum(0, np.maximum(anda - np.interp(c1 - lo, t, anda), np.interp(c0 - lo, t, anda) - anda))
    la, lb, fim = .1 * liso(wa), .1 * liso(wb), len(w) - 1

    def conta(i, j):
        """O defeito com o de antes até o instante i e o de depois desde o j."""
        if salto > 0:
            d = dobra[np.minimum(fim, i + r)] - dobra[i]
        else:
            d = np.maximum(0, dobra[i] - dobra[np.clip(j - r, 0, i)])
        return de_a[i] + de_b[j] + d + np.where(i == j, estalo[i], pausa[j] - pausa[i] + la[i] + lb[j] + .01)

    folga, c = min(20, fim // 4), (c0 - lo) / dt                                                       # (nas pontas não se mede bem)
    q = quadro / dt or 1.0                             # de quanto em quanto há um lugar para o corte, e o primeiro deles
    zero = -(lo / dt % q) if quadro else 0.0

    def melhor(solta):
        """A melhor Passagem: com o corte em qualquer lugar, ou só onde ele está."""
        i = np.arange(folga, fim - folga + 1)
        if solta:                                      # sem silêncio: o som muda bem no corte
            k = zero + q * np.arange(math.ceil((folga - zero) / q), math.floor((fim - folga - zero) / q) + 1)
        else:
            k = np.array([min(max(c, 0), fim)])
        um = np.floor(k + .5).astype(int)
        quais = [(um, um, k)]
        if salto < 0 and r >= 3:                       # com um silêncio: o corte cai no meio dele, o mais perto possível de onde está
            i, j = (x.ravel() for x in np.meshgrid(i, np.arange(3, r + 1)))
            j = i + j
            k = zero + q * np.clip(round((c - zero) / q), np.ceil((i - zero) / q), np.floor((j - zero) / q)) if solta else c + 0.0 * i
            serve = (i <= k) & (k <= j) & (j <= fim)
            quais.append((i[serve], j[serve], k[serve]))
        i, j, k = (np.concatenate(x) for x in zip(*quais))
        if not len(k):
            return Passagem(c0, c0, c0, 0.0)
        d = conta(i, j) + (longe[np.floor(k + .5).astype(int)] if solta else 0)
        m = int(d.argmin())
        corte = lo + float(k[m]) * dt if solta else c0
        return Passagem(corte, *((corte, corte) if i[m] == j[m] else (lo + int(i[m]) * dt, lo + int(j[m]) * dt)), float(d[m]))
    solta, presa = melhor(True), melhor(False)
    dentro = (lo + t >= c0) & (lo + t < c1)
    prova = np.where(lo + t < solta.corte, bate_a, bate_b)[dentro]
    return solta, presa, float(np.average(prova, weights=wo[dentro] + 1e-9)) if len(prova) else 0.0


def _continua(pecas, trechos, k, lado, original, faixa):
    """O som da peça k segue, sem parar, para dentro da peça ao lado (lado: 1 = a de depois, -1 = a de antes)? Nos créditos a imagem
    fica parada: a comparação põe a cena em qualquer lugar parecido dela, e a música, que não para no corte, é que diz o certo. Só
    vale se os dois sons forem o mesmo, amostra por amostra: com falas por cima, quem manda é a imagem.
    Devolve os trechos novos da peça ao lado; None se não é o caso."""
    p, q = pecas[k], pecas[k + lado]
    dela = trechos[k + lado] or [Trecho(q.t0, q.t1, 0.0, 0.0, 0.0, 0.0)]         # (se nada bateu nela: o lugar da imagem)
    if not trechos[k] or not _seguidas(p, q) or (p.path, p.faixa, p.veloc) != (q.path, q.faixa, q.veloc):
        return None
    antes = _fonte(p, trechos[k][-1 if lado > 0 else 0].onde)
    dura = min(8.0, q.t1 - q.t0)
    if dura < 5:
        return None
    a, n = q.t0 if lado > 0 else q.t1 - dura, int(dura * HZ)
    som = Fonte(original, faixa, 1.0, 0.0)
    o, y = som.ler(a, n), replace(antes, lugar=antes.lugar - LONGE).ler(a, n + 2 * round(LONGE * HZ))
    z = _maior(_curvas(o, y))
    if z is None:
        return None
    onde, forca = _pico(z)
    aqui = replace(antes, lugar=antes.lugar - LONGE + onde / HZ)
    base = q.entra - q.t0
    if forca < 30 or min(abs(aqui.lugar - base - x.onde) for x in dela) < .004:
        return None

    def igual(fonte, a, n):
        """Quanto o meio dos dois é o mesmo som, segundo a segundo, indo do corte para longe."""
        return _identicos(som.ler(a, n)[0], fonte.ler(a, n)[0])[::lado]
    perto = dela[0 if lado > 0 else -1]
    ia, ib = igual(aqui, a, n), igual(_fonte(q, perto.onde), a, n)
    if (ia >= MESMO).mean() < .5 or np.median(ia) - np.median(ib) < .3:       # (uma vinheta pode cobrir o começo dela)
        return None
    # até onde ele segue, e desde onde o da própria peça já bate
    dura = min(60.0, q.t1 - q.t0)
    a, n = q.t0 if lado > 0 else q.t1 - dura, int(dura * HZ)
    ia = igual(aqui, a, n)
    ate = next((i for i in range(len(ia)) if (ia[i:i + 3] < .5).all()), len(ia))
    dele = np.zeros(len(ia))
    for x in dela:
        ib = igual(_fonte(q, x.onde), a, n)
        s = np.arange(len(ib)) + .5
        s = a + s if lado > 0 else a + n / HZ - s
        dele = np.where((s >= x.t0) & (s < x.t1), ib, dele)
    desde = next((i for i in range(1, len(dele) - 1) if (dele[i:i + 2] >= MESMO).all()), ate)
    if ate < len(ia) and not trechos[k + lado]:          # (do resto dela não se saberia nada)
        return None
    if ate >= len(ia) and desde >= ate:                  # é o som desta peça inteira
        t, x = (q.t1 if lado > 0 else q.t0), None
    else:
        i, j = max(0, min(desde, ate) - 1), min(len(ia), max(desde, ate) + 1)
        i, j = (a + i, a + j) if lado > 0 else (a + n / HZ - j, a + n / HZ - i)
        x = next((x for x in dela if x.t0 <= (i + j) / 2 < x.t1), perto)
        x = max((y for y in dela if y.t0 < j and y.t1 > i), key=lambda y: min(j, y.t1) - max(i, y.t0), default=x)
        i, j = max(i, x.t0) if lado > 0 else i, min(j, x.t1) if lado < 0 else j
        par = (aqui, _fonte(q, x.onde))[::lado]
        t = _passar(original, faixa, *par, i, j, (i + j) / 2, (i + j) / 2)[0].corte
    novo = Trecho(*((q.t0, t) if lado > 0 else (t, q.t1)), aqui.lugar - base, forca, float(ate), 1.0)
    if x is None:
        return [novo]
    if lado > 0:
        return [novo, *(replace(y, t0=max(t, y.t0)) for y in dela if y.t1 > t + .5)]
    return [*(replace(y, t1=min(t, y.t1)) for y in dela if y.t0 < t - .5), novo]


def _seguidas(p, q):
    """A de depois começa onde a de antes acaba, ou logo adiante?"""
    a, b = (p, q) if p.t0 <= q.t0 else (q, p)
    return -.01 <= b.t0 - a.t1 <= SEGUIDAS


def _no_corte(pecas, trechos, k, original, faixa, quadro):
    """A passagem da peça k para a seguinte: (a melhor, a melhor com o corte onde ele está, prova), como no _passar; None se as duas
    não se encostam, ou se o som segue sem mudar."""
    p, q = pecas[k], pecas[k + 1]
    if not trechos[k] or not trechos[k + 1] or not _seguidas(p, q):
        return None
    x, y = trechos[k][-1], trechos[k + 1][0]
    de, para = _fonte(p, x.onde), _fonte(q, y.onde)
    if de.mesma(para) and abs(de.lugar - para.lugar) < QUASE and q.t0 - p.t1 < .01:
        return None
    lo, hi = max(x.t0, p.t1 - PERTO_DO_CORTE), min(y.t1, q.t0 + PERTO_DO_CORTE)
    return _passar(original, faixa, de, para, lo, hi, p.t1, q.t0, quadro)


def _a_toa(pecas, trechos, k, original, faixa, quadro):
    """O som não muda no corte entre a peça k e a seguinte, e sim um pouco antes ou depois dele? A Passagem de lá; None se não é o caso.
    Uma abertura costuma entrar um ou dois quadros fora, e o que vem depois dela, mais um ou dois. Para a imagem as posições vizinhas
    servem, e a comparação põe um corte só, em qualquer ponto do meio: ele cai em cima da música. O lugar dele é onde ela começa ou
    acaba. Entre os dois vale o mais perto, se a imagem do português não fica mais de 2 quadros pior no caminho."""
    p, q = pecas[k], pecas[k + 1]
    if not trechos[k] or not trechos[k + 1] or abs(q.t0 - p.t1) > .01 or (p.path, p.faixa, p.veloc) != (q.path, q.faixa, q.veloc):
        return None
    if abs(_fonte(p, trechos[k][-1].onde).lugar - _fonte(q, trechos[k + 1][0].onde).lugar) >= QUASE:
        return None
    entre, vale = (p.entra - p.t0) - (q.entra - q.t0), []          # (quanto a posição de uma está adiante da da outra)
    for dona, dois, muda in ((p, trechos[k][-2:], entre), (q, trechos[k + 1][:2], -entre)):
        if len(dois) < 2 or abs(dois[1].onde - dois[0].onde) < PERTO or abs(dois[1].t0 - p.t1) > OUTRO_LUGAR:
            continue
        t = dois[1].t0
        pior = [abs(x + muda) - abs(x) for s, x in dona.imagem if min(t, p.t1) <= s < max(t, p.t1)]      # (ali aparece a outra)
        if pior and np.mean(pior) <= 2.5 * (quadro or .04):
            vale.append((abs(t - p.t1), dona, *dois))
    if not vale:
        return None
    _, dona, a, b = min(vale, key=lambda x: x[0])
    lo, hi = max(a.t0, b.t0 - PERTO_DO_CORTE), min(b.t1, b.t0 + PERTO_DO_CORTE)
    return _passar(original, faixa, _fonte(dona, a.onde), _fonte(dona, b.onde), lo, hi, b.t0, b.t0, quadro)[0]


def _medir(p, original, faixa, parar):
    """([Trecho], blocos de volume) de uma peça."""
    leitura = _ler(p, original, faixa, parar)
    return ([], np.zeros((0, 3))) if leitura is None else (_trechos(p, leitura), leitura.blocos)


def _so_o_original(original, faixa, a, z, parar):
    """O volume do original num lugar sem português (é ali que ele vai tocar): blocos como os da Leitura, com -1 no outro."""
    fluxo, out = Fluxo(original, faixa, round(a * SR)), []
    try:
        for t in np.arange(a, z, 30.0):
            if parar():
                raise Parou
            e = _energia(_mono(fluxo, int(min(30.0, z - t) * HZ)))
            out.append(np.stack([t + BLOCO * (np.arange(len(e)) + .5) / HZ, e, np.full(len(e), -1.0)], 1))
    finally:
        fluxo.fechar()
    return np.concatenate(out)


def _medir_dentro(p, parar, volta=30.0):
    """O lugar em que o português bate com a outra faixa de som do próprio vídeo, em volta desta peça; None se não dá para
    saber. É para os episódios prontos, que levam as duas."""
    try:
        with av.open(p.path) as arq:
            outra = next((k for k in range(len(arq.streams.audio)) if k != p.faixa), None)
            fim = (arq.duration or 0) / av.time_base / p.veloc
    except (av.error.FFmpegError, OSError):
        return None
    if outra is None:
        return None
    a, z = max(1.0, p.entra - volta), min(fim - 1.0, p.entra + (p.t1 - p.t0) + volta)
    leitura = _ler(Peca(a, z, p.path, p.faixa, a, p.veloc), None, 0, parar, de=outra, a0=a) if z - a > 2 else None
    if leitura is None:
        return None
    m0, m1 = p.entra, p.entra + (p.t1 - p.t0)
    boas = sorted((max(0.0, m0 - t, t - m1), onde, f) for t, (onde, f) in zip(leitura.centros, leitura.picos) if f >= 8)
    for k, (longe, onde, f) in enumerate(boas):        # a mais perto que outra confirma (ou que se basta)
        if f >= 16 or any(abs(o - onde) < .0015 for i, (_, o, _) in enumerate(boas[:k + 4]) if i != k):
            return Trecho(p.t0, p.t1, onde, f, 0.0, 0.0)
    return None


# ------------------------------------------------------------------ decidir
def _mediana(valores, pesos):
    """A mediana, contando cada valor pelo peso dele."""
    v, p = np.asarray(valores, float), np.asarray(pesos, float)
    o = v.argsort()
    c = np.cumsum(p[o])
    return float(v[o][np.searchsorted(c, c[-1] / 2)])


def _moda(valores, pesos, perto=.006):
    """O valor em volta do qual há mais peso, e que parte do peso está ali."""
    v, p = np.asarray(valores, float), np.asarray(pesos, float)
    juntos = [(p[np.abs(v - x) <= perto].sum(), -abs(x), x) for x in v]
    peso, _, x = max(juntos)
    q = np.abs(v - x) <= perto
    return _mediana(v[q], p[q]), float(peso / p.sum())


def no_degrau(lista, t, falta=0.0):
    """O valor que vale em t numa lista [(começo, valor)]."""
    i = bisect.bisect_right([x[0] for x in lista], t) - 1
    return lista[max(0, i)][1] if lista else falta


def analisar(original, faixa, dur, pecas, progresso=lambda f: None, parar=lambda: False, calma=False, quadro=0.0):
    """Tudo o que a montagem precisa saber do som destas peças (uma Peca por pedaço, na ordem do episódio):

      pecas      por peça: [[começo, fim, atraso do som em segundos, de onde ele veio (veja no alto)]]
      original   [[segundo do episódio, quanto o som do original está adiantado contra a imagem dele dali em diante]]
      niveis     [o volume do original, o do português] (veja _niveis)
      passagens  uma por mudança de lugar (veja _passar): [a peça de antes, a de depois (a mesma, se é no meio dela); onde uma acaba,
                 onde a outra começa; com o corte aí mesmo, até onde a de antes toca e desde onde a de depois se ouve; onde o corte
                 fica melhor, e as mesmas duas coisas com ele lá; o defeito com o corte aí mesmo (-1 num buraco, -2 se o som não
                 muda nele, e sim no outro lugar) e no melhor lugar;
                 prova: quanto do que o original toca no buraco entre as duas o português também tocaria]

    quadro: quantos segundos dura um quadro do original, porque os cortes só caem entre dois. Fica no cache. calma: sem pressa,
    para não atrapalhar o que estiver tocando."""
    chave = _chave(original, faixa, dur, pecas, quadro)
    arq, trava = nucleo.CACHE / f"{chave}.encaixe", _travas.setdefault(chave, threading.Lock())
    while not trava.acquire(timeout=.1):               # (o programa já está medindo isto: é só esperar)
        if parar():
            raise Parou
    try:
        try:
            out = json.loads(arq.read_text())
            os.utime(arq)                              # usado agora: é o último a sair do cache
            return out
        except (OSError, ValueError):
            pass
        out = _analisar(original, faixa, dur, pecas, progresso, parar, calma, quadro)
        try:
            arq.parent.mkdir(parents=True, exist_ok=True)
            tmp = arq.with_suffix(f".{os.getpid()}.part")
            tmp.write_text(json.dumps(out))
            sistema.trocar(tmp, arq)
        except OSError:
            pass
        return out
    finally:
        trava.release()


def _chave(original, faixa, dur, pecas, quadro):
    def ficha(path):
        st = Path(path).stat()
        return str(Path(path).resolve()), st.st_size, st.st_mtime
    arqs = {x: ficha(x) for x in {original, *(p.path for p in pecas)}}
    tudo = [CONTAS, arqs[original], faixa, round(dur, 3), round(quadro, 6),
            [(arqs[p.path], p.faixa, round(p.t0, 4), round(p.t1, 4), round(p.entra, 4), p.veloc,
              [(round(t, 2), round(x, 4)) for t, x in p.imagem]) for p in pecas]]
    return hashlib.sha1(json.dumps(tudo).encode()).hexdigest()[:16]


def _analisar(original, faixa, dur, pecas, progresso, parar, calma, quadro):
    nomes = sorted({(p.path, p.faixa) for p in pecas})
    vazios, fim = [], 0.0
    for a, z in sorted((p.t0, p.t1) for p in pecas) + [(dur, dur)]:
        if a - fim >= .8:
            vazios.append((fim, a))
        fim = max(fim, z)
    total, feito, trava = sum(p.t1 - p.t0 for p in pecas) + 1e-6, 0.0, threading.Lock()

    def ler(k):
        nonlocal feito
        if parar():
            raise Parou
        out = _medir(pecas[k], original, faixa, parar)
        with trava:
            feito += pecas[k].t1 - pecas[k].t0
            progresso(.1 + .8 * feito / total)
        return out

    with ThreadPoolExecutor(LEITORES, initializer=sem_pressa if calma else None) as ex:
        escadas = dict(zip(nomes, ex.map(lambda x: degraus(*x), nomes)))
        progresso(.1)
        # (as compridas primeiro: a última a acabar não fica lendo sozinha)
        ordem = sorted(range(len(pecas)), key=lambda k: pecas[k].t0 - pecas[k].t1)
        sozinho = ex.map(lambda v: _so_o_original(original, faixa, *v, parar), vazios)
        lidas = dict(zip(ordem, ex.map(ler, ordem)))
        blocos = np.concatenate([np.zeros((0, 3)), *(lidas[k][1] for k in range(len(pecas))), *sozinho])
        medidas = {k: lidas[k][0] for k in range(len(pecas))}
        trechos = {k: _escolher(pecas, medidas, k) for k in medidas}
        _continuar(pecas, trechos, [k for k, p in enumerate(pecas) if not escadas.get((p.path, p.faixa))], original, faixa, ex, parar)
        progresso(.93)
        mudam = [(k, i) for k, tr in trechos.items() for i in range(1, len(tr))]

        def onde_muda(x):
            k, i = x
            a, b = trechos[k][i - 1:i + 1]
            c = (a.t1 + b.t0) / 2
            return _passar(original, faixa, _fonte(pecas[k], a.onde), _fonte(pecas[k], b.onde),
                           max(a.t0, c - 5), min(b.t1, c + 5), c, c)[0]
        passagens = []
        for (k, i), x in zip(mudam, ex.map(onde_muda, mudam)):
            trechos[k][i - 1].t1 = trechos[k][i].t0 = x.corte
            passagens.append([k, k, x.corte, x.corte, x.cala, x.volta, x.corte, x.cala, x.volta, x.defeito, x.defeito, 1.0])
        for k, x in enumerate(ex.map(lambda k: _no_corte(pecas, trechos, k, original, faixa, quadro), range(len(pecas) - 1))):
            if x:
                (solta, presa, prova), a, z = x, pecas[k].t1, pecas[k + 1].t0
                presa = presa if z - a < .01 else Passagem(a, a, z, -1.0)      # (com um buraco no meio não há o que comparar)
                passagens.append([k, k + 1, a, z, presa.cala, presa.volta, solta.corte, solta.cala, solta.volta,
                                  presa.defeito, solta.defeito, prova])
        for k, x in enumerate(ex.map(lambda k: _a_toa(pecas, trechos, k, original, faixa, quadro), range(len(pecas) - 1))):
            if x:
                a = pecas[k].t1
                passagens.append([k, k + 1, a, a, a, a, x.corte, x.cala, x.volta, -2.0, x.defeito, 1.0])
        sem = [k for k in ordem if not trechos[k] and not escadas.get((pecas[k].path, pecas[k].faixa))]
        dentro = dict(zip(sem, ex.map(lambda k: _medir_dentro(pecas[k], parar), sem)))
    progresso(1.0)
    out = decidir(pecas, trechos, escadas, dentro, blocos, dur)
    # (num capítulo feito de partes, quem diz onde o som muda no meio de uma peça são as emendas dele)
    partes = {k for k, x in enumerate(out["pecas"]) if x[0][3] == "emenda"}
    out["passagens"] = [[k, j, *(round(float(x), 5) for x in xs)] for k, j, *xs in passagens
                        if not (k == j or xs[7] == -2.0) or not partes & {k, j}]
    return out


def _continuar(pecas, trechos, quais, original, faixa, ex, parar):
    """Troca os trechos das peças em que o som é a continuação do da peça ao lado (veja _continua)."""
    fila, feitas = [(k, lado) for lado in (1, -1) for k in quais if k + lado in quais], set()
    while fila:
        if parar():
            raise Parou
        novos = list(ex.map(lambda x: _continua(pecas, trechos, *x, original, faixa), fila))
        proxima = []
        for (k, lado), tr in zip(fila, novos):
            if tr and k + lado not in feitas:
                trechos[k + lado] = tr
                feitas.add(k + lado)
                if k + 2 * lado in quais:                # (e será que ele segue também na outra?)
                    proxima.append((k + lado, lado))
        fila = proxima


def decidir(pecas, trechos, escadas, dentro, blocos, dur):
    certo = {k: _na_peca(p, escada) for k, p in enumerate(pecas) if (escada := escadas.get((p.path, p.faixa)))}
    atraso = lambda k, x: no_degrau([(a, d) for a, _, d, _ in certo[k]], (x.t0 + x.t1) / 2)            # noqa: E731
    if not _explica([(x.onde, atraso(k, x), x.medido) for k in certo for x in trechos[k]]):
        certo = {}
    # quanto o som do original está adiantado contra a própria imagem: o que sobra onde o atraso do português é sabido
    sobras = [(x.onde - atraso(k, x), x.t1 - x.t0) for k in certo for x in trechos[k] if abs(x.onde - atraso(k, x)) < .17]
    normal = _moda(*zip(*sobras), .010)[0] if sobras else 0.0

    out = dict(certo)                                  # {peça: [[começo, fim, atraso, "emenda"]]} das que têm emenda; e as outras:
    for nome in {(p.path, p.faixa) for k, p in enumerate(pecas) if k not in certo}:
        dele = [k for k, p in enumerate(pecas) if (p.path, p.faixa) == nome]
        med = [(x.onde - normal, min(60, x.medido)) for k in dele for x in trechos[k] if abs(x.onde) < .5]
        comum = _mediana(*zip(*med)) if med else None
        for k in dele:
            p, tr = pecas[k], trechos[k]
            if not tr and dentro.get(k):
                tr = [dentro[k]]
                out[k] = [[p.t0, p.t1, tr[0].onde - normal, "dentro"]]
            elif tr:
                out[k] = [[x.t0, x.t1, x.onde - normal, "musica"] for x in tr]
            else:
                out[k] = [[p.t0, p.t1, comum or 0.0, "nada" if comum is None else "video"]]

    # o original, por trecho do episódio: a distância que ficou entre a música dele e a do português no lugar novo
    linha = sorted((x.t0, x.t1, x.onde - no_degrau([(a, d) for a, _, d, _ in out[k]], (x.t0 + x.t1) / 2))
                   for k in out for x in trechos[k])
    linha = [x for x in linha if abs(x[2]) < .17]
    certos = [[[round(float(a), 4), round(float(z), 4), round(float(d), 5), q] for a, z, d, q in out[k]] for k in range(len(pecas))]
    return dict(pecas=certos, original=_trechos_do_original(linha, normal), niveis=_niveis(blocos, dur))


def _na_peca(p, escada):
    """[[começo, fim, atraso, "emenda"]] de uma peça de um capítulo feito de partes. Se uma emenda dele cai no meio da peça, o som
    muda ali, dentro do instante de silêncio que toda emenda tem."""
    t = [p.t0 + s / p.veloc - p.entra - (.011 if i else 0) for i, (s, _) in enumerate(escada)] + [math.inf]
    return [[max(p.t0, a), min(p.t1, z), d / p.veloc, "emenda"] for a, z, (_, d) in zip(t, t[1:], escada)
            if min(p.t1, z) - max(p.t0, a) > .02] or [[p.t0, p.t1, escada[0][1] / p.veloc, "emenda"]]


def _explica(medidos):
    """[(lugar da música, atraso que a emenda dá, segundos medidos)]: descontadas as emendas, a música fica mais no lugar do que
    sem descontar? Se não, elas não eram o que pareciam."""
    v = np.array([x for x in medidos if x[2] >= 6 and abs(x[0]) < .5])
    if len(v) < 5:
        return True
    fora = [np.average(np.abs(q - _mediana(q, v[:, 2])), weights=v[:, 2]) for q in (v[:, 0], v[:, 0] - v[:, 1])]
    return fora[1] <= fora[0] + .002


def _trechos_do_original(linha, normal):
    """Os trechos com valores iguais viram um. No que não foi medido vale o do vizinho mais perto."""
    if not linha:
        return [[0.0, round(float(normal), 5)]]
    grupos = []
    for a, z, x in linha:
        if grupos and abs(grupos[-1][2] / grupos[-1][3] - x) < IGUAL:
            g = grupos[-1]
            grupos[-1] = [g[0], z, g[2] + x * (z - a), g[3] + (z - a)]
        else:
            grupos.append([a, z, x * (z - a), z - a])
    desde = [0.0, *((g[1] + h[0]) / 2 for g, h in zip(grupos, grupos[1:]))]
    return [[round(float(t), 3), round(float(g[2] / g[3]), 5)] for t, g in zip(desde, grupos)]


def _niveis(blocos, dur):
    """[o volume do original, o do português] em cada NIVEL segundos do episódio, em décimos de dB; MUDO onde não há som."""
    n = math.ceil(dur / NIVEL) + 1
    out = []
    for c in (1, 2):
        b = blocos[blocos[:, c] >= 0]
        k = np.clip((b[:, 0] / NIVEL).astype(int), 0, n - 1)
        e = np.bincount(k, b[:, c], n) / np.maximum(1, np.bincount(k, minlength=n))
        out.append([int(x) for x in np.where(e > 1e-9, np.rint(100 * np.log10(np.maximum(e, 1e-9))), MUDO)])
    return out
