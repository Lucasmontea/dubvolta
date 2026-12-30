"""
clipes — do resultado da comparação para a montagem: em que frame do episódio cada pedaço em português entra, e em que ponto do
arquivo dele o som começa. E a legenda em português nos mesmos lugares.

Um clipe por trecho contínuo: só há corte onde o conteúdo muda mesmo (cena cortada, trecho a mais). Com vários vídeos em
português, cada clipe aponta para o arquivo dele.
"""
from __future__ import annotations

import json
import math
import re
from fractions import Fraction

import numpy as np

import arrastar
import legenda
import novela_sync
import sequencia
from novela_sync import ritmo_dos_frames
from sistema import subprocess


# ------------------------------------------------------------------ mídia
def midia(path):
    """O fps exato do vídeo, e quantos segundos ele tem."""
    d = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                   "stream=codec_type,r_frame_rate,avg_frame_rate:format=duration,format_name", "-of", "json", str(path)],
                                  capture_output=True, text=True, check=True).stdout)
    v = next((s for s in d["streams"] if s["codec_type"] == "video"), {})
    fps, expr = ritmo_dos_frames(path, d, v)
    return dict(rate=ritmo(dict(fps=fps, fps_expr=expr)), dur=float(d["format"]["duration"]))


def ritmo(info):
    """O fps exato. Um MKV arredonda os tempos, e o ffprobe devolve 27003/901 onde o certo é 30000/1001."""
    perto = min(novela_sync.RITMOS, key=lambda r: abs(float(r) / info["fps"] - 1))
    return perto if abs(float(perto) / info["fps"] - 1) < 1e-5 else Fraction(info["fps_expr"])


def faixa(path) -> int:
    """Qual das faixas de som é a do português (a primeira, se nenhuma diz)."""
    d = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index:stream_tags=language,title",
                                   "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout)

    def e_portugues(som):
        tags = som.get("tags", {})
        return (re.split(r"[-_]", tags.get("language", "").lower())[0] in arrastar.PORTUGUES
                or bool(arrastar.NOME_PT.search(tags.get("title", ""))))
    return next((k for k, som in enumerate(d.get("streams", ())) if e_portugues(som)), 0)


# ------------------------------------------------------------------ pedaços
def offset_fn(seg, smooth=False, slope=None):
    """Offset (tB - tA) em função de tA dentro do trecho: mapa medido ponto a
    ponto quando existe; senão a reta do trecho. smooth=True tira o ruído de
    medição (mediana móvel de 5 pontos, ~1 min) — só sobra deriva de verdade.
    Antes do primeiro e depois do último ponto medido o offset segue a
    inclinação `slope` (velocidade - 1; padrão: a do trecho) — não fica
    parado, senão com velocidade diferente de 1 o fim do trecho sai errado."""
    m = seg.get("map") or []
    k = (seg["v"] - 1 if abs(seg.get("v", 1.0) - 1) < 0.1 else 0.0) if slope is None else slope
    if len(m) >= 2:
        ts = np.array([p[0] for p in m])
        os_ = np.array([p[1] for p in m])
        if smooth and len(os_) >= 5:                 # sem a inclinação, senão as pontas entortam
            dt_ = os_ - k * ts
            os_ = np.array([np.median(dt_[max(0, i - 2):i + 3]) for i in range(len(dt_))]) + k * ts

        def f(t):
            if t < ts[0]:
                return float(os_[0] + k * (t - ts[0]))
            if t > ts[-1]:
                return float(os_[-1] + k * (t - ts[-1]))
            return float(np.interp(t, ts, os_))
        return f
    if len(m) == 1:
        return lambda t, t1=m[0][0], o=m[0][1]: o + k * (t - t1)
    v, c = seg["v"], seg["c"]
    return lambda t: (v - 1) * t + c


def global_speed(segments, engine_v=1.0, min_dev=5e-4):
    """Velocidade do português em relação ao original (1.0 = mesma velocidade).
    Medida nos mapas ponto a ponto: inclinação robusta (mediana das inclinações
    entre pontos a >= 60 s) de cada trecho com >= 2 min, mediana ponderada pela
    duração. Uma diferença menor que `min_dev` (0,05% = 1,8 s por hora) é ruído
    de medição e vira 1.0. NUNCA se usa a inclinação de um trecho curto: em
    poucos segundos, 1 frame de erro de medição já parece "velocidade"."""
    sl, wt = [], []
    for s in segments:
        m = s.get("map") or []
        if len(m) < 3 or s.get("weak") or m[-1][0] - m[0][0] < 120:
            continue
        t = np.array([p[0] for p in m], float)
        o = np.array([p[1] for p in m], float)
        i, j = np.triu_indices(len(t), 1)
        dt = t[j] - t[i]
        ok = dt >= 60
        if ok.sum() >= 3:
            sl.append(float(np.median((o[j] - o[i])[ok] / dt[ok])))
            wt.append(float(t[-1] - t[0]))
    if sl:
        order = np.argsort(sl)
        cw = np.cumsum(np.array(wt)[order])
        slope = float(np.array(sl)[order][np.searchsorted(cw, cw[-1] / 2)])
    else:
        slope = float(engine_v) - 1.0
    return 1.0 if abs(slope) < min_dev else 1.0 + slope


def planejar(segments, speed=1.0):
    """UM clipe do português por trecho contínuo, posicionado pelo valor CENTRAL da sincronia do trecho (o que deixa o erro o
    menor possível sem cortar). speed: a velocidade GLOBAL (global_speed), igual para todos: o português de cada clipe é
    previsto como b(t) = b0 + (t - a0) * speed."""
    clips = []
    for s in segments:
        a0, a1 = s["a0"], s["a1"]
        if s.get("pos") is None:
            off = offset_fn(s, smooth=True, slope=speed - 1)
            grid = np.arange(a0, max(a1, a0 + 0.25), 0.25)
            ref = float(np.median(np.array([off(t) for t in grid]) - (speed - 1) * (grid - a0)))
        else:                                        # a comparação rápida já diz a posição do clipe, no frame exato
            ref = float(s["pos"])
        clips.append(dict(a0=a0, a1=a1, b0=a0 + ref, speed=speed))
    return clips


def posicoes(parts, clipes, Bs, ra, rb):
    """Onde cada clipe do português fica, em frames: [dict(o, e, k, b0)]. o, e: começo e fim no episódio; k: qual vídeo em
    português; b0: o frame dele em que o clipe entra."""
    fa = lambda t: int(round(t * ra))                    # segundos -> frames do original
    # dois clipes nunca se sobrepõem. (O motor já crava essas trocas; isto é a última trava.) Divide no meio: cada um
    # continua sincronizado no pedaço que fica com ele
    cl = sorted(([fa(c["a0"]), fa(c["a1"]), c] for c in clipes if fa(c["a1"]) > fa(c["a0"])), key=lambda c: c[0])
    prev = None
    for c in cl:
        if prev is not None and c[0] < prev[1]:
            if c[1] <= prev[1]:                          # inteiro dentro do anterior: sai
                c[1] = c[0]
                continue
            m = (c[0] + prev[1]) // 2
            prev[1], c[0] = max(prev[0], m), m
        prev = c
    prontos = []
    for o, e, c in cl:
        if e <= o:
            continue
        sp = c["speed"]
        b_at = lambda t, c=c: c["b0"] + (t - c["a0"]) * c["speed"]        # português (linha virtual) em t
        k, _ = sequencia.locate(parts, b_at((c["a0"] + c["a1"]) / 2))     # arquivo deste clipe
        st, dur = parts[k]["start"], Bs[k]["dur"]
        frames = int(round(dur * rb))
        # 1º frame do português = o que corresponde ao frame EXATO do episódio em que o clipe começa (não ao início teórico
        # do trecho), arredondado para o mais próximo
        b_fr = lambda o: int(math.floor((b_at(float(Fraction(o) / ra)) - st) * float(rb) + 0.5 + 1e-7))   # noqa: E731,B023
        b0 = b_fr(o)
        if b0 < 0:                                       # começa uma fração antes do arquivo: apara a cabeça do clipe
            o += math.ceil(-b0 / float(rb) / sp * float(ra))
            b0 = max(0, b_fr(o))
        if e <= o:
            continue
        b0 = min(frames - 1, b0)
        gasta = Fraction(max(1.0, sp))                   # quanto do português um segundo do episódio consome
        if b0 / rb + Fraction(e - o) / ra * gasta > dur:                  # não passa do fim do arquivo
            e = o + int((Fraction(frames - b0) / rb) / gasta * ra)
        if e > o:
            prontos.append(dict(o=o, e=e, k=k, b0=b0))
    return prontos


# ------------------------------------------------------------------ legenda
def legendas(m, escolhidas, saida):
    """Grava, com o nome de `saida`, a legenda em português nos tempos da montagem m. (os .srt, o que dizer deles). escolhidas:
    os arquivos que a pessoa escolheu; sem eles vale a que vem com cada vídeo (ver legenda.py)."""
    onde = {}
    for p in m.pedacos:
        if p.fonte >= 0:
            onde.setdefault(p.fonte, []).append((m.seg(p.ini), m.seg(p.fim), p.entra * m.ritmo(p.fonte), m.ritmo(p.fonte)))
    de_quem = legenda.repartir([m.original], m.pts, escolhidas)
    lidas, avisos = {}, []
    for k in onde:
        try:
            falas, _, aviso = legenda.do_video(m.pts[k], de_quem.get(m.pts[k], ()))
        except (OSError, RuntimeError) as e:
            falas, aviso = {}, str(e)
        if any(falas.values()):
            lidas[k] = falas
        if aviso and aviso not in avisos:
            avisos.append(aviso)
    base = legenda.do_original(m.original, de_quem.get(m.original, ())) if lidas else []
    srts, frases = [], []
    for tipo, fim in (("completa", legenda.SAIDA), ("forcada", legenda.FORCADA)):
        tem = {k: f[tipo] for k, f in lidas.items() if f.get(tipo)}
        pedacos = [legenda.mapear(falas, onde[k]) for k, falas in tem.items()]
        falas = legenda.arrumar([x for p, _ in pedacos for x in p])
        if falas:
            falas, _, _ = legenda.afinar(falas, base)
            srts.append(legenda.gravar(falas, str(saida) + fim))
            frases.append(f"{'legenda' if tipo == 'completa' else 'legenda forçada'} com {sum(n for _, n in pedacos)} de "
                          f"{sum(map(len, tem.values()))} falas")
    return srts, " e ".join(frases) if srts else "; ".join(avisos)
