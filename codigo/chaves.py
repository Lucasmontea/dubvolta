"""
chaves — comparação rápida, para quando os vídeos têm os MESMOS frames (a mesma
imagem de origem, na mesma velocidade; muda a compressão, o tamanho, o logo ou o
fps: ver FilaFps, em quadros.py).

Nesse caso o frame certo do português é quase IGUAL ao do original (semelhança
0,99+) e basta olhar poucos lugares, em vez de ler os vídeos inteiros:
  1. lê os quadros-chave de todos os vídeos, os únicos que se decodificam sozinhos.
     Comparados entre si, eles já dizem por onde passa cada trecho, com uma folga
     de meio segundo (_previa);
  2. em cada trecho, uma janela de 1 s do original a cada ~30 s. Um quadro-chave do
     português que aparece dentro dela dá a posição exata, no frame. O caminho por
     esses pontos fica na mesma posição enquanto ela serve (menos cortes);
  3. onde a posição muda, crava o corte no frame, comparando as duas posições;
  4. trechos curtos seguidos e o que ficou sem par são procurados no português
     inteiro, para cobrir tudo com o menor número de clipes.
Se os vídeos não tiverem os mesmos frames, SemPar: o sync_engine usa a varredura
completa (dense.py).
"""
from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import geometry as G
from nucleo import detect_bars
from quadros import FilaFps, ler

JANELA = 30              # frames do original lidos a partir de um quadro-chave
AMOSTRA = 24             # janelas lidas de início, para descobrir o enquadramento
PASSO = 45.0             # segundos entre as janelas de um mesmo trecho
PARECIDO = 0.95          # assinatura mínima para um par ser candidato a mesmo frame
EXATO = 0.97             # assinatura de um par que é o mesmo frame
BOM = 0.90               # comparação fina: a imagem ainda é parecida (outro momento da mesma tomada também passa)
IGUAL = 0.99             # ... é o mesmo frame (nos vídeos mais comprimidos, menos: ver _medir_nivel)
CENA = 0.75              # ... é a mesma cena, mesmo com outra coisa por cima
DUVIDA = 0.996           # ... abaixo disto, olha os frames em volta para ter certeza
NITIDO = 0.004           # pares exatos que diferem mais que isto: talvez o enquadramento esteja uma fração fora
RUIDO = 2e-4             # diferença que a compressão deixa entre dois frames iguais (1 - semelhança)
NEUTRO = 1.5             # os dois frames lisos e com o mesmo brilho (tela preta): não opina
TROCA = 0.6              # custo de trocar de posição no português (uma janela exata vale 1)
FOLGA = 2                # frames: diferença de sincronia que não é salto (não vale um corte)
VOLTA = 4                # frames em volta da posição prevista em que a sincronia é medida
SOLTOS = 5               # frames: diferença que passa logo e não encerra um trecho
MINIMO = 0.3             # segundos: pedaço mais curto que vira clipe
MEDIR = 12.0             # segundos entre as medidas de sincronia de um trecho
CURTO = 30.0             # segundos: trechos seguidos mais curtos que isto podem virar um só
VALE = 1.0               # segundos de imagem errada que já valem um corte a mais
GANHO = 0.02             # ... e mudar de lugar um corte que já existe
AO_LADO = 20.0           # segundos: até onde ele pode ir, atrás do lugar em que a imagem muda
FRACO = 2.0              # ... e um clipe que é só parecido (o original acelerou uma montagem, por exemplo)
ABRIR = 4.0              # ... e abrir um buraco, o mesmo que 4 frames
SOBRA = 2000             # frames do português que a última busca pode ler, no máximo
PERTO = 40.0             # segundos do português entre dois trechos vizinhos que vale ler inteiros atrás do que falta


def _peso(d):
    """Quanto incomoda cada segundo com o português d frames fora do lugar, comparado a um
    segundo de imagem errada: 1 ou 2 frames quase não se notam e não valem um corte."""
    return np.select([d == 0, d <= 1, d <= FOLGA, d <= 8, d <= 15], [0.0, 0.003, 0.03, 0.33, 0.67], 1.0)


class SemPar(Exception):
    """Os vídeos não têm os mesmos frames: não serve a comparação rápida."""


class No:
    """Ponto medido: o frame i do original é o frame i+o do português. g = GOP do original;
    continua = na mesma posição do ponto anterior; certo = só essa sincronia serve."""
    __slots__ = ("g", "i", "o", "continua", "certo")

    def __init__(self, g, i, o, continua):
        self.g, self.i, self.o, self.continua, self.certo = g, int(i), int(o), continua, True


class Trecho:
    """[i0, i1) do original = português na posição o; pontos = [(i, o)] medidos."""

    def __init__(self, i0, i1, pontos):
        self.i0, self.i1, self.pontos = int(i0), int(i1), sorted(set(pontos))
        self.o = self.tot = None                           # posição do clipe inteiro (_assentar)
        self.solto = False                                 # é só parecido (_parecer)

    @property
    def o0(self):
        return self.pontos[0][1]

    @property
    def o1(self):
        return self.pontos[-1][1]

    def maioria(self):
        """A posição que vale por mais tempo dentro do trecho."""
        i = [p[0] for p in self.pontos]
        lim = [self.i0] + [(a + b) / 2 for a, b in zip(i, i[1:])] + [self.i1]
        tempo = {}
        for (_, o), a, b in zip(self.pontos, lim, lim[1:]):
            tempo[o] = tempo.get(o, 0) + b - a
        return max(tempo, key=tempo.get)

    def em(self, i):
        """Posição do português no frame i (a do ponto medido mais próximo)."""
        return min(self.pontos, key=lambda p: abs(p[0] - i))[1]


class Candidato:
    """[i0, i1) do original talvez = português na posição o. bons = [(nota, frame)] dos
    quadros-chave que batem; t = o Trecho, depois de conferido frame a frame; extra = quanto
    ele perde para um par perfeito (em frames errados), para desempatar."""

    def __init__(self, i0, i1, o, bons, t=None, extra=0.0):
        self.i0, self.i1, self.o, self.bons, self.t, self.extra = i0, i1, o, bons, t, extra


class Comparacao:
    igual, duvida = IGUAL, DUVIDA                          # réguas do mesmo frame (_medir_nivel)
    exato, segue, margem = EXATO, PARECIDO, 0.01           # ... e da assinatura dele: um par, um lugar que continua, um empate
    bate = BOM                                             # semelhança a partir da qual um frame serve, em cada etapa
    vale = VALE                                            # segundos de imagem errada que valem um clipe, em cada etapa
    outro_fps = False                                      # os frames não se correspondem um a um (FilaFps)

    def __init__(self, qa, fila, info_a, info_b, cancel=lambda: None, progress=lambda f, m: None, refinar=None,
                 marcas=()):
        """qa = Quadros do original, fila = Fila do português. refinar(geo, pares, ca, cb): mede o
        enquadramento com mais precisão. marcas: frames do original cuja semelhança
        se quer saber depois (nota_em)."""
        self.a, self.b, self.ia, self.ib = qa, fila, info_a, info_b
        self.cancel, self.progress, self.refinar, self.marcas = cancel, progress, refinar, marcas
        self.fps = qa.fps
        self.outro_fps = isinstance(fila, FilaFps)
        self.JB = fila.chaves                              # quadros-chave do português (linha virtual)
        self.kA = np.clip(qa.tempo[qa.kp], 0, None)        # quadro-chave de cada GOP do original
        self.jan: dict[int, tuple] = {}                    # GOP -> janela lida [i0, i1)
        self.anc: dict[int, list] = {}                     # GOP -> [(frame do português, 1º frame do original, notas)]
        self._sims: dict[int, np.ndarray] = {}
        self._testados: set = set()
        self._vistos: set = set()                          # (GOP do original, posição) já conferidos
        self._medidos: set = set()                         # (frame do original, posição) já medidos
        self.medidas: list = []                            # [(frame do original, posições, semelhança em cada uma)]
        self.geo = None
        self.pool = ThreadPoolExecutor(6)

    # ------------------------------------------------------------- leitura
    def _ler(self, pedidos, f0=None, f1=None, msg=None):
        self.cancel()
        pr = (lambda x: self.progress(f0 + (f1 - f0) * x, msg)) if msg else None
        ler(pedidos, self.cancel, pr)

    def _janela(self, g):
        a = int(self.kA[g])
        return a, min(self.a.n, a + JANELA)

    def _ler_janelas(self, gops, extra=(), **k):
        gops = [g for g in sorted(set(gops)) if g not in self.jan]
        for g in gops:
            self.jan[g] = self._janela(g)
        self._ler([(self.a, *self.jan[g]) for g in gops] + list(extra), **k)
        return gops

    def _peso(self, d):
        """_peso(), sem contar o arredondamento quando os fps são diferentes."""
        return _peso(np.maximum(d - self.outro_fps, 0))

    # ------------------------------------------------------------- assinaturas
    def _assinatura(self, frames, lado):
        """(n, S, D): o produto escalar de duas é a semelhança média dos blocos."""
        F, w = G.mini_features(frames, self.geo, lado)
        c = w.sum(axis=2)
        X = F.reshape(F.shape[0], F.shape[1], -1) / np.sqrt(np.maximum(c, 1.0))[:, :, None]
        X[c < w.shape[2] / 2] = 0                          # tela quase lisa: não identifica nada
        return X

    @staticmethod
    def _produto(XB, XA):
        S = None
        for s in range(XB.shape[1]):
            for t in range(XA.shape[1]):
                Y = XB[:, s] @ XA[:, t].T
                S = Y if S is None else np.maximum(S, Y, out=S)
        return S

    def _ancorar(self, gops):
        """Procura os frames das janelas novas entre os quadros-chave do português."""
        gops = [g for g in gops if self.jan[g][1] > self.jan[g][0]]
        if not gops:
            return
        idx = [np.arange(*self.jan[g]) for g in gops]
        ini = np.cumsum([0] + [len(x) for x in idx])[:-1]
        XA = self._assinatura(self.a.pegar(np.concatenate(idx)), "A")
        for g in gops:
            self.anc[g] = []
        for r0 in range(0, len(self.JB), 1024):
            self.cancel()
            S = self._produto(self.XB[r0:r0 + 1024], XA)
            m = np.maximum.reduceat(S, ini, axis=1)
            for r, k in zip(*np.nonzero(m >= PARECIDO)):
                y = S[r, ini[k]:ini[k] + len(idx[k])]
                lo = hi = int(y.argmax())
                while lo > 0 and y[lo - 1] >= y.max() - 0.004:
                    lo -= 1
                while hi < len(y) - 1 and y[hi + 1] >= y.max() - 0.004:
                    hi += 1
                self.anc[gops[k]].append((int(self.JB[r0 + r]), int(idx[k][lo]), y[lo:hi + 1].copy()))

    # ------------------------------------------------------------- enquadramento
    def _enquadrar(self, gops):
        """Escolhe o enquadramento em que mais janelas acham um par exato. SemPar se nenhum serve."""
        am_a = self.a.pegar(self.kA)
        ch = self.b.pegar(self.JB)
        ca, cb = detect_bars(am_a), detect_bars(ch[::max(1, len(ch) // 800)])
        self.conteudo = ca, cb
        cands = G.candidates(ca, cb, self.ia, self.ib)
        cheio = (0.0, 0.0, 1.0, 1.0)
        if (ca, cb) != (cheio, cheio) and abs(G.aspect(cheio, self.ia) / G.aspect(cheio, self.ib) - 1) < 0.02:
            cands.append(G.Geometry(cands[0].name, cheio, cheio, ar=G.aspect(cheio, self.ia)))
        teste = gops[::max(1, len(gops) // 40)]
        idx = [np.arange(*self.jan[g]) for g in teste]
        ini = np.cumsum([0] + [len(x) for x in idx])[:-1]
        I = np.concatenate(idx)
        fa = self.a.pegar(I)

        def medir(geo):
            self.geo = geo
            XB, XA = self._assinatura(ch, "B"), self._assinatura(fa, "A")
            m = np.full(len(teste), -1.0)
            onde = np.zeros((len(teste), 2), np.int64)
            for r0 in range(0, len(ch), 1024):
                S = self._produto(XB[r0:r0 + 1024], XA)
                y = np.maximum.reduceat(S, ini, axis=1)
                r = y.argmax(axis=0)
                for k in np.flatnonzero(y[r, np.arange(len(teste))] > m):
                    m[k] = y[r[k], k]
                    p = ini[k] + int(S[r[k], ini[k]:ini[k] + len(idx[k])].argmax())
                    onde[k] = I[p], self.JB[r0 + r[k]]
            util = np.abs(XA).sum(axis=(1, 2)) > 0
            tem = np.array([util[a:a + len(x)].any() for a, x in zip(ini, idx)])
            return (int((m[tem] >= EXATO).sum()), float(np.mean(np.sort(m[tem])[-10:])) if tem.any() else -1.0,
                    XB, m, onde, int(tem.sum()))
        res = [(medir(g), g) for g in cands]
        (certas, _, XB, m, onde, tot), geo = max(res, key=lambda x: x[0][:2])
        self.geo = geo

        def falta():                                       # quanto falta para os melhores pares serem idênticos
            k = np.argsort(-m)[:max(2, certas)]
            return 1 - float(np.median(G.fine_pares(G.mini_prepare(self.a.pegar(onde[k, 0]), self.geo, "A"),
                                                    G.mini_prepare(self.b.pegar(onde[k, 1]), self.geo, "B"))))
        poucas, antes = certas < 0.25 * max(1, tot), falta()
        if (poucas or antes > NITIDO) and self.refinar:    # recorte um pouco diferente: mede a escala exata
            bons = np.argsort(-m)[:8]
            pares = [(onde[k][0] / self.fps, onde[k][1] / self.fps) for k in bons if m[k] >= 0.6]
            novo = self.refinar(geo, pares, ca, cb) if len(pares) >= 2 else None
            if novo is not None:
                velho = certas, XB, m, onde, tot
                certas, _, XB, m, onde, tot = medir(novo)
                self.geo = novo
                if not poucas and falta() > 0.8 * antes:   # não ficou mais parecido: vale o que já servia
                    self.geo = geo
                    certas, XB, m, onde, tot = velho
        if certas < max(2, 0.15 * tot):
            raise SemPar(f"{certas} de {tot} janelas têm par exato")
        self.XB = XB

    # ------------------------------------------------------------- prévia
    def _previa(self):
        """Por onde o português passa, só com os quadros-chave dos dois lados: self.dica[g] =
        posição aproximada (±20 frames) do quadro-chave g do original."""
        B, JB, n = 10, self.JB, len(self.kA)
        S = np.concatenate([self._produto(self.XB[r:r + 1024], self.XK) for r in range(0, len(JB), 1024)])
        nb = self.b.n // B + 1
        j = np.arange(nb) * B                              # quadro-chave antes e depois de cada ponto do português
        p = np.clip(np.searchsorted(JB, j, "right") - 1, 0, None)
        q = np.minimum(p + 1, len(JB) - 1)
        dp, dq = np.abs(j - JB[p]), np.abs(JB[q] - j)

        def peso(d):                                       # semelhante vale mesmo longe; diferente, só de perto
            d = np.maximum(0, d - 8)
            return np.exp(-d / 60).astype(np.float32), np.exp(-d / 12).astype(np.float32)
        (sp, np_), (sq, nq) = peso(dp), peso(dq)
        nA = int(self.kA[-1]) // B + 1
        val = np.zeros(nA + nb + 1, np.float32)            # val[x]: posição (x - nA) * B
        volta = np.empty((n, len(val)), np.int32)
        ident = np.arange(len(val), dtype=np.int32)
        for g, k in enumerate((self.kA // B).tolist()):
            m = int(val.argmax())
            fica = val >= val[m] - 1.2
            volta[g] = np.where(fica, ident, m)
            val = np.where(fica, val, val[m] - 1.2)
            if self.XK[g].any():
                y = np.clip((S[:, g] - 0.65) / 0.27, -1, 1).astype(np.float32)
                a, b = y[p], y[q]
                a, b = a * np.where(a > 0, sp, np_), b * np.where(b > 0, sq, nq)
                obs = np.where(np.maximum(a, b) > 0, np.maximum(a, b), np.where(dp < dq, a, b))
                x = nA - k                                 # posição do 1º frame do português para este quadro-chave
                val[:x] -= 1
                val[x:x + nb] += obs
                val[x + nb:] -= 1
        x = [int(val.argmax())]
        for g in range(n - 1, 0, -1):
            x.append(int(volta[g][x[-1]]))
        self.dica = (np.array(x[::-1], np.int64) - nA) * B
        alvo = self.kA + self.dica
        r = np.clip(np.searchsorted(JB, alvo), 1, max(1, len(JB) - 1))
        r = np.where(np.abs(JB[r - 1] - alvo) < np.abs(JB[np.minimum(r, len(JB) - 1)] - alvo), r - 1, np.minimum(r, len(JB) - 1))
        self.nota = S[r, np.arange(n)]                     # quão parecido é o quadro-chave de lá
        self.perto = S.max(axis=0)                         # ... e o mais parecido do português inteiro

    def _escolher(self):
        """GOPs do original que vale ler: um a cada PASSO segundos de cada trecho da prévia."""
        out, lim = [], np.r_[0, np.flatnonzero(np.diff(self.dica)) + 1, len(self.dica)]
        for a, b in zip(lim[:-1].tolist(), lim[1:].tolist()):
            ini, fim = int(self.kA[a]), int(self.kA[b]) if b < len(self.kA) else self.a.n
            n = max(1, int(round((fim - ini) / (PASSO * self.fps))))
            parte = np.minimum((self.kA[a:b] - ini) * n // max(1, fim - ini), n - 1)
            for x in range(n):
                g = a + np.flatnonzero(parte == x)
                if len(g):                                 # o mais parecido de cada parte
                    out.append(int(g[self.nota[g].argmax()]))
        return out

    # ------------------------------------------------------------- caminho pelas âncoras
    def _caminho(self):
        """Melhor sequência de posições do português para as janelas lidas: cada
        janela com par exato vale 1, cada troca de posição custa TROCA."""
        nA, F = self.a.n, FOLGA
        val = np.full(nA + self.b.n + 4 * F + 4, -1e9, np.float64)
        dono = np.full(len(val), -1, np.int64)
        base0 = nA + F
        nos, melhor, m_no = [], 0.0, -1
        for g in sorted(self.anc):
            novos = []
            for J, i0, notas in self.anc[g]:
                n = len(notas)
                o_lo = J - (i0 + n - 1)                    # posição do último frame do platô = a menor
                w = np.clip((notas.max() - 0.93) / 0.05, 0, 1) - 4 * (notas.max() - notas[::-1])
                x = o_lo + base0
                v = val[x - F:x + n + F]
                q = dono[x - F:x + n + F]
                fica, quem = v[F:F + n].copy(), q[F:F + n].copy()
                for d in range(1, F + 1):
                    for s in (-d, d):
                        c = v[F + s:F + s + n] - 0.1 * d
                        t = c > fica
                        fica[t], quem[t] = c[t], q[F + s:F + s + n][t]
                troca = melhor - TROCA > fica
                tot = np.where(troca, melhor - (TROCA if m_no >= 0 else 0.0), fica) + w
                pai = np.where(troca, m_no, quem)
                novos.append((x, tot, pai, troca, J, g, w))
            for x, tot, pai, troca, J, g_, w in novos:
                id0 = len(nos)
                nos.extend((g_, J, x + k - base0, float(tot[k]), int(pai[k]), bool(troca[k]), float(w[k]))
                           for k in range(len(tot)))
                sl = slice(x, x + len(tot))
                t = tot > val[sl]
                val[sl] = np.where(t, tot, val[sl])
                dono[sl] = np.where(t, id0 + np.arange(len(tot)), dono[sl])
            for x, tot, *_ in novos:
                k = int(tot.argmax())
                if tot[k] > melhor:
                    melhor, m_no = float(tot[k]), int(dono[x + k])
        out, k = [], m_no
        while k >= 0:
            g, J, o, _, pai, troca, w = nos[k]
            out.append(No(g, J - o, o, not troca and pai >= 0))
            k = pai
        return out[::-1]

    def _exatos(self, nos):
        """Sincronia exata de cada ponto: a comparação fina do quadro-chave com os
        frames da janela, somada ao longo do trecho (num plano parado vários frames
        servem; quem decide são os pontos com movimento)."""
        def curva(no):
            J, i = no.i + no.o, np.arange(*self.jan[no.g])
            return J - i, self._contra(i, J)
        curvas = list(self.pool.map(curva, nos))
        k = 0
        while k < len(nos):
            f = k + 1
            while f < len(nos) and nos[f].continua:
                f += 1
            linha, tot = self._linha(curvas[k:f])
            certo = bool(np.delete(tot, 15).min() > tot[15] + 0.15) and not all(map(self._na_beira, curvas[k:f]))
            for no, o in zip(nos[k:f], linha):
                J, no.certo = no.i + no.o, certo
                if self.jan[no.g][0] <= J - o < self.jan[no.g][1]:
                    no.o, no.i = o, J - o
            k = f
        return nos

    @staticmethod
    def _na_beira(curva):
        """A melhor semelhança está na beira da janela, e ainda subindo: o frame certo pode estar
        fora dela (o português tem poucos quadros-chave, e nenhum caiu ali)."""
        y = np.asarray(curva[1])
        m = int(y.argmax())
        n = y[1:6] if m == 0 else y[-6:-1] if m == len(y) - 1 else y[:0]
        return len(n) > 0 and 1 - y[m] > 5e-4 and float(n.mean()) < y[m] - 0.2 * (1 - y[m])

    @staticmethod
    def _perde(y):
        """Quanto cada semelhança de y perde para a melhor delas (0 a 3). Conta a diferença que
        sobra entre as imagens: num plano quase parado, 0,999 já é bem pior que 0,9999."""
        r = 1.0 - np.clip(y, 0.0, 1.0) + RUIDO
        return np.minimum(3.0, 0.5 * np.log(r / r.min()))

    @staticmethod
    def _linha(curvas, aberta=False):
        """curvas = [(posições, semelhanças)] de pontos seguidos no mesmo trecho. Retorna a
        posição em cada um (só muda quando a imagem obriga) e quanto custaria deslocar
        todas elas de -15 a 15 frames. aberta: se a melhor posição de um ponto está na
        beira das que foram medidas, a certa pode estar além dela."""
        F = 15
        lo = min(int(o.min()) for o, _ in curvas) - F
        m = max(int(o.max()) for o, _ in curvas) - lo + F + 1
        C = np.zeros((len(curvas), m))
        for r, (o, y) in enumerate(curvas):
            if y.max() < BOM:                              # não bate em lugar nenhum: não opina
                continue
            C[r, o - lo] = Comparacao._perde(y)
            a, b = int(o.min()) - lo, int(o.max()) - lo    # posição não medida: não é melhor que a da beira
            C[r, :a] = C[r, a] + 0.002 * np.arange(a, 0, -1) if aberta else max(0.5, C[r, a])
            C[r, b + 1:] = C[r, b] + 0.002 * np.arange(1, m - b) if aberta else max(0.5, C[r, b])
        cus, volta = C[0].copy(), []
        for c in C[1:]:
            b = int(cus.argmin())
            fica = cus <= cus[b] + 2.0
            volta.append(np.where(fica, np.arange(m), b))
            cus = np.where(fica, cus, cus[b] + 2.0) + c
        p = [int(cus.argmin())]
        for v in volta[::-1]:
            p.append(int(v[p[-1]]))
        p = np.array(p[::-1])
        L = np.pad(C, ((0, 0), (F, F)), mode="edge")
        tot = np.array([L[np.arange(len(p)), p + F + d].sum() for d in range(-F, F + 1)])
        return (p + lo).tolist(), tot

    # ------------------------------------------------------------- comparação frame a frame
    def _contra(self, i, J):
        """Semelhança fina de cada frame i do original com o frame J do português."""
        return G.fine_sim(G.mini_prepare(self.a.pegar(i), self.geo, "A"),
                          G.mini_prepare(self.b.pegar([J]), self.geo, "B"))[:, 0]

    def _comparar(self, ia, jb):
        A, B = self.a.pegar(ia), self.b.pegar(jb)
        PA, PB = G.mini_prepare(A, self.geo, "A"), G.mini_prepare(B, self.geo, "B")
        s = np.maximum(G.fine_pares(PA, PB), 0.0)
        if self.outro_fps:                                 # o instante cai entre dois frames do português
            v = self.b.dois(jb)[1]
            k = np.flatnonzero(v >= 0)
            if len(k):
                PV = G.mini_prepare(self.b.pt.pegar(v[k]), self.geo, "B")
                junta = np.minimum if jb.dtype.kind == "f" else np.maximum
                s[k] = junta(s[k], np.maximum(G.fine_pares((PA[0][k], PA[1][k]), PV), 0.0))
            self._perdoar(ia, PA, s)
        lisos = np.maximum(PA[1].sum(axis=2).max(axis=1), PB[1].sum(axis=2).max(axis=1)) < 3
        if lisos.any():
            claro = np.abs(A[lisos].mean(axis=(1, 2)) - B[lisos].mean(axis=(1, 2)))
            s[lisos] = np.where(claro < 12, NEUTRO, 0.0)
        return s

    def _perdoar(self, ia, PA, s):
        """(fps diferentes) Numa cena muito rápida, meio frame de diferença já muda a imagem. Um frame
        do português mais parecido com o do original do que o vizinho dele próprio é o frame certo."""
        k = np.flatnonzero((s >= 0.75) & (s < self.igual))
        if not len(k):
            return
        viz, tem = np.zeros(len(k)), np.zeros(len(k), int)
        for d in (-1, 1):
            q = np.flatnonzero(self.a.tem(ia[k] + d))
            if len(q):
                PV = G.mini_prepare(self.a.pegar(ia[k[q]] + d), self.geo, "A")
                viz[q] = np.maximum(viz[q], G.fine_pares((PA[0][k[q]], PA[1][k[q]]), PV))
                tem[q] += 1
        ok = ((tem == 2) | (viz >= 0.5)) & (s[k] >= viz)   # (num corte, o vizinho de um lado é outra cena)
        s[k[ok]] = self.igual

    def sim(self, o, idx):
        """Semelhança do frame i do original com o frame i+o do português, para
        cada i de idx (nan = um dos dois ainda não foi lido; 0 = não existe)."""
        idx = np.asarray(idx, np.int64)
        arr = self._sims.get(o)
        if arr is None:
            arr = self._sims.setdefault(o, np.full(self.a.n, np.nan, np.float32))
        x = idx[np.isnan(arr[idx])]
        if len(x):
            ok = self.b.existe(x + o)
            arr[x[~ok]] = 0
            x = x[ok]
            x = x[self.a.tem(x) & self.b.tem(x + o)]
            passo = max(8, 240 // (self.XB.shape[1] ** 2 * 4 if self.geo.strip else 1))
            for c in range(0, len(x), passo):
                p = x[c:c + passo]
                arr[p] = self._comparar(p, p + o)
        return arr[idx]

    # ------------------------------------------------------------- tarefas em paralelo
    # Cada tarefa é um gerador: quando precisa de frames, faz yield dos pedidos. As
    # tarefas andam juntas e os pedidos de todas viram uma leitura só por vídeo.
    def _juntas(self, tarefas):
        res, vivas = [None] * len(tarefas), list(enumerate(tarefas))

        def passo(kg):
            try:
                return kg, next(kg[1])
            except StopIteration as fim:
                res[kg[0]] = fim.value
                return None
        while vivas:
            self.cancel()
            r = [x for x in self.pool.map(passo, vivas) if x]
            vivas = [kg for kg, _ in r]
            self._ler([p for _, ped in r for p in ped])
        return res

    @staticmethod
    def _t_par(*gs):
        """Tarefa que faz várias ao mesmo tempo; retorna a lista dos resultados."""
        res, vivas = [None] * len(gs), list(enumerate(gs))
        while vivas:
            ped, resta = [], []
            for k, g in vivas:
                try:
                    ped += next(g)
                    resta.append((k, g))
                except StopIteration as fim:
                    res[k] = fim.value
            vivas = resta
            if vivas:
                yield ped
        return res

    def _perto(self, j):
        """Os frames do português em volta de j, só os do mesmo GOP: ler o anterior custa caro."""
        g = self.b.gop(j)
        return (max(j - VOLTA, g[0]), min(j + VOLTA + 1, g[1])) if g else (j, j + 1)

    def _t_testar(self, o, i):
        """O frame i do original bate na posição o? Mede a semelhança em volta dela e, se a
        melhor está na beira do que foi olhado, continua para aquele lado. Guarda
        tudo em self.medidas. Retorna a posição certa, ou None."""
        a, b = self._perto(i + o)
        a, b = a - i - o, b - 1 - i - o
        yield [(self.a, i, i + 1)] + self.b.pedir(i + o + a, i + o + b + 1)
        for _ in range(4):
            d = np.arange(a, b + 1)
            y = np.array([self.sim(o + int(x), [i])[0] for x in d])
            m = int(y.argmax())
            if b - a < 2 or not BOM <= y[m] < NEUTRO or y[m] < y[-a] + 0.004 or 0 < m < len(y) - 1:
                break
            a, b = (a - 12, b) if m == 0 else (a, b + 12)
            yield self.b.pedir(i + o + a, i + o + b + 1)
        if b - a >= 2 and BOM <= y.max() < NEUTRO:
            self.medidas.append((i, o + d, y))
        if self.sim(o, [i])[0] >= BOM:
            return o
        novo = yield from self._t_desvio(o, i, i + 1, 1)
        return novo and novo[0]

    def _t_alinhar(self, o, a, b, R=30):
        """Sincronia exata dos frames [a, b) do original perto da posição o: a
        sequência inteira contra o português em ±R frames. None se não bate."""
        for R in (R, 3 * R):
            yield [(self.a, a, b)] + self.b.pedir(a + o - R, b + o + R)
            i, j = np.arange(a, b), np.arange(a + o - R, b + o + R)
            vale = self.b.existe(j)
            Y = np.zeros((len(i), len(j)), np.float32)
            if vale.any():
                Y[:, vale] = G.fine_sim(G.mini_prepare(self.a.pegar(i), self.geo, "A"),
                                        G.mini_prepare(self.b.pegar(j[vale]), self.geo, "B"))
            k = np.arange(len(i))
            D = np.array([np.maximum(Y[k, k + d], 0) for d in range(2 * R + 1)])
            if D.mean(axis=1).max() < BOM:
                return None
            perde = self._perde(D).mean(axis=1)
            if 2 < perde.argmin() < 2 * R - 2 or perde.min() > perde[R] - 0.05:
                break                                      # (na beira: a certa pode estar mais longe)
        bons = np.flatnonzero(perde <= perde.min() + 0.03)  # plano parado: fica o mais perto do que já se tinha
        return o + int(bons[np.abs(bons - R).argmin()]) - R

    def _t_desvio(self, o, x, lim, passo):
        """O frame x não bate na posição o. São só uns frames soltos (um fade, um logo), ou o
        português perdeu ou repetiu um ou dois frames aqui e daí em diante continua
        batendo? Retorna (posição, frame de onde continuar), ou None."""
        i = x + passo * np.arange(max(1, min(SOLTOS + 3, abs(lim - x))))
        i = i[(i >= 0) & (i < self.a.n)]
        yield [(self.a, int(i.min()), int(i.max()) + 1)] + self.b.pedir(int(i.min()) + o - FOLGA,
                                                                       int(i.max()) + o + FOLGA + 1)
        bate = self.sim(o, i) >= self.bate
        for k in range(1, len(i) - 2):
            if bate[k:k + 3].all():
                return o, int(i[k])
        for d in range(1, FOLGA + 1):
            for s in (d, -d):
                e = self.sim(o + s, i[:3])
                if e.min() >= self.bate and e.max() < NEUTRO:
                    return o + s, int(i[0])
        return None

    def _t_fim(self, o, g, lim, passo, dicas=()):
        """Até onde a posição o continua batendo a partir do frame g (que bate),
        andando para a frente (passo 1) ou para trás (-1), sem chegar a lim. dicas:
        quadros-chave do original entre os quais a troca deve estar.
        Retorna (1º frame que não bate ou lim, posição ali, pontos medidos)."""
        pontos, ponta = [], True
        dicas = [x for x in dicas if (x - g) * passo > 0 and (lim - x) * passo > 0]
        if dicas:
            yield [p for x in dicas for p in self.b.pedir(x + o, x + o + 1)]
        for _ in range(80):
            i = np.arange(g + passo, lim, passo)
            if not len(i):
                break
            E = self.sim(o, i)
            ruim = np.flatnonzero(E < self.bate)           # (nan = ainda não lido: não conta)
            f = int(ruim[0]) if len(ruim) else len(i)
            bom = np.flatnonzero(E[:f] >= self.bate)
            ini = int(bom[-1]) + 1 if len(bom) else 0
            r = i[ini:f][np.isnan(E[ini:f])]               # entre o último que bate e o primeiro que não bate
            if not len(r):
                if f == len(i):
                    break
                novo = yield from self._t_desvio(o, int(i[f]), lim, passo)
                if novo is None:
                    return int(i[f]), o, pontos
                if novo[0] != o:
                    pontos.append((novo[1], novo[0]))
                (o, g), ponta = novo, True
                continue
            lo, hi, x = int(r.min()), int(r.max()), int(r[-1])
            k0, k1 = np.searchsorted(self.kA, [lo, hi + 1])
            if k1 > k0:                                    # testa num quadro-chave do meio, que já foi lido
                x = int(self.kA[(k0 + k1) // 2])
                yield self.b.pedir(x + o, x + o + 1)
            elif ponta or not self.a.tem(np.arange(lo, hi + 1)).all():
                # se o último antes do que não bate servir, acabou. (O que não bate pode aparecer antes de
                # onde já se tinha chegado: daquele pedaço para trás o original ainda não foi lido)
                ponta = False
                yield [(self.a, lo, hi + 1)] + self.b.pedir(x + o, x + o + 1)
            else:                                          # nos cortes de cena; se nenhum resolver, tudo
                cs = [c for c in self._cenas(lo, hi + 1).tolist()[:4] if np.isnan(self.sim(o, [c - 1, c])).any()]
                yield [p for c in cs for p in self.b.pedir(c - 1 + o, c + 1 + o)] or self.b.pedir(lo + o, hi + o + 1)
        return lim, o, pontos

    def _custo(self, o, i, fade, bate=None):
        """Quanto custa mostrar os frames i (seguidos) na posição o; deixar sem imagem custa 1.
        fade: onde o original está apagado (fade até o preto no corte), continuar na
        mesma cena não é mostrar a imagem errada. bate = um dos frames, que se sabe que
        bate: entre dois clipes, cortar uns frames antes ou depois na mesma cena incomoda
        menos do que piscar a imagem de outra (mas não vale invadir um buraco)."""
        E = self.sim(o, i)
        c = np.where(np.isnan(E), 2.0, np.where(E >= NEUTRO, 0.0, np.minimum(2.0, 10 * (1 - np.minimum(E, 1.0)))))
        if self.bate > BOM:                                # ainda procurando o mesmo frame: o parecido não serve
            c = np.where(E < self.bate, np.maximum(c, 1.2), c)
        if fade:
            c = np.where(self._apagado(i) & self.b.existe(i + o), np.minimum(c, 0.3), c)
        x = np.flatnonzero(self.b.existe(i + o) & self.b.tem(i + o)) if bate is not None and (c > 1).any() else []
        if len(x) and bate in i[x]:
            X = self._assinatura(self.b.pegar(i[x] + o), "B")
            muda = (X[1:] * X[:-1]).sum(axis=2).max(axis=1) < 0.7
            muda |= np.diff(x) > 1
            cena = np.r_[0, np.cumsum(muda)]
            mesma = x[(cena == cena[i[x] == bate][0]) & (np.abs(i[x] - bate) <= 4)]
            c[mesma] = np.minimum(c[mesma], 1.2)
        return c

    def _apagado(self, i):
        """Frames do original (já lidos) que estão pretos ou quase, sem imagem."""
        out = np.zeros(len(i), bool)
        t = self.a.tem(i)
        if t.any():
            f = self.a.pegar(i[t])
            out[t] = G.mini_prepare(f, self.geo, "A")[1].sum(axis=2).max(axis=1) < 3
            out[t] &= f.mean(axis=(1, 2)) < 40
        return out

    def _t_decidir(self, e, o1, s, o2, lo, hi):
        """Corte entre a posição o1 (que bate até e) e a o2 (que bate a partir de s).
        Se as duas batem num pedaço, corta onde a soma encaixa melhor; se sobra um
        buraco, vê se é só um frame ou outro diferente. Retorna (fim de o1, começo de o2)."""
        X = 90
        z0, z1 = max(lo, min(e, s) - 2), min(hi, max(e, s) + 2)
        for volta in range(5):
            if s <= e:
                yield [(self.a, z0, z1)] + self.b.pedir(z0 + o1, z1 + o1) + self.b.pedir(z0 + o2, z1 + o2)
            else:
                p, q = min(z1, e + X), max(z0, s - X)      # buraco grande: só perto de cada ponta
                yield ([(self.a, z0, p), (self.a, q, z1)] + self.b.pedir(z0 + o1, p + o1)
                       + self.b.pedir(q + o2, z1 + o2))
            if z1 <= z0:
                return e, max(e, s)
            i = np.arange(z0, z1)
            fade = s - e <= self.fps
            c1 = self._custo(o1, i, fade, max(z0, min(e, s) - 1))
            c2 = self._custo(o2, i, fade, min(z1 - 1, max(e, s)))
            if s > e:
                c1[i >= e + X], c2[i < s - X] = 2.0, 2.0
            C1 = np.r_[0.0, np.cumsum(c1)]                 # C1[k]: o1 mostra os k primeiros
            C2 = np.r_[0.0, np.cumsum(c2[::-1])][::-1]     # C2[k]: o2 mostra de k em diante
            k = np.arange(len(i) + 1)
            junto = C1 + C2
            bons = np.flatnonzero(junto <= junto.min() + 0.05)
            a = b = int(bons[-1])                          # empate: continua na posição anterior
            u, v = C1 - k, C2 + k
            mu = np.minimum.accumulate(u)
            c = int((mu + v).argmin())
            if mu[c] + v[c] + ABRIR < junto[a] - 1e-6:     # vale mais deixar um pedaço sem par
                a, b, bons = int(np.flatnonzero(u[:c + 1] <= mu[c] + 1e-6)[-1]), c, [c]
            n = 8 << volta                                 # o melhor é a beira do que foi olhado? olha mais para lá
            if a == 0 and z0 > lo:
                z0 = max(lo, z0 - n)
            elif b == len(i) and len(bons) == 1 and z1 < hi:
                z1 = min(hi, z1 + n)
            else:
                break
        return int(i[0]) + a, int(i[0]) + b

    def _cenas(self, a, b):
        """Frames de (a, b), já lidos, em que o original muda de cena."""
        i = np.arange(a, b)
        X = self._assinatura(self.a.pegar(i), "A")
        tem = np.abs(X).sum(axis=(1, 2)) > 0
        s = (X[1:] * X[:-1]).sum(axis=2).max(axis=1)
        return i[1:][(s < 0.6) & (tem[1:] | tem[:-1])]

    def _t_corte(self, n1, n2, meio=None):
        """Troca entre dois pontos medidos (i, o) vizinhos. meio = (primeiro, último) dos frames
        que não batem em nenhum dos dois. Retorna (fim de um, começo do outro, pontos de um,
        pontos do outro)."""
        (i1, o1), (i2, o2) = n1, n2
        dicas = ()
        g = np.flatnonzero((self.kA > i1) & (self.kA <= i2))
        if meio is None and len(g) and abs(o1 - o2) > 40:  # a prévia diz em que quadro-chave a posição muda
            outro = np.abs(self.dica[g] - o2) < np.abs(self.dica[g] - o1)
            x = int(np.argmin([np.count_nonzero(outro[:c]) + np.count_nonzero(~outro[c:]) for c in range(len(g) + 1)]))
            k0 = max(i1, int(self.kA[g[x - 1]])) if x else i1
            if x < len(g):
                # quase sempre a troca cai num corte de cena, que é um quadro-chave do original (k):
                # basta a posição 1 servir até k-1 e a 2 servir a partir de k
                k = int(self.kA[g[x]])
                yield ([(self.a, k0, k + 1)] + self.b.pedir(k - 1 + o1, k + VOLTA + o1)
                       + self.b.pedir(k + o2, k + o2 + VOLTA + 1))
                a, b = self.sim(o1, [k - 1, k]), self.sim(o2, [k])
                if a[0] >= self.bate and b[0] >= self.bate and a[1] < self.bate:
                    return k, k, [(k - 1, o1)], [(k, o2)]
                if a[0] < self.bate and b[0] >= self.bate:  # a troca foi antes: num corte de cena dentro do GOP?
                    cs = self._cenas(k0, k)[:4].tolist()
                    yield [x for c in cs for x in self.b.pedir(c - 1 + o1, c + 1 + o1) + self.b.pedir(c + o2, c + o2 + 1)]
                    for c in cs:
                        a, b = self.sim(o1, [c - 1, c]), self.sim(o2, [c])
                        if a[0] >= self.bate and b[0] >= self.bate and a[1] < self.bate:
                            return c, c, [(c - 1, o1)], [(c, o2)]
                dicas = [k0, k]
        (e, oe, p1), (s, os_, p2) = yield from self._t_par(
            self._t_fim(o1, i1, i2 if meio is None else meio[0], 1, dicas),
            self._t_fim(o2, i2, i1 if meio is None else meio[1], -1, dicas))
        e, s = yield from self._t_decidir(e, oe, s + 1, os_, i1 + 1, i2)
        return e, s, p1, p2

    # ------------------------------------------------------------- buracos
    def _t_frames(self, e, s, vazios):
        """Lê os vazios (pedaços sem par) do original em [e, s). Retorna os frames de
        [e, s) já lidos que têm imagem e a assinatura deles."""
        ped = []
        for a, b in vazios:
            if b - a <= 60 * self.fps:
                ped.append((self.a, a, b))
            else:                                          # muito longo: só as janelas dos quadros-chave
                ped += [(self.a, *self._janela(g)) for g in np.flatnonzero((self.kA >= a) & (self.kA < b))]
        yield ped
        I = np.arange(e, s)
        I = I[self.a.tem(I)]
        XA = self._assinatura(self.a.pegar(I), "A")
        util = np.abs(XA).sum(axis=(1, 2)) > 0
        return I[util], XA[util]

    def _todos(self, XA):
        """Cada quadro-chave do português contra os frames dados do original."""
        return np.concatenate([self._produto(self.XB[r:r + 1024], XA) for r in range(0, len(self.XB), 1024)])

    def _t_cobrir(self, e, s, ant, prox, tem):
        """Cobre [e, s) do original com o menor número de clipes. ant e prox são os trechos
        longos dos lados (ou None) e tem os que já existem no meio. Uma vinheta, por
        exemplo, se repete em vários pontos do português: vale o lugar em que ela aparece
        inteira. Retorna (fim de ant, trechos, começo de prox)."""
        lim = [e] + [x for t in tem for x in (t.i0, t.i1)] + [s]
        I, XA = yield from self._t_frames(e, s, [(a, b) for a, b in zip(lim[::2], lim[1::2]) if b - a >= MINIMO * self.fps])
        cands = [Candidato(t.i0, t.i1, None, [], t) for t in tem]
        if len(I) >= 5:
            S = self._todos(XA)
            for o in self._lugares(S, self.JB, I, 24):
                k = np.flatnonzero((self.JB - o >= e) & (self.JB - o < s))
                de, bons = e, []
                for r, f in zip(k.tolist(), (self.JB[k] - o).tolist()):
                    c0, c1 = np.searchsorted(I, [f - 3, f + 4])
                    nota = float(S[r, c0:c1].max(initial=0))
                    if nota >= min(PARECIDO, self.exato):
                        bons.append((nota, f))
                    elif nota < self.segue and (c1 > c0 or self.XB[r].any()):    # (os dois sem imagem: não diz nada)
                        cands += [Candidato(de, f, o, bons)] if bons else []
                        de, bons = f + 1, []
                cands += [Candidato(de, s, o, bons)] if bons else []
            cands = [c for c in cands if c.t or c.i1 - c.i0 >= MINIMO * self.fps]
        lados = []
        for t, i, lim, passo in ((ant, e - 1, s, 1), (prox, s, e - 1, -1)):
            lados.append(self._t_fim(t.o1 if passo > 0 else t.o0, i, lim, passo) if t else self._t_nada((e, 0, [])
                         if passo > 0 else (s - 1, 0, [])))
        (fa, oa, pa), (cp, op, pp) = yield from self._t_par(*lados)
        cp, lados = cp + 1, (oa if ant else None, op if prox else None)
        for _ in range(12):
            esc = self._menor(cands, fa, cp, *lados)
            falta = [c for c in esc if c.t is None]        # ainda é estimativa: confirma frame a frame
            if not falta:
                break
            for c in list(falta):                          # e, junto, os que seriam os próximos a testar
                n = 0.85 * (c.i1 - c.i0)
                falta += [x for x in cands if x.t is None and not any(x is y for y in falta)
                          and min(x.i1, c.i1) - max(x.i0, c.i0) >= n][:3]
            res = yield from self._t_par(*[self._t_trecho(*self._afinar(c.o, c.bons), e, s) for c in falta])
            for c, t in zip(falta, res):
                cands = [x for x in cands if x is not c]
                a, b = (t.i0, t.i1) if t else (max(c.bons)[1],) * 2
                if t and b - a >= MINIMO * self.fps:
                    cands.append(Candidato(a, b, c.o, [], t, min(3.0, self._defeito(t))))
                for x, y in ((c.i0, a), (b, c.i1)):        # o mesmo lugar ainda pode servir antes ou depois
                    bons = [q for q in c.bons if x <= q[1] < y and q[1] != max(c.bons)[1]]
                    if bons and y - x >= MINIMO * self.fps:
                        cands.append(Candidato(x, y, c.o, bons))
        else:
            esc = self._menor([c for c in cands if c.t], fa, cp, *lados)
        ts = [c.t for c in esc]
        fila = ([Trecho(e - 1, fa, [(e - 1, ant.o1)] + pa)] if ant else []) + ts + (
            [Trecho(cp, s + 1, pp + [(s, prox.o0)])] if prox else [])
        cortes = yield from self._t_par(*[self._t_decidir(u.i1, u.o1, v.i0, v.o0, u.i0 + 1, v.i1 - 1)
                                          for u, v in zip(fila, fila[1:])])
        ini = [t.i0 for t in fila[:1]] + [c[1] for c in cortes]
        fim = [c[0] for c in cortes] + [t.i1 for t in fila[-1:]]
        novos = []
        for t, i0, i1 in zip(fila, ini, fim):
            p = [x for x in t.pontos if i0 <= x[0] < i1] or [min(t.pontos, key=lambda x: abs(x[0] - i0))]
            novos.append(Trecho(i0, i1, p))
        a = novos.pop(0) if ant else None
        p = novos.pop() if prox else None
        return (a.i1 if a else e), [t for t in novos if t.i1 - t.i0 >= MINIMO * self.fps], (p.i0 if p else s)

    @staticmethod
    def _t_nada(x):
        return x
        yield

    def _defeito(self, t):
        """Quanto o trecho perde para um par perfeito, em frames errados: a diferença que sobra na
        imagem e a sincronia que anda no meio dele."""
        i = np.arange(t.i0, t.i1)
        E = self.sim(t.o0, i)
        E = E[~np.isnan(E) & (E < NEUTRO)]
        o = t.maioria()
        lim = [t.i0] + [(a[0] + b[0]) / 2 for a, b in zip(t.pontos, t.pontos[1:])] + [t.i1]
        anda = sum((b - a) * float(self._peso(abs(p[1] - o))) for p, a, b in zip(t.pontos, lim, lim[1:]))
        return anda + (float(np.mean(1 - E)) * len(i) if len(E) else 0.0)

    def _menor(self, cands, fa, cp, oa=None, op=None):
        """A sequência mais barata de candidatos. fa: até onde vai o trecho longo anterior; cp: de onde
        o seguinte já serve; oa, op: as posições deles. Voltar à mesma posição custa menos: se o
        pedaço do meio for só parecido (um letreiro), os dois lados acabam num clipe só."""
        def vazio(x):                                      # (mais curto que VALE, os vizinhos fecham: ver _completar)
            return max(0.0, x) + (ABRIR if x >= self.vale * self.fps else 0.0)

        def volta(a, b):
            return 0.5 * self.vale * self.fps if a is not None and b is not None and abs(a - b) <= FOLGA else 0.0
        cs = sorted(cands, key=lambda c: (c.i0, c.i1))
        de, ate = [c.t.o0 if c.t else c.o for c in cs], [c.t.o1 if c.t else c.o for c in cs]
        custo, pai = [], []
        for k, c in enumerate(cs):
            m, q = vazio(c.i0 - fa) - volta(oa, de[k]), -1
            for j in range(k):
                x = custo[j] + vazio(c.i0 - cs[j].i1) - volta(ate[j], de[k]) if cs[j].i1 < c.i1 else m
                if x < m:
                    m, q = x, j
            custo.append(m + self.vale * self.fps + c.extra - (0.01 if c.t else 0))    # empate: o que já foi conferido
            pai.append(q)
        fins = [vazio(cp - fa)] + [custo[k] + vazio(cp - c.i1) - volta(ate[k], op) for k, c in enumerate(cs)]
        k, out = int(np.argmin(fins)) - 1, []
        while k >= 0:
            out.append(cs[k])
            k = pai[k]
        return out[::-1]

    def _t_buraco(self, e, s, sobra, u=None, v=None, prof=0):
        """Nenhum quadro-chave do português cai em [e, s). Procura primeiro entre os vizinhos u e v:
        quem tira uns segundos de uma cena, e logo depois mais uns, deixa no meio um pedaço curto
        que no português está ali. Depois, nos GOPs ao lado dos quadros mais parecidos.
        sobra = [quantos frames pode haver entre os vizinhos, quantos ainda pode ler nos GOPs
        parecidos], só deste buraco: o resultado não pode depender de qual tarefa anda primeiro."""
        if s - e < self.vale * self.fps or prof >= 4:
            return []
        I, XA = yield from self._t_frames(e, s, [(e, s)])
        if len(I) < 5:                                     # tela preta ou lisa: não há o que procurar
            return []
        t, meio = None, s + v.o0 - e - u.o1 if u and v else 0
        if s - e <= meio <= sobra[0]:
            t = yield from self._t_achar(e, s, I, XA, [(e + u.o1, s + v.o0)])
        if t is None and sobra[1] > 0:
            t = yield from self._t_achar(e, s, I, XA, self._parecidos(e, s, XA, sobra))
        if t is None:
            return []
        antes = yield from self._t_buraco(e, t.i0, sobra, u, t, prof + 1)
        depois = yield from self._t_buraco(t.i1, s, sobra, t, v, prof + 1)
        return antes + [t] + depois

    def _parecidos(self, e, s, XA, sobra):
        """GOPs do português [(começo, fim), ...] ao lado dos quadros-chave mais parecidos com [e, s)."""
        cabe, resta = min(s - e, int(1.5 * self.fps)), sobra[1]
        m = self._todos(XA).max(axis=1)
        viz = np.maximum(m, np.r_[m[1:], 0])               # nota do GOP: a do começo ou a do seguinte
        out = []
        for r in np.argsort(-viz):
            if viz[r] < 0.5 or resta <= 0:
                break
            a, b = self.b.gop(int(self.JB[r])) or (0, 0)
            if b - a < cabe or b - a > 40 * self.fps:      # num GOP curto, um quadro-chave cairia no buraco
                continue
            resta, sobra[1] = resta - (b - a), sobra[1] - (b - a)
            out.append((a, b))
        return out

    def _t_achar(self, e, s, I, XA, faixas):
        """O trecho mais longo de [e, s) que existe nestas faixas de frames do português, ou None."""
        if not faixas:
            return None
        yield [p for a, b in faixas for p in self.b.pedir(a, b)]
        J = np.unique(np.concatenate([np.arange(a, b) for a, b in faixas]))
        J = J[self.b.existe(J)]
        if not len(J):                                     # (só o vazio entre dois arquivos)
            return None
        S = np.concatenate([self._produto(self._assinatura(self.b.pegar(J[c:c + 1000]), "B"), XA)
                            for c in range(0, len(J), 1000)])
        achar = []
        for o in self._lugares(S, J, I, 6, BOM):           # (num azulejo ou grade, a assinatura do mesmo frame cai)
            k = np.flatnonzero((J - o >= e) & (J - o < s))
            k = k[np.unique(np.linspace(0, len(k) - 1, 8).astype(int))]
            bons = [(float(S[r, a:b].max()), f) for r, f in zip(k.tolist(), (J[k] - o).tolist())
                    for a, b in [np.searchsorted(I, [f - 3, f + 4])] if b > a]
            if bons:
                achar.append(self._t_trecho(*self._afinar(o, bons), e, s))
        achados = yield from self._t_par(*achar)
        achados = [t for t in achados if t is not None and t.i1 - t.i0 >= self.vale * self.fps]
        return max(achados, key=lambda t: t.i1 - t.i0, default=None)

    def _lugares(self, S, J, I, n, piso=1.0):
        """Lugares do português onde aparecem frames I do original, pelos pares exatos de
        S (frames J do português x I): posições aproximadas, n no máximo. Primeiro os que servem
        para o pedaço mais longo ainda sem lugar: uma vinheta que se repete vinte vezes não
        tira a vez de um plano curto que só existe num ponto."""
        teto = S.max(initial=0) if self.igual >= IGUAL else S.max(axis=0, initial=0)    # (comprimido: varia de cena para cena)
        r, c = np.nonzero(S >= np.maximum(min(piso, self.exato), teto - self.margem))
        if not len(r):
            return []
        o = J[r] - I[c]
        q = np.argsort(o, kind="stable")
        o, r, c = o[q], r[q], c[q]
        # um grupo = um lugar do português (num plano parado ele encaixa com vários deslocamentos)
        lugares = []
        for g in np.split(np.arange(len(o)), np.flatnonzero(np.diff(o) > 15) + 1):
            v = S[r[g], c[g]]
            q = g[np.lexsort((-v, r[g]))]                  # o melhor par de cada frame do português
            q = q[np.r_[True, np.diff(r[q]) != 0]]
            i = np.sort(I[c[q]])
            longe = np.flatnonzero(np.diff(i) > 3 * JANELA)    # (entre dois pares próximos, o lugar também serve)
            partes = [np.arange(a // 15, b // 15 + 1) for a, b in zip(i[np.r_[0, longe + 1]], i[np.r_[longe, len(i) - 1]])]
            lugares.append((int(i[-1] - i[0]) + 10 * min(len(q), 30), int(np.median(o[q])), np.concatenate(partes)))
        falta, out = np.full(int(I.max()) // 15 + 1, 3), []    # cada pedaço pede três lugares: algum pode não se confirmar
        while lugares and len(out) < n:
            k = max(range(len(lugares)), key=lambda k: (15 * np.count_nonzero(falta[lugares[k][2]] > 0), lugares[k][0]))
            falta[lugares[k][2]] -= 1
            out.append(lugares.pop(k)[1])
        return out

    def _afinar(self, o, bons):
        """Sincronia exata em volta da posição aproximada o: cada frame do português que bate
        contra os frames já lidos do original em volta; vale a que serve melhor para
        todos. bons = [(nota, frame do original)]. Retorna (posição, um frame que bate nela)."""
        R, curvas, J = 20, [], []
        for _, f in sorted(bons)[::-1][:8]:
            i = f + np.arange(-R, R + 1)
            i = i[(i >= 0) & (i < self.a.n)]
            i = i[self.a.tem(i)]
            if len(i):
                curvas.append((f + o - i, self._contra(i, f + o)))
                J.append(f + o)
        lo = o - R
        soma = np.zeros(2 * R + 1)
        for x, y in curvas:
            c = np.full(2 * R + 1, 0.5)                    # posição não medida: quase não opina
            c[x - lo] = self._perde(y)
            soma += c
        perto = np.argsort(np.abs(np.arange(-R, R + 1)), kind="stable")
        d = next(int(k) for k in perto if soma[k] <= soma.min() + 0.03)    # empate: a mais perto da que já se tinha
        falta = [y.max() - y[x - lo == d].max(initial=-1) for x, y in curvas]
        return lo + d, J[int(np.argmin(falta))] - (lo + d)

    def _t_trecho(self, o, i, e, s):
        """O maior trecho dentro de [e, s) em volta do frame i na posição o (None se não se confirma)."""
        i = min(max(i, e), s - 1)                          # (_afinar pode ter levado i para fora do buraco)
        a, b = max(e, i - 4), min(s, i + 5)
        yield [(self.a, a, b)] + self.b.pedir(a + o, b + o)
        E = self.sim(o, np.arange(a, b))
        if E[i - a] < self.bate or E[i - a] >= NEUTRO or (E >= self.bate).mean() < 0.5:
            return None
        (f, of, p1), (c, oc, p2) = yield from self._t_par(self._t_fim(o, i, s, 1), self._t_fim(o, i, e - 1, -1))
        E = self.sim(o, np.arange(c + 1, f))
        E = E[~np.isnan(E)]                                # (só o que foi lido) quase tudo tem que bater mesmo
        if ((E >= self.bate) & (E < NEUTRO)).mean() < 0.5:
            return None
        return Trecho(c + 1, f, [(i, o)] + p1 + p2)

    # ------------------------------------------------------------- etapas
    def _procurar(self):
        """Lê janelas até toda troca de posição ficar explicada."""
        for volta in range(24):
            nos = self._exatos(self._caminho())
            if volta == 0:
                self._mesma_velocidade(nos)
            novos = self._faltam(nos)
            if novos:
                self.progress(0.42 + 0.01 * min(volta, 10), "Cercando os pontos em que o português muda de lugar…")
                self._ancorar(self._ler_janelas(novos))
            elif not self._validar(nos):
                break
        return nos

    def _mesma_velocidade(self, nos):
        """SemPar se o português corre mais rápido ou mais devagar que o original: a posição
        anda sempre para o mesmo lado de um ponto medido para o outro, e nenhum clipe serviria por
        muito tempo. (Cenas cortadas e frames perdidos também mudam a posição, mas só ali.)"""
        d = np.array([b.o - a.o for a, b in zip(nos, nos[1:])], float)
        t = np.array([b.i - a.i for a, b in zip(nos, nos[1:])], float)
        vale = (t >= 5 * self.fps) & (np.abs(d) <= 0.1 * t)
        if np.count_nonzero(vale) >= 5 and max(np.mean(d[vale] > 0), np.mean(d[vale] < 0)) >= 0.7:
            v = 1 + float(np.median(d[vale] / t[vale]))
            raise SemPar(f"o português corre a {v * 100:.1f}% da velocidade do original")

    def _faltam(self, nos):
        """GOPs do original que ainda vale ler: entre dois pontos de posições diferentes,
        enquanto a prévia não explicar a troca."""
        lidos = np.array(sorted(self.jan))
        novos, pontas = set(), [None] + nos + [None]
        for a, b in zip(pontas, pontas[1:]):
            g1, g2 = a.g if a else -1, b.g if b else len(self.kA)
            if g2 - g1 < 2:
                continue
            g = np.arange(g1 + 1, g2)
            if a and b and b.continua:                     # mesma posição dos dois lados
                if a.o == b.o or b.i - a.i < 8 * self.fps:
                    continue                               # (se mudou um frame ou dois, descobre onde)
            elif not (a and b and abs(a.o - b.o) <= 60):   # (duas posições quase iguais: a prévia não separa)
                da = np.abs(self.dica[g] - a.o) <= 40 if a else np.zeros(len(g), bool)
                db = np.abs(self.dica[g] - b.o) <= 40 if b else np.zeros(len(g), bool)
                na, nb = int(np.cumprod(da).sum()), int(np.cumprod(db[::-1]).sum())
                if na + nb >= len(g):
                    continue
                g1, g2 = g1 + na, g2 - nb
            x = np.r_[g1, lidos[(lidos > g1) & (lidos < g2)], g2]
            for u, v in zip(x[:-1].tolist(), x[1:].tolist()):
                if v - u <= 3:
                    novos.update(y for y in range(u + 1, v) if y not in self.jan)
                else:
                    t = (self.kA[max(u, 0)] + self.kA[min(v, len(self.kA) - 1)]) / 2
                    novos.add(u + 1 + int(np.abs(self.kA[u + 1:v] - t).argmin()))
        return novos

    def _validar(self, nos):
        """Confirma com frames seguidos os trechos em que mais de uma sincronia serve ou
        apoiados num ponto só. True se alguma âncora mudou."""
        testes, k = [], 0
        while k < len(nos):
            f = k + 1
            while f < len(nos) and nos[f].continua:
                f += 1
            no = nos[(k + f) // 2]
            if not no.certo and (no.g, no.o) not in self._testados:
                testes.append(no)
            k = f
        self._testados.update((no.g, no.o) for no in testes)
        mudou = False
        for no, certo in zip(testes, self._juntas([self._t_alinhar(no.o, *self.jan[no.g]) for no in testes])):
            if certo != no.o:                              # a medida de um quadro só estava errada
                fora = [x for x in self.anc[no.g] if not (
                    x[0] - x[1] - len(x[2]) + 1 - FOLGA <= no.o <= x[0] - x[1] + FOLGA)]
                self.anc[no.g] = fora
                if certo is not None:
                    self._testados.add((no.g, certo))
                    fora.append((no.i + certo, no.i, np.array([1.0], np.float32)))
                mudou = True
        return mudou

    def _medir_nivel(self, nos):
        """Quanto o MESMO frame difere de uma versão para a outra (compressão, logo), medido nos
        pontos achados. Outro momento da mesma tomada é parecido (0,95 a 0,99), mas não tanto.
        Retorna os pontos em que o frame é mesmo igual."""
        erro = 1 - np.array([self._contra(np.array([x.i]), x.i + x.o)[0] for x in nos])
        n = float(np.percentile(erro, 90))
        self.igual = 1 - float(np.clip(6 * n, 1 - IGUAL, 1 - BOM))
        self.duvida = 1 - float(np.clip(3 * n, 1 - DUVIDA, 1 - self.igual))
        x = 1 - self.igual                                 # num vídeo mais comprimido, a assinatura cai bem mais
        self.exato, self.segue, self.margem = min(EXATO, 1 - 2.5 * x), min(PARECIDO, 1 - 5 * x), x
        out, troca = [], False
        for x, e in zip(nos, erro):
            troca |= not x.continua
            if 1 - e >= self.igual:
                x.continua = not troca or bool(out and abs(out[-1].o - x.o) <= FOLGA)
                out.append(x)
                troca = False
        return out or nos

    def _onde(self, g, a, b, o):
        """O frame de [a, b), no GOP g do original, que custa menos comparar com o português na
        posição o: (frames a decodificar, frame), ou None."""
        k, op = int(self.kA[g]), []
        if k >= a and self.XK[g].any():                    # o quadro-chave do original contra o frame de lá
            j = k + o
            r = int(np.searchsorted(self.JB, j, "right")) - 1
            op.append((0 if self.b.tem([j])[0] else j - int(self.JB[max(r, 0)]) + 1, k))
        r = int(np.searchsorted(self.JB, a + o))           # ou um quadro-chave do português contra o daqui
        i = int(self.JB[r]) - o if r < len(self.JB) else b
        if i < b and self.XB[r].any():
            op.append((0 if self.a.tem([i])[0] else i - k + 4, i))
        return min(op) if op else None

    def _t_olhar(self, o, i, b):
        """O frame i do original não é igual ao i+o do português. Compara os frames seguintes (até b):
        é só um letreiro ou uma compressão pior (o de lá ainda é o que mais parece), o português está
        uns frames ao lado, ou aquilo é outro momento da cena, ou outra cena? Retorna
        (posição certa em i, None) ou (None, 1º frame que não bate)."""
        w = np.arange(i, min(b, i + JANELA))
        for V in (VOLTA, 3 * VOLTA):
            yield [(self.a, int(w[0]), int(w[-1]) + 1)] + self.b.pedir(int(w[0]) + o - V, int(w[-1]) + o + V + 1)
            d = np.arange(-V, V + 1)
            D = np.nan_to_num(np.array([self.sim(o + x, w) for x in d.tolist()]))
            P = self._perde(D).mean(axis=1)
            m = int(P.argmin())
            if 0 < m < 2 * V or P[m] > P[V] - 0.05:        # (na beira: o melhor pode estar mais longe)
                break
        if 0 < m < 2 * V and m != V and P[m] < P[V] - 0.15 and (D[m] >= self.igual).mean() >= 0.7:
            self.medidas.append((i, o + d, D[:, 0]))
            return o + int(d[m]), None
        if P[V] <= P.min() + 0.02 and P[np.abs(d) > FOLGA].min() > P[V] + 0.15 and D[V].mean() >= BOM:
            self.medidas.append((i, o + d, D[:, 0]))
            return o, None                                 # é aquele momento mesmo, com outra coisa por cima
        if P[m] < P[V] - 0.5:                              # o português anda, e o que mais parece está longe dali
            return None, i
        ruim = D[V] < self.igual
        r = np.flatnonzero(ruim[:-2] & ruim[1:-1] & ruim[2:]) if len(w) >= 3 else np.flatnonzero(ruim)
        return (None, int(w[r[0]])) if len(r) else (o, None)

    def _conferir(self, trechos):
        """Em todo trecho, cada GOP do original tem que ser o MESMO frame do português, e não só
        parecido: quando alguém tirou uns segundos do meio de uma cena, a imagem dos dois lados
        do corte é quase a mesma. Onde não é, o trecho é partido e o pedaço errado fica
        de fora (o _juntar procura o lugar certo dele)."""
        alvos, medir, ped = [], [], []
        for t in trechos:
            gs = np.flatnonzero((self.kA >= t.i0) & (self.kA < t.i1))
            if len(gs):                                    # a cada MEDIR segundos, onde custar menos ler, mede
                n = max(1, int(round((t.i1 - t.i0) / (MEDIR * self.fps))))
                j = self.kA[gs] + np.array([t.em(k) for k in self.kA[gs].tolist()])
                longe = j - self.JB[np.clip(np.searchsorted(self.JB, j, "right") - 1, 0, None)]
                longe = np.where(longe < VOLTA, 3 * VOLTA - longe, longe)
                longe = np.where(np.abs(self.XK[gs]).sum(axis=(1, 2)) > 0, longe, 10 ** 6)
                parte = (self.kA[gs] - t.i0) * n // (t.i1 - t.i0)
                for x in range(n):
                    q = np.flatnonzero(parte == x)
                    if len(q):
                        q = q[longe[q].argmin()]
                        medir.append((int(self.kA[gs[q]]), int(j[q] - self.kA[gs[q]]), t))
            pontas = [i for i in (t.i0, t.i1 - 1) if self.a.tem([i])[0]]
            medir += [(i, t.em(i), t) for i in list(self.marcas) + pontas if t.i0 <= i < t.i1]
            g0 = max(0, int(np.searchsorted(self.kA, t.i0, "right")) - 1)
            for g in range(g0, int(np.searchsorted(self.kA, t.i1))):
                a, b = max(t.i0, int(self.kA[g])), min(t.i1, int(self.kA[g + 1]) if g + 1 < len(self.kA) else self.a.n)
                o = t.em((a + b) // 2)
                if b - a < MINIMO * self.fps or (g, o) in self._vistos:
                    continue
                self._vistos.add((g, o))
                custo, i = self._onde(g, a, b, o) or (0, None)
                if i is not None and custo <= 2 * JANELA:
                    alvos.append((t, i, o, b))
                    ped += [(self.a, i, i + 1)] + self.b.pedir(i + o, i + o + 1)
        medir = [m for m in medir if (m[0], m[1]) not in self._medidos]
        self._medidos.update((i, o) for i, o, _ in medir)
        for i, o, _ in medir:
            ped += [(self.a, i, i + 1)] + self.b.pedir(*self._perto(i + o))
        self._ler(ped)
        E = np.array([self.sim(o, [i])[0] for _, i, o, _ in alvos])
        duvidas = []
        for t in {id(x[0]): x[0] for x in alvos}.values():
            q = np.array([k for k, x in enumerate(alvos) if x[0] is t])
            q = q[E[q] < NEUTRO]                           # (os dois sem imagem: não diz nada)
            lim = self.duvida                              # num trecho todo mais comprimido, a régua é a dele
            if len(q) >= 4:
                lim = min(lim, max(self.igual, 1 - 3 * float(np.median(1 - E[q]))))
            duvidas += q[E[q] < lim].tolist()
            t.pontos = sorted(set(t.pontos + [alvos[k][1:3] for k in q[E[q] >= lim].tolist()]))
        duvidas = sorted(duvidas, key=lambda k: E[k])[:200]
        res = self._juntas([self._t_olhar(alvos[k][2], alvos[k][1], alvos[k][3]) for k in duvidas]
                           + [self._t_testar(o, i) for i, o, _ in medir])
        ruins = {}
        for k, (o, ruim) in zip(duvidas, res):
            t, i = alvos[k][:2]
            if o is None:
                ruins.setdefault(id(t), []).append(ruim)
            else:
                t.pontos = sorted(set(t.pontos + [(i, o)]))
        for (i, _, t), o in zip(medir, res[len(duvidas):]):
            if o is None:
                ruins.setdefault(id(t), []).append(i)
            else:
                t.pontos = sorted(set(t.pontos + [(i, o)]))
        return self._partir(trechos, ruins) if ruins else trechos

    def _partir(self, trechos, ruins):
        """Tira dos trechos os pedaços em volta dos frames que não batem. ruins: id(trecho) -> frames."""
        out, cortes = [], []
        for t in trechos:
            grupos = {}                                    # os que não batem entre os mesmos dois pontos medidos
            for k in ruins.get(id(t), []):
                antes = max((p for p in t.pontos if p[0] < k), default=None)
                depois = min((p for p in t.pontos if p[0] > k), default=None)
                grupos.setdefault((antes, depois), []).append(k)
            cortes += [(t, a, d, (min(ks), max(ks))) for (a, d), ks in grupos.items()]
        res = self._juntas([self._t_corte(a, d, ks) if a and d else self._t_fim(a[1], a[0], ks[0], 1) if a
                            else self._t_fim(d[1], d[0], ks[1], -1) if d else self._t_nada(None) for t, a, d, ks in cortes])
        for t in trechos:
            i0, i1, vaos = t.i0, t.i1, []
            for (u, a, d, _), r in zip(cortes, res):
                if u is t:
                    if a and d:
                        if r[1] > r[0] or abs(a[1] - d[1]) > 15:    # (uns frames ao lado: quem decide é o _assentar)
                            vaos.append((r[0], r[1]))
                    elif a:
                        i1 = r[0]
                    elif d:
                        i0 = r[0] + 1
                    else:
                        i1 = i0
            for e, s in sorted(vaos) + [(i1, None)]:
                p = [x for x in t.pontos if i0 <= x[0] < e]
                if p and e - i0 >= MINIMO * self.fps:
                    out.append(Trecho(i0, e, p))
                i0 = s
        return out

    def rodar(self):
        """[Trecho, ...] em ordem, sem sobreposição. SemPar se os vídeos não têm os mesmos frames."""
        k, ini = self.kA, []
        passo = max(3 * self.fps, self.a.n / AMOSTRA)      # (num vídeo curto, mais perto uma da outra)
        for g, x in enumerate(k.tolist()):
            if not ini or x - k[ini[-1]] >= passo:
                ini.append(g)
        self._ler_janelas(ini, [(self.a, k)] + [(q, q.chaves) for q in self.b.q],
                          f0=0.02, f1=0.35, msg="Lendo os quadros-chave dos vídeos…")
        self.progress(0.35, "Descobrindo o enquadramento entre as versões…")
        self._enquadrar(ini)
        self.XK = self._assinatura(self.a.pegar(k), "A")
        self._ancorar(ini)
        self._previa()
        self.progress(0.38, "Achando a posição exata de cada trecho…")
        self._ancorar(self._ler_janelas(self._escolher()))
        nos = self._procurar()
        if not nos:
            raise SemPar("nenhum trecho em comum")
        # primeiro, só o que é o mesmo frame; o parecido (letreiro, fusão) fica para o _completar
        nos = self._medir_nivel(nos)
        self.bate = self.igual

        # trocas de posição: cravadas no frame exato
        self.progress(0.55, "Cravando cada corte no frame exato…")
        P = [(x.i, x.o) for x in nos]
        cortes = [n for n in range(len(nos) - 1) if not nos[n + 1].continua]
        (c0, _, pc), (c1, _, pf), *res = self._juntas(
            [self._t_fim(P[0][1], P[0][0], -1, -1), self._t_fim(P[-1][1], P[-1][0], self.a.n, 1)]
            + [self._t_corte(P[n], P[n + 1]) for n in cortes])
        trechos, i0, extra, n0 = [], c0 + 1, list(pc), 0
        for n, (e, s, p1, p2) in zip(cortes, res):
            trechos.append(Trecho(i0, e, P[n0:n + 1] + extra + p1))
            i0, extra, n0 = s, list(p2), n + 1
        trechos.append(Trecho(i0, c1, P[n0:] + extra + list(pf)))
        trechos = [t for t in trechos if t.i1 - t.i0 >= MINIMO * self.fps]
        for volta in range(3):
            antes = [(t.i0, t.i1, t.o0, t.o1) for t in trechos]
            self.progress(0.72 + 0.06 * volta, "Conferindo a imagem no meio dos trechos…")
            trechos = self._conferir(trechos)
            if volta and antes == [(t.i0, t.i1, t.o0, t.o1) for t in trechos]:
                break
            self.progress(0.75 + 0.06 * volta, "Procurando no português inteiro o que ficou sem par…")
            trechos = self._encostar(self._juntar(trechos))
        trechos = self._completar(self._parecer(self._absorver(trechos)))
        self.progress(0.92, "Medindo a sincronia de cada trecho…")
        trechos = self._assentar(trechos)
        if self.outro_fps:
            trechos = self._exibir(trechos)
        else:
            self._fechar_frestas(trechos)
        trechos = self._tirar_cortes(trechos)
        # o que ficou sem par é parecido com alguma cena do português? Então é a mesma cena, com
        # outros frames (outra captura, outro zoom), e a varredura completa acha
        fora = np.ones(len(self.kA), bool)
        for t in trechos:
            fora[(self.kA >= t.i0) & (self.kA < t.i1)] = False
        fora &= np.abs(self.XK).sum(axis=(1, 2)) > 0
        if fora.mean() > 0.1 and np.median(self.perto[fora]) >= 0.85:
            raise SemPar(f"{fora.mean() * 100:.0f}% do original é parecido, mas não igual")
        self.progress(0.95, "Cortes prontos")
        return trechos

    def _absorver(self, ts):
        """Dois trechos encostados, e a posição de um serve também para o outro inteiro (a mesma
        vinheta, em dois lugares do português): basta um clipe."""
        def t_entrar(t, v, passo):
            """Até onde t continua batendo por dentro do vizinho v: (frames que ficam de fora, pontos)."""
            o, n = (t.o1 if passo > 0 else t.o0), min(3, v.i1 - v.i0)
            i = np.arange(v.i0, v.i0 + n) if passo > 0 else np.arange(v.i1 - n, v.i1)
            yield [(self.a, int(i[0]), int(i[-1]) + 1)] + self.b.pedir(int(i[0]) + o, int(i[-1]) + o + 1)
            if not (self.sim(o, i) >= self.bate).all():    # (quase sempre: ali começa outra cena)
                return v.i1 - v.i0, []
            f, _, p = yield from self._t_fim(o, int(i[-1 if passo > 0 else 0]), v.i1 if passo > 0 else v.i0 - 1, passo)
            return (v.i1 - f if passo > 0 else f + 1 - v.i0), p
        for _ in range(4):
            pares = [(t, v, passo) for a, b in zip(ts, ts[1:]) if b.i0 - a.i1 <= FOLGA
                     for t, v, passo in ((a, b, 1), (b, a, -1))]
            res = self._juntas([t_entrar(*x) for x in pares])
            mexidos = []
            for (t, v, passo), (fora, p) in sorted(zip(pares, res), key=lambda x: x[0][1].i1 - x[0][1].i0):
                if fora < min(self.vale * self.fps, v.i1 - v.i0) and not any(x is t or x is v for x in mexidos):
                    mexidos += [t, v]
                    ts = [x for x in ts if x is not v]
                    t.pontos = sorted(set(t.pontos + p))
                    t.i0, t.i1 = (t.i0, v.i1 - fora) if passo > 0 else (v.i0 + fora, t.i1)
            if not mexidos:
                break
        return ts

    @staticmethod
    def _anda(pontos):
        """A posição anda aos poucos o tempo todo (e não num salto só)? O original mudou a velocidade da
        cena, numa montagem acelerada: os frames são os mesmos, mas nenhum clipe fica em
        sincronia ali, e cortar a cada segundo não adianta. pontos = [(frame, posição)] medidos."""
        if len(pontos) < 2:
            return False
        i, o = np.array(sorted(pontos), float).T
        n, d = i[-1] - i[0], abs(o[-1] - o[0])
        return bool(n >= 8 and d > 2 * FOLGA and d >= 0.06 * n and (n < 90 or np.abs(np.diff(o)).max() < 0.8 * d))

    def _nitidos(self, t):
        """[(frame, posição)] medidos dentro do trecho, só onde a imagem se move e a posição é clara."""
        return [(i, int(o[y.argmax()])) for i, o, y in self.medidas if t.i0 <= i < t.i1 and y.max() >= BOM
                and y.max() - y.min() >= 0.02 and abs(int(o[y.argmax()]) - t.em(i)) <= JANELA]

    def _continuar(self, ts):
        """Entre dois trechos na mesma posição, o português não tem corte nenhum: se ele mostra ali a
        mesma cena (com um letreiro por cima, um efeito, outro ângulo), é um trecho só."""
        def t_cena(u, v):
            k = self.kA[(self.kA >= u.i1) & (self.kA < v.i0)]
            k = k if len(k) >= 3 else np.arange(u.i1, v.i0)
            i = np.unique(k[np.linspace(0, len(k) - 1, 8).astype(int)])
            yield [(self.a, i)] + [p for x in i.tolist() for p in self.b.pedir(x + u.o1, x + u.o1 + 1)]
            return float(np.median(self.sim(u.o1, i))) >= CENA
        pares = [(u, v) for u, v in zip(ts, ts[1:]) if v.i0 > u.i1 and abs(u.o1 - v.o0) <= FOLGA]
        juntos = {id(v) for (_, v), sim in zip(pares, self._juntas([t_cena(u, v) for u, v in pares])) if sim}
        out = []
        for t in ts:
            if id(t) in juntos:
                t = Trecho(out[-1].i0, t.i1, out.pop().pontos + t.pontos)
            out.append(t)
        return out

    def _parecer(self, ts):
        """O que não tem par igual em lugar nenhum: daqui em diante, o parecido também serve. Num
        buraco em que o original acelerou a cena, por exemplo, melhor uns poucos clipes perto do lugar
        certo do que nada."""
        def repetido(t):
            """Aquela cena do português já está no lugar certo dela: aqui o original só reaproveitou
            a imagem (o fundo do título, uma lembrança), e o som seria o de outro momento."""
            a, b = t.i0 + t.o0, t.i1 + t.o1
            return 2 * sum(max(0, min(b, u.i1 + u.o1) - max(a, u.i0 + u.o0)) for u in iguais if u is not t) >= b - a

        def isolado(k):
            """Menos de FRACO segundos, com um buraco de cada lado."""
            antes, depois = iguais[k - 1].i1 if k else 0, iguais[k + 1].i0 if k + 1 < len(iguais) else self.a.n
            t, v = iguais[k], VALE * self.fps
            return t.i1 - t.i0 < FRACO * self.fps and t.i0 - antes >= v and depois - t.i1 >= v
        iguais = self._continuar([t for t in ts if not self._anda(self._nitidos(t))])
        self.bate, self.vale = BOM, FRACO
        iguais = [t for k, t in enumerate(iguais) if not (isolado(k) and repetido(t))]
        ts = self._juntar(list(iguais), 0)
        for t in ts:
            t.solto = not any(t is u for u in iguais)
        self.vale = VALE
        return self._encostar(self._montagem([t for t in ts if not (t.solto and repetido(t))]))

    def _montagem(self, ts):
        """Três ou mais pedaços seguidos quase todos só parecidos, cada um mais adiante no português do que o
        anterior: o original acelerou a cena, e nenhum clipe fica em sincronia. Dois bastam, sem
        buraco entre eles, cada um na posição do meio do que cobre."""
        def dura(g):
            return sum(t.i1 - t.i0 for t in g)

        def pior(g):
            """(quanto os pedaços g se afastam de uma posição só, essa posição)."""
            q, n = sorted(g, key=lambda t: t.o0), np.cumsum([t.i1 - t.i0 for t in sorted(g, key=lambda t: t.o0)])
            o = q[int(np.searchsorted(n, n[-1] / 2))].o0
            return sum((t.i1 - t.i0) * abs(t.o0 - o) for t in g), o
        out, k = [], 0
        while k < len(ts):
            m = k
            while m < len(ts) and (ts[m].solto or dura(ts[m:m + 1]) < 2 * FRACO * self.fps):
                m += 1
            g = ts[k:m]
            d = np.diff([t.o0 for t in g])
            if (len(g) >= 3 and ((d > 0).all() or (d < 0).all()) and np.abs(d).sum() < g[-1].i1 - g[0].i0
                    and 2 * dura([t for t in g if t.solto]) >= dura(g)):
                c = min(range(1, len(g)), key=lambda c: pior(g[:c])[0] + pior(g[c:])[0])
                for a, b, i1 in ((0, c, g[c].i0), (c, len(g), g[-1].i1)):
                    t = Trecho(g[a].i0, i1, [(g[a].i0, pior(g[a:b])[1])])
                    t.solto = True
                    out.append(t)
            else:
                out += g
            out += ts[m:m + 1]
            k = m + 1
        return out

    def _completar(self, ts):
        """No que ainda ficou sem par, os vizinhos avançam enquanto a imagem é parecida (um letreiro
        por cima, uma fusão); e um buraco curto demais para outro clipe não fica aberto: os dois
        se encontram nele."""
        pares = [(u, v) for u, v in zip([None] + ts, ts + [None]) if (v.i0 if v else self.a.n) > (u.i1 if u else 0)]
        for (u, v), (e, s, pu, pv) in zip(pares, self._juntas([self._t_completar(u, v) for u, v in pares])):
            if u:
                u.i1, u.pontos = e, sorted(set(u.pontos + pu))
            if v:
                v.i0, v.pontos = s, sorted(set(v.pontos + pv))
        out = []
        for t in ts:                                       # (dois buracos vizinhos andam ao mesmo tempo: nunca se cruzam)
            t.i0 = max(t.i0, out[-1].i1) if out else t.i0
            if t.i1 > t.i0:
                out.append(t)
        return self._encostar(out)

    def _t_completar(self, u, v):
        """Buraco entre os trechos u e v (None = ponta do vídeo). Retorna (fim de u, começo de v,
        pontos de u, pontos de v)."""
        e, s = u.i1 if u else 0, v.i0 if v else self.a.n
        (a, oa, pa), (b, ob, pb) = yield from self._t_par(
            self._t_fim(u.o1, e - 1, s, 1) if u else self._t_nada((e, None, [])),
            self._t_fim(v.o0, s, e - 1, -1) if v else self._t_nada((s - 1, None, [])))
        b += 1
        if u and v:
            a, b = yield from self._t_decidir(a, oa, b, ob, u.i0 + 1, v.i1 - 1)
        if 0 < b - a < (2 * FRACO if any(t and t.solto for t in (u, v)) else VALE) * self.fps:
            a, b = yield from self._t_emendar(a, b, oa, ob)
        return a, b, pa, pb

    def _fechar_frestas(self, ts):
        """A posição que muda numa tela preta ou numa fusão pode deixar uns frames sem par bem no corte:
        os dois trechos se encontram ali, como em _completar."""
        pares = [(u, v) for u, v in zip(ts, ts[1:]) if 0 < v.i0 - u.i1 < VALE * self.fps]
        for (u, v), (e, s) in zip(pares, self._juntas([self._t_emendar(u.i1, v.i0, u.o, v.o) for u, v in pares])):
            u.i1, v.i0 = e, s

    @staticmethod
    def _tirar_cortes(ts):
        """Dois trechos encostados que acabaram na mesma posição mostram a mesma coisa com ou sem o corte: é um só."""
        out = ts[:1]
        for t in ts[1:]:
            u = out[-1]
            if t.i0 == u.i1 and t.o == u.o:
                out[-1] = Trecho(u.i0, t.i1, u.pontos + t.pontos)
                out[-1].o, out[-1].solto = u.o, u.solto and t.solto
            else:
                out.append(t)
        return out

    def _t_emendar(self, e, s, o1, o2):
        """Buraco [e, s) curto demais para outro clipe: onde os vizinhos (o1 antes, o2 depois) se
        encontram. Continuar na mesma cena incomoda menos do que piscar outra."""
        yield ((self.b.pedir(e - 1 + o1, s + o1) if o1 is not None else [])
               + (self.b.pedir(e + o2, s + 1 + o2) if o2 is not None else []))

        def custo(j):                                      # frames do português, afastando-se do que bate
            vale = self.b.existe(j) & self.b.tem(j)
            X = self._assinatura(self.b.pegar(np.where(vale, j, j[0])), "B")
            tem = np.abs(X).sum(axis=(1, 2)) > 0
            muda = ((X[1:] * X[:-1]).sum(axis=2).max(axis=1) < 0.7) & (tem[1:] | tem[:-1])
            return np.where(np.cumprod(vale[1:]), np.where(np.cumsum(muda) > 0, 2.0, 1.0), 1e3)
        nada = np.full(s - e, 1e3)
        c1 = custo(np.arange(e - 1, s) + o1) if o1 is not None else nada
        c2 = custo(np.arange(s, e - 1, -1) + o2)[::-1] if o2 is not None else nada
        C = np.r_[0.0, np.cumsum(c1)] + np.r_[np.cumsum(c2[::-1])[::-1], 0.0]
        if C.min() >= 1e3:                                 # o português acaba ali: não há o que mostrar
            return e, s
        k = int(np.flatnonzero(C <= C.min() + 1e-6)[-1])
        return e + k, e + k

    def _juntar(self, ts, curto=CURTO):
        """Entre dois trechos longos, trechos curtos e buracos: menos clipes e menos buracos.
        curto=0: nos trechos que já existem não se mexe."""
        longos = [t for t in ts if t.i1 - t.i0 >= curto * self.fps]
        curtos = [t for t in ts if t.i1 - t.i0 < curto * self.fps]
        pontas, tarefas, onde = [None] + longos + [None], [], []
        for u, v in zip(pontas, pontas[1:]):
            e, s = u.i1 if u else 0, v.i0 if v else self.a.n
            meio = [t for t in curtos if e <= t.i0 < s]
            lim = [e] + [x for t in meio for x in (t.i0, t.i1)] + [s]
            if meio or max(q - p for p, q in zip(lim[::2], lim[1::2])) >= MINIMO * self.fps:
                tarefas.append(self._t_cobrir(e, s, u, v, meio))
                onde.append((u, v, meio))
        for (u, v, meio), (e, novos, s) in zip(onde, self._juntas(tarefas)):
            if u:
                u.i1 = e
            if v:
                v.i0 = s
            curtos = [t for t in curtos if not any(t is x for x in meio)] + novos
        ts = sorted(longos + curtos, key=lambda t: t.i0)
        lim = [0] + [x for t in ts for x in (t.i0, t.i1)] + [self.a.n]
        vaos = [x for x in zip(lim[::2], lim[1::2], [None] + ts, ts + [None]) if x[1] - x[0] >= self.vale * self.fps]
        cabe, cotas = 3 * SOBRA, {}                        # os vizinhos mais próximos leem primeiro
        for k, m in sorted(((k, s + v.o0 - e - u.o1) for k, (e, s, u, v) in enumerate(vaos) if u and v), key=lambda x: x[1]):
            if 0 < m <= min(PERTO * self.fps, cabe):
                cabe, cotas[k] = cabe - m, m
        achados = self._juntas([self._t_buraco(e, s, [cotas.get(k, 0), min(SOBRA // 2, SOBRA // len(vaos))], u, v)
                                for k, (e, s, u, v) in enumerate(vaos)])
        return sorted(ts + [t for a in achados for t in a], key=lambda t: t.i0)

    def _assentar(self, ts):
        """Mede a sincronia ao longo de cada trecho e escolhe a do clipe: a que serve por mais
        tempo. Se muda para valer no meio (o português perdeu ou repetiu frames), corta
        ali. Onde ela difere da que cravou um corte, o corte é refeito com ela."""
        novos, cortes, achou, curvas = [], [], {}, {}      # achou: posição com que cada ponta foi achada
        for t, cs in zip(ts, list(self.pool.map(self._curvas, ts))):
            de, ate = t.o0, t.o1
            cs += [c for c in self.medidas if t.i0 <= c[0] < t.i1 and c[1][0] - 1 <= t.em(c[0]) <= c[1][-1] + 1]
            cs.sort(key=lambda c: c[0])
            if not cs:
                t.o = t.maioria()
                novos.append(t)
                achou[id(t), -1], achou[id(t), 1] = de, ate
                continue
            t.pontos = [(i, o) for (i, _, _), o in zip(cs, self._linha([c[1:] for c in cs], True)[0])]
            niveis = self._niveis(t.i0, t.i1, t.pontos, t.solto)
            for k, (n, o) in enumerate(niveis):
                fim = niveis[k + 1][0] if k + 1 < len(niveis) else len(cs)
                u = Trecho(t.i0 if k == 0 else t.pontos[n][0], t.i1 if fim == len(cs) else t.pontos[fim - 1][0] + 1,
                           t.pontos[n:fim])
                u.o, u.tot, u.solto = o, self._linha([c[1:] for c in cs[n:fim]], True)[1], t.solto
                curvas[id(u)] = list(zip(t.pontos[n:fim], cs[n:fim]))
                if k:
                    cortes.append((novos[-1], u))
                else:
                    achou[id(u), -1] = de
                novos.append(u)
            achou[id(novos[-1]), 1] = ate
        ts = novos
        self._onde_a_imagem_muda(ts, cortes, curvas)
        res = self._juntas([self._t_mudanca(u.i1 - 1, u.o, v.i0, v.o) for u, v in cortes])
        for (u, v), (e, s) in zip(cortes, res):
            u.i1, v.i0 = e, s
        self._juntas([self._t_bordas(t) for t in ts if t.tot is None or np.delete(t.tot, 15).min() < t.tot[15] + 0.15])
        # na beira de um buraco (ou do vídeo), a ponta é achada de novo se a posição mudou
        pontas = []
        for k, t in enumerate(ts):
            antes, depois = ts[k - 1].i1 if k else 0, ts[k + 1].i0 if k + 1 < len(ts) else self.a.n
            if t.i0 > antes and achou.get((id(t), -1), t.o) != t.o:
                pontas.append((t, -1, self._t_fim(t.o, t.pontos[0][0], antes - 1, -1)))
            if t.i1 < depois and achou.get((id(t), 1), t.o) != t.o:
                pontas.append((t, 1, self._t_fim(t.o, t.pontos[-1][0], depois, 1)))
        for (t, lado, _), (f, _, _) in zip(pontas, self._juntas([x[2] for x in pontas])):
            if lado < 0 and t.i1 - f - 1 >= MINIMO * self.fps:
                t.i0 = f + 1
            elif lado > 0 and f - t.i0 >= MINIMO * self.fps:
                t.i1 = f
        pares = [(u, v) for u, v in zip(ts, ts[1:]) if v.i0 - u.i1 < MINIMO * self.fps]
        res = self._juntas([self._t_decidir(u.i1, u.o, v.i0, v.o, u.i0 + 1, v.i1 - 1) for u, v in pares])
        for (u, v), (e, s) in zip(pares, res):
            if s - e <= max(FOLGA, v.i0 - u.i1) or u.i1 > v.i0:
                u.i1, v.i0 = e, s
        out = []
        for t in ts:                                       # (cortes vizinhos andam ao mesmo tempo: nunca se cruzam)
            t.i0 = max(t.i0, out[-1].i1) if out else t.i0
            if t.i1 > t.i0:
                t.pontos = [p for p in t.pontos if t.i0 <= p[0] < t.i1] or [(t.i0, t.o)]
                out.append(t)
        return out

    def _onde_a_imagem_muda(self, ts, cortes, curvas):
        """Com 1 a 3 frames de diferença as duas posições servem, e a troca entre dois trechos encostados pode ter sido cravada
        segundos longe de onde a imagem muda: o som daria um pulo ali, no meio de uma música, e outro no lugar certo. Com as medidas
        dos dois juntas, ela vai para lá. curvas: {trecho: [(ponto, o que se mediu nele)]}. Acrescenta a `cortes` as que mudaram."""
        feitos = {id(v) for _, v in cortes}                # (essas acabaram de ser escolhidas assim, no _niveis)
        for u, v in zip(ts, ts[1:]):
            if (v.i0 - u.i1 > FOLGA or not 0 < abs(v.o - u.o) <= 8 or u.solto or v.solto or id(v) in feitos
                    or not {id(u), id(v)} <= curvas.keys()):
                continue
            tudo, aqui = curvas[id(u)] + curvas[id(v)], len(curvas[id(u)])
            pts = [p for p, _ in tudo]
            i, o = np.array(pts).T
            tempo = np.diff(np.r_[u.i0, (i[1:] + i[:-1]) / 2, v.i1]) / self.fps
            # de[k]: quanto incomoda a posição do primeiro nos k primeiros pontos; ate[k]: a do segundo, do k em diante
            pos = [np.array([t.o + d for d in (0, -1, 1) if d == 0 or t.o + d in o]) for t in (u, v)]
            de, ate = (np.cumsum(np.r_[np.zeros((1, len(x))), tempo[:, None] * self._peso(np.abs(o[:, None] - x))], axis=0) for x in pos)
            ate = ate[-1] - ate
            k = min(range(1, len(pts)), key=lambda k: (round(de[k].min() + ate[k].min(), 4), abs(k - aqui)))
            a, b = (int(x[c[k].argmin()]) for x, c in zip(pos, (de, ate)))
            if (k == aqui or a == b or abs(i[k] - v.i0) > AO_LADO * self.fps
                    or min(i[k - 1] - u.i0, v.i1 - i[k]) < VALE * self.fps
                    or de[aqui][0] + ate[aqui][0] - de[k].min() - ate[k].min() < GANHO):
                continue
            for t, x, parte in ((u, a, tudo[:k]), (v, b, tudo[k:])):
                t.o, t.pontos, curvas[id(t)] = x, sorted({p for p, _ in parte}), parte
                t.tot = self._linha([c[1:] for _, c in parte], True)[1]
            u.i1, v.i0 = int(i[k - 1]) + 1, int(i[k])
            cortes.append((u, v))

    # ------------------------------------------------------------- fps diferentes
    def _fracao(self, t, R=3):
        """A sincronia medida dentro do trecho com fração de frame: (frames do original, posições,
        pesos). Cada frame do português é comparado com os 7 do original em volta dele: o pico da
        semelhança diz entre quais ele cai. Só com o que já foi lido."""
        p, pt = self.b.passo, self.b.pt
        r = np.arange(max(0, math.ceil((t.i0 + t.o) * p)), min(pt.n, int((t.i1 - 1 + t.o) * p) + 1))
        r = r[pt.tem(r)]
        i = np.rint(r / p - t.o).astype(np.int64)[:, None] + np.arange(-R, R + 1)
        ok = (i[:, 0] >= t.i0) & (i[:, -1] < t.i1)
        r, i = r[ok], i[ok]
        ok = self.a.tem(i.ravel()).reshape(i.shape).all(axis=1)
        r, i = r[ok], i[ok]
        k = np.unique(np.linspace(0, len(r) - 1, 64).astype(int)) if len(r) else np.zeros(0, int)
        r, i = r[k], i[k]
        if not len(r):
            return np.zeros(0, int), np.zeros(0), np.zeros(0)
        PA = G.mini_prepare(self.a.pegar(i.ravel()), self.geo, "A")
        PB = G.mini_prepare(pt.pegar(r), self.geo, "B")
        y = G.fine_pares(PA, [np.repeat(x, 2 * R + 1, axis=0) for x in PB]).reshape(i.shape)
        k, m = np.arange(len(r)), np.clip(y.argmax(axis=1), 1, 2 * R - 1)
        a, b, c = y[k, m - 1], y[k, m], y[k, m + 1]
        curva = 2 * b - a - c                              # (plano parado: pico raso, quase não opina)
        ok = (b >= a) & (b >= c) & (b >= BOM) & (curva > 5e-4)
        frac = np.where(ok, 0.5 * (c - a) / np.maximum(curva, 1e-9), 0.0)
        return i[k, m][ok], (r / p - i[k, m] - frac)[ok], np.minimum(curva, 0.05)[ok]

    def _exibir(self, ts):
        """Últimos ajustes quando o português tem outro fps: a posição de cada trecho com fração de
        frame, e cada corte conferido com os frames que vão mesmo aparecer na timeline."""
        fino = list(self.pool.map(self._fracao, ts))
        ped = []                                           # poucos pontos com movimento: lê mais alguns pedaços
        for t, (i, _, _) in zip(ts, fino):
            if len(i) < 6:
                n = min(6, max(1, (t.i1 - t.i0) // 12))
                for c in (t.i0 + (t.i1 - t.i0) * (np.arange(n) + 0.5) / n).astype(int).tolist():
                    ped += [(self.a, max(t.i0, c - 5), min(t.i1, c + 6))] + self.b.pedir(max(t.i0, c - 2) + t.o,
                                                                                       min(t.i1, c + 3) + t.o)
        if ped:
            self._ler(ped)
            fino = [f if len(f[0]) >= 6 else self._fracao(t) for t, f in zip(ts, fino)]

        def mediana(f, t):
            _, o, w = f
            if not len(o):
                return float(t.o)
            q = np.argsort(o)
            return float(o[q][np.searchsorted(np.cumsum(w[q]), w.sum() / 2)])
        out, finos = [], []                                # vizinhos quase na mesma posição são um trecho só
        for t, f in zip(ts, fino):
            if out and t.i0 == out[-1].i1 and abs(mediana(f, t) - mediana(finos[-1], out[-1])) <= 1:
                u = out[-1]
                finos[-1] = tuple(np.concatenate(x) for x in zip(finos[-1], f))
                o, solto = u.o, u.solto or t.solto
                out[-1] = Trecho(u.i0, t.i1, u.pontos + t.pontos)
                out[-1].o, out[-1].solto = o, solto
            else:
                out.append(t)
                finos.append(f)
        ts, pos, cortes = [], [], []                       # onde a sincronia muda de verdade, corta
        for t, f in zip(out, finos):
            q = np.argsort(f[0], kind="stable")
            i, o, w = (x[q] for x in f)
            if len(i) >= 5:                                # (tira medidas soltas: mediana de 5)
                viz = np.lib.stride_tricks.sliding_window_view(np.pad(o, 2, mode="edge"), 5)
                ok = np.abs(o - np.median(viz, axis=1)) <= 1
                i, o, w = i[ok], o[ok], w[ok]
            niveis = self._niveis(t.i0, t.i1, list(zip(i.tolist(), o.tolist())), t.solto) if len(i) else [(0, 0.0)]
            lim = [k for k, _ in niveis] + [len(i)]
            for n, (a, b) in enumerate(zip(lim, lim[1:])):
                u = Trecho(int(i[a]) if n else t.i0, int(i[b - 1]) + 1 if b < len(i) else t.i1, t.pontos)
                u.o, u.solto = t.o, t.solto
                if n:
                    cortes.append((len(ts) - 1, len(ts)))
                ts.append(u)
                pos.append(mediana((i[a:b], o[a:b], w[a:b]), t))
        res = self._juntas([self._t_mudanca(ts[a].i1 - 1, pos[a], ts[b].i0, pos[b]) for a, b in cortes])
        for (a, b), (e, s) in zip(cortes, res):
            ts[a].i1, ts[b].i0 = e, s
        finos = [self._fracao(t) for t in ts]
        for volta in range(3):
            antes = [(t.i0, t.i1) for t in ts]
            for t, o in zip(ts, pos):
                t.o = self.b.prender(t.i0, o)
            res = self._juntas([self._t_decidir(u.i1, u.o, v.i0, v.o, u.i0 + 1, v.i1 - 1) for u, v in zip(ts, ts[1:])]
                               + [self._t_ponta(ts[0], -1), self._t_ponta(ts[-1], 1)])
            for u, v, (e, s) in zip(ts, ts[1:], res):
                u.i1, v.i0 = e, s
            ts[0].i0, ts[-1].i1 = res[-2], res[-1]
            if antes == [(t.i0, t.i1) for t in ts]:
                break
        self._fechar_frestas(ts)
        for t, o, (i, p, _) in zip(ts, pos, finos):
            t.o = self.b.prender(t.i0, o)
            t.pontos = [(int(a), float(b)) for a, b in sorted(zip(i, p)) if t.i0 <= a < t.i1] or [(t.i0, o)]
        self._ler([p for t in ts for i in self.marcas if t.i0 <= i < t.i1              # (para o nota_em)
                   for p in [(self.a, i, i + 1)] + self.b.pedir(i + t.o - 1, i + t.o + 2)])
        return [t for t in ts if t.i1 - t.i0 >= MINIMO * self.fps]

    def _t_ponta(self, t, passo):
        """Onde o primeiro trecho começa (passo -1) ou o último acaba (1), com a posição final."""
        lim = self.a.n if passo > 0 else -1
        k = min(4, t.i1 - t.i0 - 1)
        i = t.i1 - 1 - k if passo > 0 else t.i0 + k        # volta uns frames: a ponta pode ter passado da cena
        yield [(self.a, min(i, t.i0), i + 1) if passo < 0 else (self.a, i, t.i1)] + self.b.pedir(i + t.o, i + t.o + 1)
        if not self.bate <= self.sim(t.o, [i])[0]:
            return t.i1 if passo > 0 else t.i0
        f, _, _ = yield from self._t_fim(t.o, i, lim, passo)
        return f if passo > 0 else f + 1

    def _curvas(self, t, R=8):
        """[(frame do original, posições, semelhanças)] nos quadros-chave do português que
        caem dentro do trecho, contra os frames já lidos do original em volta."""
        out = []
        os_ = [o for _, o in t.pontos]
        a, b = np.searchsorted(self.JB, [t.i0 + min(os_), t.i1 + max(os_)])
        for J in self.JB[a:b].tolist():
            i = J - t.em(J - t.o0) + np.arange(-R, R + 1)
            i = i[(i >= t.i0) & (i < t.i1)]
            i = i[self.a.tem(i)]
            if len(i) >= 5:
                y = self._contra(i, J)
                if y.max() >= BOM:
                    out.append((int(i[y.argmax()]), J - i, y))
        return out

    def _niveis(self, i0, i1, pontos, solto=False):
        """Os pedaços do trecho [i0, i1) em que uma posição só serve: [(nº do 1º ponto, posição), ...].
        Cada corte a mais custa o mesmo que VALE segundos de imagem errada. O que é só
        parecido (solto) não ganha cortes."""
        i, o = [p[0] for p in pontos], np.array([p[1] for p in pontos])
        tempo = np.diff([i0] + [(a + b) / 2 for a, b in zip(i, i[1:])] + [i1]) / self.fps
        exato = o.dtype.kind == "f"                        # (com fração de frame: ver _exibir)
        nv = np.unique(np.rint(o * 2) / 2 if exato else o)
        d = np.abs(o[:, None] - nv)
        c = tempo[:, None] * (_peso(np.rint(d)) if exato else self._peso(d))
        if solto or self._anda(pontos):                    # nenhuma serve por muito tempo: a melhor delas
            return [(0, nv[int(c.sum(axis=0).argmin())].item())]
        cus, volta = c[0].copy(), []
        for x in c[1:]:
            b = int(cus.argmin())
            fica = cus <= cus[b] + VALE
            volta.append(np.where(fica, np.arange(len(nv)), b))
            cus = np.where(fica, cus, cus[b] + VALE) + x
        p = [int(cus.argmin())]
        for v in volta[::-1]:
            p.append(int(v[p[-1]]))
        p = p[::-1]
        return [(k, nv[x].item()) for k, x in enumerate(p) if k == 0 or x != p[k - 1]]

    def _t_mudanca(self, i, a, j, b):
        """A sincronia muda da posição a (no frame i) para a b (no frame j): aperta o intervalo
        pelos quadros-chave do meio e crava o corte. Retorna (fim de uma, começo da outra)."""
        while True:
            k = self.kA[(self.kA > i) & (self.kA < j)]
            if not len(k):
                break
            k = int(k[len(k) // 2])
            yield self.b.pedir(k + a, k + a + 1) + self.b.pedir(k + b, k + b + 1)
            y = float(self.sim(a, [k])[0] - self.sim(b, [k])[0])
            if abs(y) < 0.003:                             # plano parado: não diz de que lado está
                break
            i, j = (k, j) if y > 0 else (i, k)
        return (yield from self._t_decidir(j, a, i + 1, b, i + 1, j))

    def _t_bordas(self, t):
        """Num plano parado várias sincronias servem: vale a que encaixa nas bordas do trecho,
        onde a cena começa e acaba."""
        R, n = 3, 4
        i = np.unique(np.r_[t.i0:min(t.i1, t.i0 + n), max(t.i0, t.i1 - n):t.i1])
        yield [(self.a, int(a), int(b) + 1) for a, b in ((i[0], i[min(n, len(i)) - 1]), (i[-min(n, len(i))], i[-1]))] + [
            p for a, b in ((i[0], i[min(n, len(i)) - 1]), (i[-min(n, len(i))], i[-1]))
            for p in self.b.pedir(int(a) + t.o - R, int(b) + t.o + R + 1)]
        c = np.array([float(self._custo(t.o + d, i, True).sum()) for d in range(-R, R + 1)])
        c = 0.1 * c + (t.tot[15 - R:16 + R] if t.tot is not None else 0)    # o meio do trecho pesa bem mais
        d = min(range(-R, R + 1), key=lambda d: (round(c[d + R], 2), abs(d)))
        if c[d + R] < c[R] - 0.05:
            t.pontos = [(k, o + d) for k, o in t.pontos]
            t.o += d

    def _encostar(self, ts):
        """Um ou dois frames soltos entre dois trechos (fusão no corte) não viram um
        pisca preto; e trechos seguidos na mesma posição são um só."""
        for a, b in zip(ts, ts[1:]):
            if 0 < b.i0 - a.i1 <= 2:
                i = np.arange(a.i1, b.i0)
                ca, cb = self._custo(a.o1, i, True).sum(), self._custo(b.o0, i, True).sum()
                if ca <= cb:
                    a.i1 = b.i0
                else:
                    b.i0 = a.i1
        out = ts[:1]
        for t in ts[1:]:
            u = out[-1]
            if t.i0 == u.i1 and abs((t.o0 if t.o is None else t.o) - (u.o1 if u.o is None else u.o)) <= FOLGA:
                out[-1] = Trecho(u.i0, t.i1, u.pontos + t.pontos)
                out[-1].o = max((u, t), key=lambda x: x.i1 - x.i0).o
            else:
                out.append(t)
        return out

    def pretos(self, ts, longo=60.0):
        """Frames do original, fora dos trechos ts, em que a tela está preta (nos pedaços sem par de até
        `longo` segundos). Máscara do vídeo todo."""
        lim, out = [0] + [x for t in ts for x in (t.i0, t.i1)] + [self.a.n], np.zeros(self.a.n, bool)
        vaos = [(a, b) for a, b in zip(lim[::2], lim[1::2]) if 0 < b - a <= longo * self.fps]
        self._ler([(self.a, a, b) for a, b in vaos])       # (quase tudo já foi lido na busca)
        for a, b in vaos:
            out[a:b] = G.tela_preta(self.a.pegar(np.arange(a, b)))
        return out

    def nota_em(self, o, i):
        """Semelhança (0 a 1) do frame i do original com o português na posição o, ou num
        frame vizinho. None = não foi medida."""
        e = [self.sim(o + d, [i])[0] for d in (-1, 0, 1)]
        return None if np.isnan(e).all() else round(float(min(1.0, np.nanmax(e))), 4)

    def fechar(self):
        self.pool.shutdown(wait=False, cancel_futures=True)
        self._sims.clear()
