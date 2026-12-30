"""
resumo — o resultado de uma comparação em palavras: quanto do episódio tem português, o que falta, o que é só para saber e
de que capítulos ele foi feito.

Nenhuma janela aqui. Os lugares que faltam são os da montagem, então a conta é sempre a mesma que aparece no Editor.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import montagem
import sequencia
from montagem import ORIGINAL
from nucleo import nome_da_fonte, tc

FALTAM = (("Início", "Falta o começo"), ("Final", "Falta o final"), ("Cena cortada", "Falta uma cena"),
          ("Imagem diferente", "A imagem é outra"), ("Montagem", "Montagem em outra ordem"), ("Fora de ordem", "Outra ordem"))
MUDAM = (("Trecho extra no início", "O português começa antes"), ("Trecho extra no final", "O português passa do fim"),
         ("Trecho extra", "Um pedaço a mais"), ("Pequeno salto", "A sincronia muda um pouco"),
         ("Repetição", "O português volta e repete"), ("Fora de ordem", "O português muda de ponto"),
         ("Montagem", "O português muda de ponto"))


@dataclass
class Ponto:
    """Um lugar que vale a pena olhar. tipo: "falta" (sem português), "preta" (sem português, mas o original ali é só tela
    preta), "sobra" (o português tem a mais, e isso ficou de fora) ou "muda" (a sincronia anda, e já está certa)."""
    tipo: str
    a0: float                              # no original, em segundos
    a1: float
    dura: float                            # quantos segundos faltam, ou sobram
    nome: str
    detalhe: str
    antes: tuple                           # as prévias: (segundo do original, segundo do português na linha dele, ou None)
    depois: tuple
    pt: tuple | None = None                # de onde a onde ele vai no português, na linha dele; None se ele não tem lugar lá


def segundos(s):
    """"0,7 s", "12 s", "3 min 05 s"."""
    if s < 59.5:
        return f"{s:.1f} s".replace(".", ",") if s < 9.95 else f"{s:.0f} s"
    return f"{round(s) // 60} min" + (f" {round(s) % 60:02d} s" if round(s) % 60 else "")


def relogio(t):
    """"04:32" ou "1:04:32"."""
    h, m = divmod(int(t + 1e-6) // 60, 60)
    return f"{h}:{m:02d}:{int(t + 1e-6) % 60:02d}" if h else f"{m:02d}:{int(t + 1e-6) % 60:02d}"


def _virgula(txt):
    return re.sub(r"(\d)\.(\d+)(?= (?:s|min)\b)", r"\1,\2", txt)


def _frase(txt):
    return _virgula(txt).rstrip(".") + "."


def _nome(kind, nomes, senao):
    return next((n for k, n in nomes if kind.startswith(k)), senao)


def _de_verdade(r, b0, b1):
    """Segundos de português entre dois pontos da linha dele, sem o vazio entre um vídeo e outro."""
    ps = r.pt_parts()
    return b1 - b0 if len(ps) <= 1 else sum(max(0.0, min(b1, p["start"] + p["dur"]) - max(b0, p["start"])) for p in ps)


def pontos(r, m):
    """Tudo o que vale a pena olhar numa comparação, em ordem. r: o relatório dela; m: a montagem."""
    por_s, out, ditos = float(m.rate), [], set()
    linha = lambda t: next((s["v"] * t + s["c"] for s in r.segments if s["a0"] <= t <= s["a1"]), None)     # noqa: E731
    for a, z in m.buracos():
        a0, a1 = a / por_s, z / por_s
        perto = sorted((min(p.a_end, a1) - max(p.a_start, a0), -n) for n, p in enumerate(r.problems) if p.a_end > p.a_start + .02)
        p = r.problems[-perto[-1][1]] if perto and perto[-1][0] > -.05 else None
        preta = any(x < a0 + .1 and y > a1 - .1 for x, y in getattr(r, "black_spans", ()))
        if p is not None and not preta:
            ditos.add(id(p))
            nome = _nome(p.kind, FALTAM, "Falta um pedaço")
            out.append(Ponto("falta", a0, a1, a1 - a0, nome, _frase(p.desc), p.preview_ok, p.preview_bad, (p.b_start, p.b_end)))
            continue
        antes = max(0.0, a0 - .5) if a0 > .5 else min(m.dur / por_s, a1 + .5)
        out.append(Ponto("preta" if preta else "falta", a0, a1, a1 - a0, "Tela preta" if preta else "Falta um pedaço",
                         "O original é só tela preta aqui: do português não falta nada." if preta else
                         f"{segundos(a1 - a0)} do original não têm par no português.",
                         (antes, linha(antes)), ((a0 + a1) / 2, None)))
    for p in r.problems:
        if id(p) not in ditos:
            sobra, da = p.kind.startswith("Trecho extra"), p.a_end - p.a_start
            db = _de_verdade(r, p.b_start, p.b_end)
            dura = db if sobra else abs(db - da) if p.kind.startswith("Pequeno salto") else da
            out.append(Ponto("sobra" if sobra else "muda", p.a_start, p.a_end, max(0.0, dura), _nome(p.kind, MUDAM, p.kind), _frase(p.desc),
                             p.preview_ok, p.preview_bad, (p.b_start, p.b_end)))
    return sorted(out, key=lambda p: (p.a0, p.a1))


def lugar(r, p):
    """Onde um ponto está: "No original, de 00:00:00.000 a 00:00:06.340; no português, em 00:00:00.000." """
    def de_a(ini, fim, dura, pula=False):
        return f"em {ini}" if dura <= .05 else f"{'pula ' * pula}de {ini} {'para' if pula else 'a'} {fim}"
    diz = "No original, " + de_a(tc(p.a0), tc(p.a1), p.a1 - p.a0)
    if p.pt is None:
        return diz + "."
    (b0, b1), ps = p.pt, r.pt_parts()
    pula = p.tipo == "muda" and (b1 < b0 or abs(b1 - b0 - (p.a1 - p.a0)) > 1)           # (ele segue de outro lugar do português)
    (k0, t0), (k1, t1) = sequencia.locate(ps, b0), sequencia.locate(ps, b1)
    em = lambda k: Path(ps[k].get("name", ps[k]["path"])).stem                   # noqa: E731
    if len(ps) == 1 or k0 == k1:
        return f"{diz}; {'no português' if len(ps) == 1 else 'em ' + em(k0)}, " + de_a(tc(t0), tc(t1), abs(b1 - b0), pula) + "."
    return f"{diz}; no português, " + de_a(f"{tc(t0)} ({em(k0)})", f"{tc(t1)} ({em(k1)})", 1, pula) + "."


def usados(r):
    """(nomes dos vídeos em português que entraram, nomes dos que não têm nada deste original)."""
    ps = r.pt_parts()
    entram = {sequencia.locate(ps, s["v"] * (s["a0"] + s["a1"]) / 2 + s["c"])[0] for s in r.segments}
    nome = lambda p: Path(p.get("name", p["path"])).stem                        # noqa: E731
    return [nome(p) for k, p in enumerate(ps) if k in entram], [nome(p) for k, p in enumerate(ps) if k not in entram]


def em_lista(nomes):
    return nomes[0] if len(nomes) == 1 else ", ".join(nomes[:-1]) + " e " + nomes[-1]


def resultado(r, m, ps=None):
    """O resultado em palavras: dict(numero, texto, notas, nivel). numero: quanto do vídeo tem português. nivel: "bom",
    "medio" ou "ruim"."""
    if not r.segments:
        return dict(numero="0%", nivel="ruim", notas=[], texto=(
            "Nada bate: estes vídeos não parecem ter as mesmas cenas. Confira se são os arquivos certos."))
    ps, por_s = pontos(r, m) if ps is None else ps, float(m.rate)
    preto = sum(p.dura for p in ps if p.tipo == "preta")
    vazios = [p for p in ps if p.tipo in ("falta", "preta")]
    tem = 1 - sum(p.dura for p in ps if p.tipo == "falta") / max(1e-6, m.dur / por_s - preto)
    pct = 100 if tem >= 1 else min(99, max(1, round(tem * 100)))
    if not vazios:
        texto = "As imagens batem do início ao fim."
    else:
        n = len(vazios)
        texto = (f"{n} lugares ficam" if n > 1 else "Um lugar fica") + \
            f" sem som em português, {segundos(sum(p.dura for p in vazios))}{' ao todo' if n > 1 else ''}. " \
            "No Editor, você completa com o som do original."
    notas = []
    if tem < .5:
        texto += " Confira se não ficou faltando algum vídeo em português."
    entram, fora = usados(r)
    if fora and len(entram) + len(fora) > 3:                   # (com muitos vídeos, o normal é vários não servirem)
        texto += f" Usei {len(entram)} dos {len(entram) + len(fora)} vídeos em português."
    elif fora:
        notas.append(f"{em_lista(fora)} não {'têm' if len(fora) > 1 else 'tem'} nada deste vídeo: confira se "
                     + ("são os arquivos certos." if len(fora) > 1 else "é o arquivo certo."))
    if abs(r.speed - 1) > 0.0005:
        x = (1 / r.speed - 1) * 100
        notas.append(f"O português passa {abs(x):.2f}% ".replace(".", ",") + ("mais rápido" if x > 0 else "mais devagar")
                     + ". Isso já está descontado.")
    if n := len(r.fps_conversions):
        fps = f"{r.fps_conversions[0]['target_fps']:.3f}".replace(".", ",")
        notas.append(f"O português foi convertido para {fps} fps numa cópia, na pasta dele: é ela que vai para o Editor e a timeline."
                     if n == 1 else f"{n} vídeos em português foram convertidos para {fps} fps em cópias, na pasta deles: são elas que "
                     "vão para o Editor e a timeline.")
    return dict(numero=f"{pct}%", texto=texto, notas=notas, nivel="bom" if tem >= .9 else "medio" if tem >= .5 else "ruim")


def trechos(r, m, ps):
    """O episódio para a barra: ([(começo, fim, tipo, nome, o que dizer, chave)], [(quando, tipo, o que dizer, chave)]).
    A chave é a posição do ponto em ps; None nos trechos que têm português, que não têm nada para mostrar."""
    por_s, faixas = float(m.rate), []
    nomes = [Path(p.get("name", p["path"])).stem for p in r.pt_parts()]
    curtos = [curto for curto, _ in _numeros(nomes)]
    ordem = list(dict.fromkeys(p.fonte for p in m.pedacos))    # (cores alternadas: vê-se onde um vídeo passa para o outro)
    for p in m.pedacos:
        a0, a1, b0, varios = p.ini / por_s, p.fim / por_s, p.entra * m.veloc, len(ordem) > 1
        faixas.append((a0, a1, "par" if ordem.index(p.fonte) % 2 else "impar", curtos[p.fonte] if varios else "",
                       f"{relogio(a0)} a {relogio(a1)}: é o português de {relogio(b0)} a {relogio(b0 + (a1 - a0) * m.veloc)}"
                       + (f", em {nomes[p.fonte]}" if varios else ""), None))
    marcas = []
    for k, p in enumerate(ps):
        diz = f"{relogio(p.a0)}: {p.nome[0].lower()}{p.nome[1:]}, {segundos(p.dura)}"
        if p.tipo in ("falta", "preta"):
            faixas.append((p.a0, p.a1, p.tipo, "", diz, k))
        else:
            marcas.append((p.a0, p.tipo, diz, k))
    return faixas, marcas


# ------------------------------------------------------------------ de que capítulos ele foi feito
# um vão deste tamanho nos primeiros minutos é a abertura, e antes dela só há flashes do que já passou
ABERTURA, RESUMO = 30, 300
CARTAO, PROXIMO = (3.5, 8), 240                            # um deste nos últimos minutos é o cartão que anuncia o próximo episódio
EPISODIO = re.compile(r"(?<![a-z0-9])[st]\d+[ ._]?e(\d+)|(?<!\d)\d{1,2}x(\d{2,3})(?!\d)", re.I)              # S01E11, T1E01, 1x11
CAPITULO = re.compile(r"(?<![a-zà-ú])(?:cap(?:[íi]tulos?)?|chapter|ep(?:is[óo]d(?:ios?|es?))?)[\s._-]*(\d+)", re.I)
NAO_E_NUMERO = re.compile(r"\d{3,4}[pi](?![a-z])|[xh][ .]?26[45]|(?<!\d)[257]\.1(?!\d)|\[.*?\]|(?<!\d)(?:19|20)\d\d(?!\d)"
                          r"|mp4|\d+ ?fps", re.I)                       # a resolução, o formato, os canais, um ano


@dataclass
class Capitulo:
    """Quanto um capítulo entra no episódio, e onde."""
    nome: str                              # "39"; ou o nome do vídeo, se não há número nele
    dura: float                            # segundos
    proximo: bool                          # nas cenas do próximo episódio?
    vale: bool                             # vai na anotação? Um flash no resumo do começo não faz dele parte do episódio
    onde: list                             # [(começo, fim)] no episódio


def _numeros(nomes):
    """[(o que escrever de cada vídeo, ele é um capítulo?)]. Um episódio já pronto (S01E07), no meio dos capítulos, não é um."""
    achou = [(int(m[1] or m[2]), False) if (m := EPISODIO.search(n)) else ((m := CAPITULO.search(n)) and int(m[1]), True) for n in nomes]
    sem = [k for k, (n, _) in enumerate(achou) if n is None]
    colunas = [[int(x) for x in re.findall(r"\d+", NAO_E_NUMERO.sub(" ", nomes[k]))] for k in sem]
    certa = next((c for c, v in enumerate(zip(*colunas)) if len(set(v)) == len(v)), 0)       # (a que muda de um vídeo para o outro)
    for k, xs in zip(sem, colunas):
        achou[k] = (xs[certa] if xs else None), True
    so_prontos = not any(cap for _, cap in achou)
    return [(nome[:24] if n is None else f"{n:02d}" if cap or so_prontos else f"E{n:02d}", cap or so_prontos)
            for (n, cap), nome in zip(achou, nomes)]


def capitulos(m):
    """[Capitulo] desta montagem: os do episódio, em ordem de número, e depois os das cenas do próximo."""
    por_s, fim = float(m.rate), m.dur / float(m.rate)
    quem = _numeros([nome_da_fonte(p) for p in m.pts])
    ps = [(p.ini / por_s, p.fim / por_s, p.fonte) for p in m.pedacos if p.fonte != ORIGINAL]
    caps, vaos, t = [p for p in ps if quem[p[2]][1]], [], 0.0
    for a, z, _ in [*caps, (fim, fim, None)]:              # onde não há capítulo nenhum
        if a > t + .04:
            vaos.append((t, a))
        t = max(t, z)
    comeca = next((z for a, z in vaos if z - a >= ABERTURA and a < RESUMO), 0.0)
    depois = lambda t: sum(z - a for a, z, _ in caps if a >= t - .01)            # noqa: E731
    cartoes = [v for v in vaos if CARTAO[0] <= v[1] - v[0] <= CARTAO[1] and v[0] > fim - PROXIMO and 0 < depois(v[1]) <= 120]
    if cartoes:
        proximo = min(cartoes, key=lambda v: abs(v[1] - v[0] - 5))[1]
    else:                                                  # sem o cartão: os capítulos que só aparecem, e pouco, no fim dele
        proximo = fim
        for a, _, k in reversed(caps):
            seus = [p for p in caps if p[2] == k]
            if seus[0][0] < fim - PROXIMO or sum(p[1] - p[0] for p in seus) > 60:
                break
            proximo = a
    juntos = {}
    for a, z, k in ps:
        juntos.setdefault((quem[k][1] and a >= proximo - .01, *quem[k]), []).append((a, z))
    if not any(cap and not prox for prox, _, cap in juntos):                     # (tudo no fim: é um vídeo curto, sem próximo nenhum)
        juntos = {(False, nome, cap): v for (_, nome, cap), v in juntos.items()}
    out = []
    for (prox, nome, cap), onde in sorted(juntos.items(), key=lambda x: x[0][:2]):
        dura, fora = sum(z - a for a, z in onde), sum(z - a for a, z in onde if a >= comeca)
        out.append(Capitulo(nome, dura, prox, cap and (prox or fora >= 10 or dura >= 60), onde))
    return out


def onde_fica(lugares, ate=4):
    """"de 02:32 a 11:03 e de 12:05 a 13:01": os lugares de um capítulo, com os vizinhos juntos."""
    juntos = []
    for a, z in sorted(lugares):
        if juntos and a - juntos[-1][1] < 2:
            juntos[-1][1] = max(z, juntos[-1][1])
        else:
            juntos.append([a, z])
    diz = [f"de {relogio(a)} a {relogio(z)}" for a, z in juntos[:ate]]
    return em_lista(diz + [f"mais {len(juntos) - ate} lugar{'es' if len(juntos) > ate + 1 else ''}"] * (len(juntos) > ate))


# ------------------------------------------------------------------ a anotação para copiar
FORMATOS = 3                                               # com um risco embaixo do título, com ícones, ou uma linha só
ICONES = "📺 ", "🎬 ", "🔜 "


def anotacao(titulo, caps, formato=0):
    """O balanço para colar numa anotação. No formato 0:

        Jardim Azulado - Episódio 11
        ───────────────
        Capítulos: 39 + 40
        Cenas do próximo episódio: 41 + 42"""
    dentro, proximo = (" + ".join(c.nome for c in caps if c.vale and c.proximo == p) for p in (False, True))
    if formato == 2:
        return f"{titulo} = " + " + ".join(filter(None, (dentro, proximo and f"cenas do próximo episódio ({proximo})")))
    a, b, c = ICONES if formato else ("", "", "")
    linhas = [a + titulo] + ["─" * min(24, max(8, round(len(titulo) * .55)))] * (not formato)
    return "\n".join(linhas + [f"{b}Capítulos: {dentro}"] * bool(dentro) + [f"{c}Cenas do próximo episódio: {proximo}"] * bool(proximo))


def titulo_escrito(texto):
    """O título que está numa anotação, em qualquer dos formatos: a pessoa pode ter mudado."""
    return texto.strip().partition("\n")[0].partition(" = ")[0].removeprefix(ICONES[0]).strip()


def episodio(nome):
    """(a novela, o número do episódio), pelo nome do arquivo do original; sem número, (o nome todo, None)."""
    s = re.sub(r"^c[óo]pia de ", "", nome, flags=re.I)
    s = re.sub(r"(?<=\w)[._]+(?=\w)", " ", s) if len(re.findall(r"\w[._](?=\w)", s)) > 1 or " " not in s else s
    m = EPISODIO.search(s) or CAPITULO.search(s) or re.search(r"(?<![\d.,])(\d{1,5})$", s)
    n = int(next(filter(None, m.groups()))) if m else 9999
    if n > 1900:                                           # (um ano no fim do nome não é o número do episódio)
        return s.strip(), None
    partes = "\n".join(CAPITULO.sub("\n", EPISODIO.sub("\n", x)) for x in (s[:m.start()], s[m.end():])).split("\n")
    novela = next((x for x in partes if re.search(r"[^\W\d_]", x)), "")
    novela = re.split(r"(?i)\s(?:\d{3,4}[pi]|web|hdtv|bluray|dual)(?![a-z])", novela)[0]
    return re.sub(r"^\d+ *- *", "", novela.strip(" -_.,:;()[]·|")), n


def titulo(nome, modelos=()):
    """O título da anotação deste episódio. modelos: {novela: como a pessoa escreve o título dela} (veja aprender)."""
    novela, n = episodio(nome)
    if n is not None and novela in modelos:
        antes, casas, depois = modelos[novela]
        return f"{antes}{n:0{casas}d}{depois}"
    return " - ".join(filter(None, (novela, n is not None and f"Episódio {n}")))


def aprender(nome, escrito, modelos):
    """Os modelos com o título que a pessoa escreveu para este episódio, para o próximo da mesma novela sair igual."""
    novela, n = episodio(nome)
    modelos = {k: v for k, v in modelos.items() if k != novela}
    if n is not None and escrito != titulo(nome) and (m := re.search(rf"(?<!\d)0*{n}(?!\d)", escrito)):
        modelos[novela] = [escrito[:m.start()], len(m[0]) if m[0][0] == "0" else 1, escrito[m.end():]]
    return modelos


# ------------------------------------------------------------------ tudo junto
MUITOS = 30                                                # mais pontos só para saber do que isto é uma edição cortada de outra: pular
#                                                            de um lugar para outro é o normal nela, e a lista deles só atrapalha


@dataclass
class Vista:
    """O que a janela mostra de uma comparação."""
    m: montagem.Montagem | None            # a timeline dela; None se nada bate
    pontos: list
    placar: dict                           # o do resultado()
    trechos: list                          # os dois do trechos()
    marcas: list
    capitulos: list
    cortes: int = 0                        # quantos pontos só para saber ficaram fora da lista, por serem a edição toda


def olhar(r, m=None):
    """A Vista de uma comparação. m: a timeline dela; montar uma lê os arquivos por um instante: é para rodar fora da janela."""
    if not r.segments:
        return Vista(None, [], resultado(r, None), [], [], [])
    m = m or montagem.da_comparacao(r)
    ps = pontos(r, m)
    faltam = [p for p in ps if p.tipo in ("falta", "preta")]
    cortes = len(ps) - len(faltam)
    if cortes > MUITOS:
        ps = faltam
    return Vista(m, ps, resultado(r, m, ps), *trechos(r, m, ps), capitulos(m), cortes if cortes > MUITOS else 0)


# ------------------------------------------------------------------ em texto
def mapa(r):
    """[(linha, tipo)]: cada trecho do original, em ordem, com o lugar dele no português ou o motivo de não ter par, e depois
    as observações da comparação. tipo: "bate", "parte", "falta", "preta", "troca" ou "nota"."""
    linhas, segs, cur = [], sorted(r.segments, key=lambda s: s["a0"]), 0.0

    def vazio(a0, a1):
        if any(x < a0 + 0.05 and y > a1 - 0.05 for x, y in r.black_spans):
            linhas.append((f"·  original {tc(a0)} → {tc(a1)}   tela preta (não falta nada no português)", "preta"))
            return
        tipos = [p.kind for p in r.problems if p.a_start < a1 - 0.05 and p.a_end > a0 + 0.05]
        linhas.append((f"✗  original {tc(a0)} → {tc(a1)}   não existe no português" + (f"   ({tipos[0]})" if tipos else ""), "falta"))
    for s in segs:
        if s["a0"] - cur > 0.3:
            vazio(cur, s["a0"])
        b0, b1 = s["v"] * s["a0"] + s["c"], s["v"] * s["a1"] + s["c"]
        linhas.append((f"✓  original {tc(s['a0'])} → {tc(s['a1'])}   =   português {r.tcb(b0)} → {r.tcb(b1)}"
                       + ("   (bate em parte: letreiros diferentes)" if s.get("weak") else ""), "parte" if s.get("weak") else "bate"))
        cur = max(cur, s["a1"])
    if r.dur_a - cur > 0.3:
        vazio(cur, r.dur_a)
    for c in r.checkpoints:
        if c.note and not c.note.startswith(("não bate", "tela preta")):
            troca = c.note.startswith("aqui o original passa")
            linhas.append((f"{'↪' if troca else '·'}  {tc(c.t_a)}   {c.note}", "troca" if troca else "nota"))
    return linhas


def nome(r):
    """O nome dos arquivos de uma comparação: "<original> x <português> [+ <português 2>...]"."""
    return f"{Path(r.a).stem} x " + " + ".join(Path(q.get("name", q["path"])).stem for q in r.pt_parts())


def gravar(r, vista, path):
    """O relatório em texto (e .json ao lado) de uma comparação."""
    ps, x = r.pt_parts(), vista.placar
    linhas = [f"Original:  {r.a}"]
    linhas += ([f"Português: {r.b}"] if len(ps) == 1 else
               [f"Português ({len(ps)} vídeos, em sequência):"] + [f"   {k + 1}º vídeo: {q['path']}" for k, q in enumerate(ps)])
    for c in r.fps_conversions:
        linhas += [f"Cópia convertida para {c['target_fps']:.3f} fps (H.264, CRF 18): {c['output']}", f"   Feita de: {c['source']}"]
    linhas += [f"Velocidade do português em relação ao original: {r.speed:.5f}", f"Enquadramento: {r.geometry}", "",
               f"{x['numero']} do vídeo tem português. {x['texto']}" if r.segments else x["texto"], *x["notas"], ""]
    if len(ps) > 1 and vista.capitulos:
        linhas += [*anotacao(titulo(Path(r.a).stem), vista.capitulos).split("\n"), ""]
    for n, p in enumerate(r.problems, 1):
        linhas += [f"{n}. {p.kind}", f"   Original:  {tc(p.a_start)} → {tc(p.a_end)}",
                   f"   Português: {r.tcb(p.b_start)} → {r.tcb(p.b_end)}", f"   {p.desc}"]
    linhas += ["", "Mapa (onde cada trecho do original está no português):", *(txt for txt, _ in mapa(r))]
    Path(path).write_text("\n".join(linhas), encoding="utf-8")
    Path(path).with_suffix(".json").write_text(json.dumps(r.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
