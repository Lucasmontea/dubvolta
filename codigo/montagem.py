"""
montagem — a montagem do Editor: que pedaço de som toca em cada lugar do episódio.

São as faixas de um editor de vídeo. O original (V1 e A1) está inteiro e não sai do lugar. O português (V2 e A2) são os
pedaços dos vídeos em português, postos onde a comparação achou a mesma cena, e os pedaços do som do original que a pessoa
desceu para a A2, onde faltava português. É a A2 que vira o som final.
Aqui só há contas, em frames do original. Quem toca é o tocador.py, e quem desenha é o editor.py.

  buraco   lugar da A2 sem pedaço nenhum: fica em silêncio até alguém completar
  corte    o frame em que um pedaço da A2 acaba e o seguinte começa. O original também se corta (cortes_a), para tirar dele
           o pedaço que vai descer
  fade     o fade cruzado de um corte. Os dois pedaços tocam juntos enquanto um some e o outro aparece, com o som que
           sobra no arquivo além da ponta de cada um (ver curva).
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

import clipes
import sistema

ORIGINAL = -1                          # Pedaco.fonte quando o som é o do original
SR = 48000
FADE = 30                              # frames
EMENDA = 0.005                         # segundos: num corte sem fade os dois sons se cruzam nesse tempo, para não estalar
MINIMO = 2                             # frames: o menor pedaço, e o menor fade
FRESTA = 3                             # frames: um buraco deste tamanho é só arredondamento, e o pedaço ao lado o cobre
DESFAZER = 200                         # quantos passos dá para voltar
GUARDADAS = sistema.MONTAGENS


@dataclass(slots=True)
class Pedaco:
    ini: int                           # frame em que começa
    fim: int                           # frame em que acaba (o primeiro que já não é dele)
    fonte: int                         # ORIGINAL ou a posição do vídeo em Montagem.pts
    entra: float                       # segundos do arquivo no começo do pedaço (já na velocidade do original: Montagem.ritmo)
    ganho: float = 0.0                 # dB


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
        self._voltar, self._refazer = [], []
        self._arrumar()

    def copia(self):
        """Outra igual, que não muda quando esta muda."""
        return Montagem(self.original, self.pts, self.rate, self.dur, self.pedacos, self.fades, self.tem, self.faixas, self.nome,
                        self.veloc, self.cortes_a, self.velocs, self.legendas)

    # ------------------------------------------------------------ perguntas
    def caminho(self, fonte):
        return self.original if fonte == ORIGINAL else self.pts[fonte]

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
        return (a.fim == b.ini and a.fonte == b.fonte and a.ganho == b.ganho
                and abs(a.entra + self.seg(a.fim - a.ini) - b.entra) < 0.0005)

    # ------------------------------------------------------------ mudanças (cada uma dá para desfazer)
    def _estado(self):
        return [replace(p) for p in self.pedacos], dict(self.fades), set(self.cortes_a)

    def _mudar(self, fazer):
        """Faz a mudança. False, sem nada a desfazer, se ela não mudou nada."""
        antes = self._estado()
        fazer()
        self._arrumar()
        if self._estado() == antes:
            return False
        self._voltar = (self._voltar + [antes])[-DESFAZER:]
        self._refazer, self.mexida = [], True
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
        self.fades = ficam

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
        return self._mudar(fazer) if vem else None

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
        """Toca o pedaço i mais tarde (segundos > 0) ou mais cedo, sem mexer nos cortes. O original não desliza."""
        p = self.pedacos[i]
        if p.fonte == ORIGINAL:
            return False
        maior = self.tem.get(p.fonte, math.inf) - self.seg(p.fim - p.ini)

        def fazer():
            p.entra = max(0.0, min(maior, p.entra - segundos))
        return self._mudar(fazer)

    def volume(self, i, db):
        def fazer():
            self.pedacos[i].ganho = round(max(-40.0, min(20.0, db)), 1)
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
        se ouve."""
        meia, out = round(EMENDA * SR / 2), []
        for i, p in enumerate(self.pedacos):
            c0, c1 = self.amostra(p.ini), self.amostra(p.fim)
            if out and self.segue(i) and p.ini not in self.fades:
                out[-1].z, out[-1].desce = c1 + meia, (c1 - meia, c1 + meia, False)
            else:
                ant, dep = self.fades.get(p.ini, (0, 0))
                sobe = ((self.amostra(p.ini - ant), self.amostra(p.ini + dep), True) if ant + dep
                        else (c0 - meia, c0 + meia, False))
                out.append(Som(sobe[0], c1 + meia, p.fonte, round(p.entra * SR) - (c0 - sobe[0]), 10 ** (p.ganho / 20), sobe,
                               (c1 - meia, c1 + meia, False)))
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
                 legendas=self.legendas)
        tmp = f.with_suffix(f".{os.getpid()}.part")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        sistema.trocar(tmp, f)
        return f

    @classmethod
    def ler(cls, arquivo):
        d = json.loads(Path(arquivo).read_text(encoding="utf-8"))
        if d.get("versao") != 1:
            raise ValueError("Esta montagem foi salva por outra versão do comparador.")
        m = cls(sistema.achar(d["original"]), map(sistema.achar, d["pts"]), d["rate"], d["dur"],
                [Pedaco(*p) for p in d["pedacos"]], {c: (a, z) for c, a, z in d["fades"]}, d["tem"], d["faixas"], d["nome"],
                d["veloc"], d["cortes_a"], d.get("velocs"), map(sistema.achar, d.get("legendas", ())))
        m.mexida = d["mexida"]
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


def vaga(m):
    """(arquivo, nome) para uma montagem que acabou de nascer: os da que saiu dos mesmos vídeos, se ninguém mexeu nela, ou
    outros. Nada do que a pessoa editou, nem do que veio de outros vídeos, sai da lista."""
    quais = lambda x: list(map(sistema.identidade, x.pts))   # noqa: E731
    for g in guardadas():
        if (not g.mexida and lugar(g.original) == lugar(m.original) and quais(g) == quais(m)
                and _sem_numero(g.nome) == _sem_numero(m.nome)):
            return g.arq, g.nome
    return _arquivo_novo(m.original), nome_livre(m.nome)


def duplicar(arq):
    """Mais uma igual a esta, com outro nome. Devolve o arquivo dela."""
    m = Montagem.ler(arq)
    m.nome, m.mexida = nome_livre(m.nome), True
    return m.guardar(_arquivo_novo(m.original))


def renomear(arq, nome):
    """Troca o nome de uma guardada, sem mudar a hora em que ela foi mexida. Devolve o nome com que ficou."""
    m, hora = Montagem.ler(arq), arq.stat().st_mtime_ns
    m.nome, m.mexida = nome_livre(nome, arq), True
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
    return Montagem(report.a, [p["path"] for p in parts], ra, round(A["dur"] * ra),
                    [Pedaco(c["o"], c["e"], c["k"], float(c["b0"] / rb) / veloc) for c in cl],
                    tem={ORIGINAL: A["dur"], **{k: Bs[k]["dur"] / veloc for k in usados}}, faixas=_faixas_pt(usados),
                    veloc=veloc, legendas=getattr(report, "legendas", ()))._tapar_frestas()
