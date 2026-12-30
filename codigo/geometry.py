"""
geometry — enquadramento entre duas versões do mesmo vídeo.

Casos tratados:
  * mesma imagem (só resolução/cor/qualidade diferentes);
  * faixas laterais/superiores de qualquer cor, com logo ou marca d'água;
  * uma versão é recorte/zoom da outra (ex.: remaster 16:9 tirado de um 4:3);
  * "pan & scan": o recorte muda de posição a cada cena. Nesse caso o lado
    maior vira uma FAIXA e a imagem do outro lado DESLIZA sobre ela; em cada
    comparação vale a posição que encaixa melhor.
"""
from __future__ import annotations

import functools
from dataclasses import dataclass

import cv2
import numpy as np

FEAT_W, FEAT_H = 32, 18        # assinatura (busca grossa)
FINE_W = 128                   # comparação fina (precisão de frame)


@dataclass(frozen=True)
class Geometry:
    name: str
    boxA: tuple                # região usada do original (fração do quadro)
    boxB: tuple                # região usada do português
    strip: str = ""            # "", "A" ou "B": lado que é uma faixa maior (pan & scan)
    axis: str = "y"            # eixo em que a janela desliza
    frac: float = 1.0          # tamanho da janela / tamanho da faixa (no eixo)
    ar: float = 16 / 9         # proporção (largura/altura, px de tela) da janela comparada

    def key(self):
        r = lambda b: tuple(round(float(x), 4) for x in b)
        return (r(self.boxA), r(self.boxB), self.strip, self.axis, round(self.frac, 4))


# ---------------------------------------------------------------- candidatos
def aspect(box, info) -> float:
    return (box[2] - box[0]) * info["w"] * info.get("sar", 1.0) / ((box[3] - box[1]) * info["h"])


def tela_preta(frames):
    """Quais frames (n, altura, largura) não têm imagem nenhuma: o preto do intervalo comercial, ou o
    fim de um fade. Uma cena escura não conta (tem contraste); um logo num canto não atrapalha."""
    x = np.asarray(frames).reshape(len(frames), -1)
    if not len(x):
        return np.zeros(0, bool)
    a, b = np.percentile(x, [3, 97], axis=1)
    return (b <= 40) & (b - a <= 10)


def candidates(cA, cB, infoA, infoB) -> list[Geometry]:
    """Hipóteses de enquadramento a partir das áreas úteis de cada vídeo."""
    arA, arB = aspect(cA, infoA), aspect(cB, infoB)
    out = [Geometry("mesmo enquadramento", tuple(cA), tuple(cB), ar=arA)]
    if arA > arB * 1.03:            # original mais largo (ex.: 16:9 contra 4:3)
        out.append(Geometry("o original é um recorte (zoom) do português, com posição variando por cena",
                            tuple(cA), tuple(cB), "B", "y", arB / arA, arA))
        out.append(Geometry("o português é um recorte lateral do original",
                            tuple(cA), tuple(cB), "A", "x", arB / arA, arB))
    elif arB > arA * 1.03:          # português mais largo
        out.append(Geometry("o português é um recorte (zoom) do original, com posição variando por cena",
                            tuple(cA), tuple(cB), "A", "y", arA / arB, arB))
        out.append(Geometry("o original é um recorte lateral do português",
                            tuple(cA), tuple(cB), "B", "x", arA / arB, arA))
    return out


# ------------------------------------------------------------ janelas/blocos
# Cada janela é dividida em blocos. A nota de semelhança é a média dos 65%
# melhores blocos: um logo, selo ou aviso cobrindo até ~1/3 da tela não
# derruba a comparação.
THUMB_GRID = (3, 4)            # linhas x colunas de blocos na assinatura
FINE_GRID = (4, 4)             # na comparação fina
KEEP = 0.8                     # fração de blocos usada (os melhores)


def _size(geo: Geometry, side: str, W: int, H: int):
    """Tamanho para redimensionar a região de um lado (a faixa é maior no eixo)."""
    if geo.strip != side:
        return W, H
    if geo.axis == "y":
        return W, max(H, round(H / geo.frac))
    return max(W, round(W / geo.frac)), H


def _crop(arr, box):
    h, w = arr.shape[:2]
    x0, y0 = int(round(box[0] * w)), int(round(box[1] * h))
    x1, y1 = max(x0 + 2, int(round(box[2] * w))), max(y0 + 2, int(round(box[3] * h)))
    return np.ascontiguousarray(arr[y0:y1, x0:x1])


def _blocks(img, W, H, grid, min_std):
    """Todas as janelas WxH de img, divididas em blocos normalizados.
    Retorna F (S, nb, db) e pesos w (S, nb) (0 = bloco liso, sem informação)."""
    gr, gc = grid
    bh, bw = H // gr, W // gc
    win = np.lib.stride_tricks.sliding_window_view(img, (H, W)).reshape(-1, H, W)
    win = win[:, :bh * gr, :bw * gc].reshape(-1, gr, bh, gc, bw).transpose(0, 1, 3, 2, 4)
    F = win.reshape(win.shape[0], gr * gc, bh * bw).astype(np.float32)
    F -= F.mean(axis=2, keepdims=True)
    ok = np.sqrt((F * F).mean(axis=2)) >= min_std
    F /= np.maximum(np.linalg.norm(F, axis=2, keepdims=True), 1e-6)
    F[~ok] = 0
    return F, ok.astype(np.float32)


def trimmed(X, W, axis=0, keep=None, min_blocks=3):
    """Média dos melhores `keep` blocos informativos (ao longo de `axis`).
    Retorna (nota, válido)."""
    keep = KEEP if keep is None else keep
    X = np.moveaxis(X, axis, -1)
    W = np.moveaxis(W, axis, -1)
    c = W.sum(axis=-1)
    Xs = -np.sort(-np.where(W > 0, X, -2.0), axis=-1)
    k = np.maximum(1, np.ceil(keep * c)).astype(int)
    cs = np.cumsum(Xs, axis=-1)
    tot = np.take_along_axis(cs, (k - 1)[..., None], axis=-1)[..., 0]
    valid = c >= min_blocks
    return np.where(valid, tot / k, -1.0), valid


def frame_weight(w):
    """Peso por frame (n,) a partir dos pesos por bloco (n, S, nb)."""
    return (w.mean(axis=2) >= 0.5).max(axis=1).astype(np.float32)


# ---------------------------------------------------- assinatura (busca grossa)
def thumb_features(th, geo: Geometry, side: str, dtype=np.float32):
    """th: (n,h,w) miniaturas cinza do quadro inteiro.
    Retorna F (n, S, nb, db) e w (n, S, nb); S = nº de posições da janela."""
    box = geo.boxA if side == "A" else geo.boxB
    size = _size(geo, side, FEAT_W, FEAT_H)
    S = (size[0] - FEAT_W + 1) * (size[1] - FEAT_H + 1)
    gr, gc = THUMB_GRID
    nb, db = gr * gc, (FEAT_H // gr) * (FEAT_W // gc)
    F = np.zeros((len(th), S, nb, db), dtype)
    w = np.zeros((len(th), S, nb), np.float32)
    for i in range(len(th)):
        img = cv2.resize(_crop(np.asarray(th[i]), box), size, interpolation=cv2.INTER_AREA).astype(np.float32)
        F[i], w[i] = _blocks(img, FEAT_W, FEAT_H, THUMB_GRID, 3.0)
    return F, w


# ---------------------------------------------------- comparação fina (frames)
def fine_size(geo: Geometry):
    H = int(np.clip(round(FINE_W / geo.ar), 40, 200))
    return FINE_W, H - H % FINE_GRID[0]


def grab_size(geo: Geometry, side: str):
    """Tamanho em que o ffmpeg deve entregar os frames deste lado."""
    return _size(geo, side, *fine_size(geo))


def fine_prepare(frames, geo: Geometry):
    """Frames RGB (já recortados e no grab_size) -> (P (n,S,nb,db), w (n,S,nb)).
    Desfoque leve: iguala uma versão borrada a uma nítida."""
    W, H = fine_size(geo)
    Ps, ws = [], []
    for f in frames:
        g = cv2.GaussianBlur(cv2.cvtColor(np.ascontiguousarray(f), cv2.COLOR_RGB2GRAY).astype(np.float32), (0, 0), 1.2)
        P, w = _blocks(g, W, H, FINE_GRID, 2.5)
        Ps.append(P)
        ws.append(w)
    if not Ps:
        nb = FINE_GRID[0] * FINE_GRID[1]
        return np.zeros((0, 1, nb, 1), np.float32), np.zeros((0, 1, nb), np.float32)
    return np.stack(Ps), np.stack(ws)


# ------------------------------------------ a partir das miniaturas guardadas
# (quadros.py: o quadro inteiro em 160x90). Recorte, redução e desfoque são um
# produto de matrizes só, para vários frames de uma vez.
@functools.lru_cache(maxsize=256)
def _operador(n_in: int, n_out: int, lo: float, hi: float, sigma: float):
    """Matriz (n_out x n_in): recorta [lo, hi] (fração do lado), reduz por área e desfoca."""
    e = lo * n_in + np.arange(n_out + 1) * (hi - lo) * n_in / n_out
    p = np.arange(n_in)
    R = np.maximum(0.0, np.minimum(e[1:, None], p + 1) - np.maximum(e[:-1, None], p))
    R /= np.maximum(R.sum(axis=1, keepdims=True), 1e-9)
    if sigma:
        r = int(round(sigma * 4))
        g = np.exp(-np.arange(-r, r + 1) ** 2 / (2 * sigma * sigma))
        i = np.arange(n_out)[:, None] + np.arange(-r, r + 1)
        m = 2 * (n_out - 1)
        i = np.abs(i) % m                                # borda espelhada
        i = np.where(i >= n_out, m - i, i)
        B = np.zeros((n_out, n_out))
        np.add.at(B, (np.arange(n_out)[:, None], i), g / g.sum())
        R = B @ R
    return R.astype(np.float32)


def _mini(frames, box, size, sigma):
    """(n, h, w) uint8 do quadro inteiro -> (n, H, W) float32 da região `box`."""
    n, h, w = frames.shape
    W, H = size
    Rx = _operador(w, W, float(box[0]), float(box[2]), sigma).T
    Ry = _operador(h, H, float(box[1]), float(box[3]), sigma)
    X = (frames.reshape(n * h, w).astype(np.float32) @ Rx).reshape(n, h, W)
    return np.matmul(Ry, X)


def _blocos(T, W, H, grid, min_std):
    """_blocks() para vários frames de uma vez: F (n, S, nb, db) e pesos (n, S, nb)."""
    gr, gc = grid
    bh, bw = H // gr, W // gc
    n = len(T)
    if T.shape[1:] == (H, W):
        win = T[:, None]
    else:
        win = np.lib.stride_tricks.sliding_window_view(T, (H, W), axis=(1, 2)).reshape(n, -1, H, W)
    S = win.shape[1]
    win = win[:, :, :bh * gr, :bw * gc].reshape(n, S, gr, bh, gc, bw).transpose(0, 1, 2, 4, 3, 5)
    F = win.reshape(n, S, gr * gc, bh * bw).astype(np.float32)
    F -= F.mean(axis=3, keepdims=True)
    q = np.einsum("nsbd,nsbd->nsb", F, F)
    ok = np.sqrt(q / F.shape[3]) >= min_std
    F *= np.where(ok, 1 / np.maximum(np.sqrt(q), 1e-6), 0).astype(np.float32)[..., None]
    return F, ok.astype(np.float32)


def mini_features(frames, geo: Geometry, side: str, dtype=np.float32, lote=2000):
    """thumb_features() a partir das miniaturas guardadas."""
    box = geo.boxA if side == "A" else geo.boxB
    size = _size(geo, side, FEAT_W, FEAT_H)
    Fs, ws = [], []
    for a in range(0, len(frames), lote):
        F, w = _blocos(_mini(frames[a:a + lote], box, size, 0.0), FEAT_W, FEAT_H, THUMB_GRID, 3.0)
        Fs.append(F.astype(dtype))
        ws.append(w)
    if not Fs:
        S = (size[0] - FEAT_W + 1) * (size[1] - FEAT_H + 1)
        nb = THUMB_GRID[0] * THUMB_GRID[1]
        return np.zeros((0, S, nb, FEAT_W * FEAT_H // nb), dtype), np.zeros((0, S, nb), np.float32)
    return np.concatenate(Fs), np.concatenate(ws)


def mini_prepare(frames, geo: Geometry, side: str):
    """fine_prepare() a partir das miniaturas guardadas."""
    W, H = fine_size(geo)
    if not len(frames):
        nb = FINE_GRID[0] * FINE_GRID[1]
        return np.zeros((0, 1, nb, 1), np.float32), np.zeros((0, 1, nb), np.float32)
    box = geo.boxA if side == "A" else geo.boxB
    return _blocos(_mini(frames, box, grab_size(geo, side), 1.2), W, H, FINE_GRID, 2.5)


def fine_pares(A, B, keep=None):
    """Semelhança do frame k de A com o frame k de B (mesma quantidade dos dois
    lados), na melhor posição da janela. Retorna (n,)."""
    Pa, wa = A
    Pb, wb = B
    if not len(Pa):
        return np.zeros(0, np.float32)
    X = np.einsum("nabd,nsbd->nasb", Pa, Pb, optimize=True)
    sc, _ = trimmed(X, wa[:, :, None] * wb[:, None], axis=3, keep=keep)
    return sc.max(axis=(1, 2))


def fine_sim(A, B, keep=None):
    """Melhor semelhança (0-1) entre cada frame de A e cada frame de B,
    testando todas as posições da janela. A=(P,w), B=(P,w). Retorna (n, m).
    keep: fração de blocos usada (os melhores); padrão = KEEP."""
    Pa, wa = A
    Pb, wb = B
    n, Sa, nb, db = Pa.shape
    m, Sb = Pb.shape[:2]
    if n == 0 or m == 0:
        return np.zeros((n, m), np.float32)
    X = np.einsum("ijd,kjd->jik", Pa.reshape(n * Sa, nb, db), Pb.reshape(m * Sb, nb, db), optimize=True)
    Wt = wa.reshape(n * Sa, nb).T[:, :, None] * wb.reshape(m * Sb, nb).T[:, None, :]
    sc, _ = trimmed(X, Wt, axis=0, keep=keep)
    return sc.reshape(n, Sa, m, Sb).max(axis=(1, 3))


# ------------------------------------------------- ajuste por pontos-chave
def refine(geo: Geometry, est, cA, cB, wa, ha, wb, hb, allow_lock: bool) -> Geometry | None:
    """est: lista de (escala, tx, ty) que levam pixels do quadro A (wa x ha)
    para o quadro B (wb x hb). Recalcula a região comum.
    Se a posição varia entre cenas, mantém a faixa deslizante nesse eixo."""
    if not est:
        return None
    est = np.array(est, float)
    big_is_B = geo.strip != "A"
    if big_is_B:
        s, txs, tys = est[:, 0], est[:, 1], est[:, 2]
        small_c, sw, sh = cA, wa, ha
        big_c, bw, bh = cB, wb, hb
    else:                                   # inverte: leva pixels de B para A
        s, txs, tys = 1 / est[:, 0], -est[:, 1] / est[:, 0], -est[:, 2] / est[:, 0]
        small_c, sw, sh = cB, wb, hb
        big_c, bw, bh = cA, wa, ha
    sc = float(np.median(s))
    if not sc > 0:
        return None
    tx, ty = float(np.median(txs)), float(np.median(tys))
    sx0, sy0, sx1, sy1 = small_c[0] * sw, small_c[1] * sh, small_c[2] * sw, small_c[3] * sh
    bx0, by0, bx1, by1 = big_c[0] * bw, big_c[1] * bh, big_c[2] * bw, big_c[3] * bh

    free = geo.axis if geo.strip else ""
    if free and allow_lock and len(est) >= 4:
        spread = np.std(tys if free == "y" else txs)
        if spread < 0.015 * ((by1 - by0) if free == "y" else (bx1 - bx0)):
            free = ""                       # posição fixa: trava o recorte

    def axis_fit(s0, s1, t, b0, b1):
        """Mapeia o intervalo [s0,s1] do lado menor; recorta ao que existe no maior."""
        m0, m1 = sc * s0 + t, sc * s1 + t
        i0, i1 = max(m0, b0), min(m1, b1)
        return (i0 - t) / sc, (i1 - t) / sc, i0, i1

    if free == "x":
        nsx0, nsx1, nbx0, nbx1 = sx0, sx1, bx0, bx1
        frac = min(1.0, sc * (sx1 - sx0) / (bx1 - bx0))
    else:
        nsx0, nsx1, nbx0, nbx1 = axis_fit(sx0, sx1, tx, bx0, bx1)
    if free == "y":
        nsy0, nsy1, nby0, nby1 = sy0, sy1, by0, by1
        frac = min(1.0, sc * (sy1 - sy0) / (by1 - by0))
    else:
        nsy0, nsy1, nby0, nby1 = axis_fit(sy0, sy1, ty, by0, by1)
    if nsx1 - nsx0 < 0.3 * (sx1 - sx0) or nsy1 - nsy0 < 0.3 * (sy1 - sy0):
        return None
    if free and frac > 0.97:
        free = ""
        # janela praticamente do tamanho da faixa: usa a interseção normal
        if geo.axis == "y":
            nsy0, nsy1, nby0, nby1 = axis_fit(sy0, sy1, ty, by0, by1)
        else:
            nsx0, nsx1, nbx0, nbx1 = axis_fit(sx0, sx1, tx, bx0, bx1)

    def inset(a0, a1, k=0.01):
        d = (a1 - a0) * k
        return a0 + d, a1 - d
    nsx0, nsx1 = inset(nsx0, nsx1)
    nsy0, nsy1 = inset(nsy0, nsy1)
    if not free:
        nbx0, nbx1 = inset(nbx0, nbx1)
        nby0, nby1 = inset(nby0, nby1)
    small_box = (nsx0 / sw, nsy0 / sh, nsx1 / sw, nsy1 / sh)
    big_box = (nbx0 / bw, nby0 / bh, nbx1 / bw, nby1 / bh)
    ar = (nsx1 - nsx0) / (nsy1 - nsy0)
    boxA, boxB = (small_box, big_box) if big_is_B else (big_box, small_box)
    if free:
        return Geometry(geo.name, boxA, boxB, geo.strip, free, frac, ar)
    name = geo.name.replace(", com posição variando por cena", "")
    return Geometry(name, boxA, boxB, "", "y", 1.0, ar)
