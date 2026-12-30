"""
legenda — a legenda em português nos tempos da montagem.

De onde ela vem, para cada vídeo em português: o arquivo escolhido (ou arrastado); senão, um arquivo com o nome do
vídeo, na pasta dele; senão, a que vem dentro do vídeo. Dentro do vídeo costuma haver duas: a completa e a "forçada",
que só traduz placas e falas em outra língua (é a que se usa com a dublagem). As duas são sincronizadas.

Como sincroniza: cada fala segue o clipe em que ela está (com a camada de som sincronizado, o clipe do som, que é onde a
voz está). Uma fala que atravessa um corte continua inteira se o resto dela vem logo depois, e sai se só sobrou uma
ponta. Cena que o original não tem leva as falas dela junto.

Se o original também tem legenda, e as duas saíram do mesmo molde (a maioria das falas começa junto), cada fala passa a
começar e acabar com a de lá. Se são de moldes diferentes, a do original não ajuda: cada uma está certa do seu jeito.
"""
from __future__ import annotations

import codecs
import glob
import os
import re
import tempfile
from bisect import bisect_left
from collections import Counter
from pathlib import Path

import numpy as np

import arrastar
from sistema import subprocess

EXTENSOES = arrastar.LEGENDAS
EM_TEXTO = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}       # as outras (PGS, DVD) são imagens
SAIDA, FORCADA = " (legenda sincronizada).srt", " (legenda forçada sincronizada).srt"
E_FORCADA = re.compile(r"forced|for[cç]ad[ao]", re.I)
# o que pode vir entre o nome do vídeo e a extensão da legenda dele
MARCAS = re.compile(r"([ ._\-\[(]*(pt([-_. ]?br)?|por|ptb|pob|portugu[eê]se?|brazilian|brasil(eir[ao])?|legendas?|subs?|full|completa|"
                    r"forced|for[cç]ad[ao]|sdh|cc)[\])]*)*$", re.I)
LINGUA = re.compile(r"[ ._\-\[(]*([a-z]{2,3}([-_][a-z0-9]{2,4})?|espa[nñ]ol|english|spanish)?[\])]*$", re.I)
TEMPO = re.compile(r"(\d+):(\d\d?):(\d\d?)[,.](\d{1,3})\s*-->\s*(\d+):(\d\d?):(\d\d?)[,.](\d{1,3})[^\n]*\n?")
PALAVRAS = {                                                   # só existem numa das três
    "pt": "não você vocês então também uma isso são meu minha ele ela muito obrigado obrigada com em seu sua foi tem mais".split(),
    "es": "usted ustedes entonces también una eso pero muy gracias el los las y con mi señor señora hay fue tiene más".split(),
    "en": "the you and what is that this your it's don't i'm we he she they of was have not".split()}

JUNTA = 0.6            # s: pedaços da mesma fala com um vão menor que isto entre eles são uma fala só
PONTA = 0.25           # s: sobra de fala que não vale por si (o corte caiu um pouco antes ou depois dela)
VISIVEL = 1.0          # s: com isto a fala fica, mesmo que o corte tenha levado mais da metade dela
MINIMO = 0.8           # s: uma fala encurtada por um corte fica pelo menos isto na tela, se houver lugar
MOLDE = 0.6            # parte das falas que começa junto com as do original quando as duas legendas são do mesmo molde


# ------------------------------------------------------------- leitura
def _texto(dados: bytes) -> str:
    """Muita legenda em português ainda circula na codificação antiga do Windows."""
    for bom, nome in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if dados.startswith(bom):
            return dados.decode(nome, "replace")
    try:
        return dados.decode("utf-8")
    except UnicodeDecodeError:
        return dados.decode("cp1252", "replace")


def ler_srt(texto):
    """[(começo, fim, texto)] em segundos, na ordem do tempo."""
    texto = texto.replace("\r\n", "\n").replace("\r", "\n")
    marcas = list(TEMPO.finditer(texto))
    falas = []
    for m, prox in zip(marcas, [*marcas[1:], None]):
        t = [int(x) for x in m.group(1, 2, 3, 5, 6, 7)]
        ini, fim = (t[i] * 3600 + t[i + 1] * 60 + t[i + 2] + int(m[g].ljust(3, "0")) / 1000 for i, g in ((0, 4), (3, 8)))
        corpo = texto[m.end():prox.start() if prox else len(texto)]
        if prox:
            corpo = re.sub(r"(^|\n)[ \t]*\d+[ \t]*\n?$", "", corpo)       # o número da fala seguinte
        corpo = "\n".join(x.strip() for x in corpo.split("\n") if x.strip())
        if corpo and fim > ini:
            falas.append((ini, fim, corpo))
    return sorted(falas)


def ler_arquivo(path):
    dados, ext = Path(path).read_bytes(), Path(path).suffix.lower()
    texto = _texto(dados)
    if ext != ".srt":
        formato = "webvtt" if ext == ".vtt" else "ass"
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", formato, "-i", "pipe:0", "-c:s", "srt", "-f",
                            "srt", "pipe:1"], input=texto.encode("utf-8"), capture_output=True)
        texto = r.stdout.decode("utf-8", "replace")
    falas = ler_srt(texto)
    if not falas:
        raise RuntimeError(f"não consegui ler a legenda {Path(path).name}")
    return falas


def faixas(video):
    """As legendas que vêm dentro do vídeo: [dict(n, codec, lingua, titulo, forcada)]."""
    import json
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s", "-show_entries",
                          "stream=codec_name:stream_tags=language,title:stream_disposition=forced", "-of", "json", str(video)],
                         capture_output=True, text=True).stdout
    r = []
    for n, s in enumerate(json.loads(out or "{}").get("streams", [])):
        tags = s.get("tags", {})
        lingua, titulo = re.split(r"[-_]", tags.get("language", "").lower())[0], tags.get("title", "")
        r.append(dict(n=n, codec=s.get("codec_name", ""), lingua=lingua, titulo=titulo,
                      pt=lingua in arrastar.PORTUGUES or bool(arrastar.NOME_PT.search(titulo)),
                      forcada=bool(s.get("disposition", {}).get("forced")) or bool(E_FORCADA.search(titulo))))
    return r


def _de_dentro(video, ns):
    """As falas das faixas ns do vídeo, lidas de uma vez só (ele é percorrido inteiro)."""
    with tempfile.TemporaryDirectory() as d:
        saidas = [os.path.join(d, f"{n}.srt") for n in ns]
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(video)]
        for n, s in zip(ns, saidas):
            cmd += ["-map", f"0:s:{n}", "-c:s", "srt", s]
        subprocess.run(cmd, capture_output=True)
        return [ler_srt(Path(s).read_text("utf-8", "replace")) if os.path.exists(s) else [] for s in saidas]


def lingua_do_texto(falas) -> str:
    """"pt", "es", "en" ou "" (não dá para saber)."""
    n = Counter(re.findall(r"[a-zà-ÿ']+", " ".join(f[2] for f in falas).lower()))
    votos = {k: sum(n[p] for p in ps) for k, ps in PALAVRAS.items()}
    melhor = max(votos, key=votos.get)
    return melhor if votos[melhor] >= 3 else ""


# ------------------------------------------------------------- de quem é cada arquivo
def ao_lado(video, do_portugues=True):
    """Os arquivos de legenda com o nome do vídeo, na pasta dele."""
    v = Path(video)
    achou = []
    for p in v.parent.glob(glob.escape(v.stem) + "*"):
        if p.suffix.lower() in EXTENSOES and not p.name.endswith((SAIDA, FORCADA)):
            if _do_nome(v, p, (MARCAS if do_portugues else LINGUA,)):
                achou.append(str(p))
    return sorted(achou, key=lambda p: (len(p), p))


def repartir(originais, portugueses, arquivos):
    """{vídeo: [os arquivos de legenda dele]}. Quem não está em português só pode ser de um original."""
    pt, orig = [], []
    for a in arquivos:
        try:
            (orig if lingua_do_texto(ler_arquivo(a)) in ("es", "en") else pt).append(a)
        except (OSError, RuntimeError):
            pt.append(a)                                       # (o erro aparece na hora de usar)
    return {**_casar(list(portugueses), pt), **_casar(list(originais), orig)}


def _casar(videos, legs):
    """Com vários vídeos, cada um fica com a legenda do mesmo nome, do mesmo número ou da mesma ordem."""
    if len(videos) == 1:
        return {videos[0]: legs}
    fica = {v: [a for a in legs if _do_nome(v, a)] for v in videos}
    resto = [a for a in legs if not any(a in x for x in fica.values())]
    livres = [v for v in videos if not fica[v]]
    if resto and livres:
        pares, _, como = arrastar.juntar(livres, resto)
        if como != "todos" or len(livres) == 1:                # ("todos": os nomes não dizem de quem é qual)
            fica.update(pares)
    return fica


def _do_nome(video, arquivo, marcas=(MARCAS, LINGUA)):
    """O arquivo de legenda tem o nome do vídeo (com a língua ou "forçada" no fim)?"""
    v, a = Path(video).stem, Path(arquivo).stem
    return a.startswith(v) and any(m.fullmatch(a[len(v):]) for m in marcas)


def do_video(video, escolhidos=()):
    """As falas em português de um vídeo: ({"completa": falas, "forcada": falas}, de onde vieram, aviso)."""
    arquivos = list(escolhidos) or ao_lado(video)
    if arquivos:
        r = {}
        for a in arquivos:
            r.setdefault("forcada" if E_FORCADA.search(Path(a).stem) else "completa", ler_arquivo(a))
        if "completa" in r or escolhidos:
            return r, " + ".join(Path(a).name for a in arquivos), ""
    dentro = faixas(video)
    texto = [f for f in dentro if f["codec"] in EM_TEXTO]
    usa = [f for f in texto if f["pt"]] or [f for f in texto if len(texto) == 1 and f["lingua"] in ("", "und")]
    if not usa:
        if any(f["pt"] or f["lingua"] in ("", "und") for f in dentro if f not in texto):
            return {}, "", ("a legenda que vem no vídeo em português é feita de imagens, e não de texto: não dá para "
                            "sincronizar. Um arquivo .srt serve")
        return {}, "", ""
    uma = {}
    for f in usa:
        uma.setdefault("forcada" if f["forcada"] else "completa", f["n"])
    return dict(zip(uma, _de_dentro(video, list(uma.values())))), "a que vem dentro do vídeo", ""


def do_original(video, escolhidos=()):
    """As falas do original, em qualquer língua, para servir de base ([] se ele não tem legenda em texto)."""
    try:
        for a in list(escolhidos) or ao_lado(video, False):
            return ler_arquivo(a)
        usa = [f for f in faixas(video) if f["codec"] in EM_TEXTO and not f["forcada"]]
        return _de_dentro(video, [usa[0]["n"]])[0] if usa else []
    except (OSError, RuntimeError):
        return []


# ------------------------------------------------------------- sincronia
def mapear(falas, clipes):
    """Leva as falas de um vídeo em português para a timeline. clipes: [(começo, fim, entra, velocidade)]: o clipe vai de
    começo a fim na timeline e mostra o português a partir de entra. Retorna (o que arrumar() recebe, quantas ficaram)."""
    clipes = sorted(clipes)
    saem, ficaram = [], 0
    por_entrada = sorted(clipes, key=lambda c: c[2])
    entradas = [c[2] for c in por_entrada]
    maior = max((fim - ini) * v for ini, fim, _, v in clipes) if clipes else 0
    for s, f, texto in falas:
        # os pedaços da fala que aparecem na timeline: (começo e fim nela, começo e fim no português)
        perto = por_entrada[bisect_left(entradas, s - maior):bisect_left(entradas, f)]
        pedacos = sorted((o + (max(s, b) - b) / v, o + (min(f, b + (e - o) * v) - b) / v, max(s, b), min(f, b + (e - o) * v))
                         for o, e, b, v in perto if min(f, b + (e - o) * v) > max(s, b))
        grupos = []
        for t0, t1, p0, p1 in pedacos:
            g = grupos[-1] if grupos else None
            if g and t0 - g["t1"] <= JUNTA and p0 > g["p0"] and p0 >= g["p1"] - PONTA:       # continua a mesma fala
                if p1 <= g["p1"]:                              # (só repete o finzinho dela)
                    continue
                g.update(t1=t1, p1=p1, visto=g["visto"] + t1 - t0)
            else:
                grupos.append(dict(t0=t0, t1=t1, p0=p0, p1=p1, visto=t1 - t0))
        boas = [g for g in grupos if g["visto"] >= min(VISIVEL, (f - s) / 2)]
        ficaram += bool(boas)
        saem += [(g["t0"], g["t1"], texto, min(MINIMO, f - s)) for g in boas]
    return saem, ficaram


def arrumar(falas):
    """Uma fala por vez: quem passaria por cima da seguinte acaba quando ela começa; quem ficou curta demais dura um
    pouco mais, se houver lugar. falas: [(começo, fim, texto, duração mínima)]."""
    falas = sorted(falas)
    r = []
    for i, (t0, t1, texto, minimo) in enumerate(falas):
        depois = falas[i + 1][0] if i + 1 < len(falas) else float("inf")
        t1 = min(max(t1, t0 + minimo), max(depois, t0))
        if t1 - t0 >= .1:
            r.append((t0, t1, texto))
    return r


def afinar(falas, base):
    """Usa a legenda do original como base, se ela for do mesmo molde: cada fala passa a começar e acabar junto com a
    de lá. Retorna (falas, quantas acertaram com ela, diferença típica em s); (falas, 0, 0.0) = ela não serve."""
    if len(falas) < 8 or len(base) < 8:
        return falas, 0, 0.0
    ini, fim = np.array([b[0] for b in base]), np.array(sorted(b[1] for b in base))
    s = np.array([f[0] for f in falas])

    def perto(xs, t):
        i = np.clip(np.searchsorted(xs, t), 1, len(xs) - 1)
        return np.where(np.abs(xs[i] - t) < np.abs(xs[i - 1] - t), xs[i], xs[i - 1])
    d = perto(ini, s) - s
    d = d[np.abs(d) <= 1]
    if len(d) < 8:
        return falas, 0, 0.0
    centro = max(d, key=lambda x: (np.abs(d - x) <= .12).sum())
    centro = float(np.median(d[np.abs(d - centro) <= .12]))
    juntas = int((np.abs(d - centro) <= .12).sum())
    if juntas < MOLDE * len(falas) or abs(centro) > .35:       # (diferença grande: quem manda é a imagem)
        return falas, 0, 0.0
    novo = []
    for t0, t1, texto in falas:
        a, b = float(perto(ini, t0 + centro)), float(perto(fim, t1 + centro))
        a = a if abs(a - t0 - centro) <= .3 else t0 + centro
        b = b if abs(b - t1 - centro) <= .3 else t1 + centro
        novo.append((max(0.0, a), max(b, a + .3), texto, 0))
    return arrumar(novo), juntas, centro


# ------------------------------------------------------------- saída
def _hms(t):
    ms = max(0, int(round(t * 1000)))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def gravar(falas, path):
    """(Com a marca de UTF-8 no começo: sem ela, muito programa do Windows lê os acentos errado.)"""
    Path(path).write_text("".join(f"{n}\n{_hms(a)} --> {_hms(b)}\n{texto}\n\n" for n, (a, b, texto) in enumerate(falas, 1)),
                          encoding="utf-8-sig")
    return Path(path)
