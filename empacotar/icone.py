"""Desenha o ícone do programa (codigo\\icone.ico): as duas faixas de som, a do original e a do português, batendo na agulha.

    python empacotar\\icone.py
"""
import math
from pathlib import Path

from PIL import Image, ImageDraw

AQUI = Path(__file__).resolve().parent
LADO, K = 256, 4                                               # desenhado 4 vezes maior e reduzido: as bordas ficam lisas


def ondas(d, y, cor, alturas, passo, larg):
    for k, h in enumerate(alturas):
        x = 34 + k * passo
        d.rounded_rectangle([x * K, (y - h) * K, (x + larg) * K, (y + h) * K], radius=larg * K / 2, fill=cor)


def desenho(poucas):
    """poucas: menos barras e mais grossas, para os tamanhos pequenos."""
    im = Image.new("RGBA", (LADO * K, LADO * K))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([0, 0, LADO * K - 1, LADO * K - 1], radius=54 * K, fill="#26262c")
    n, passo, larg = (5, 40, 26) if poucas else (10, 19.5, 11)
    alturas = [18 + 24 * abs(math.sin(1.1 + k * (2.2 if poucas else 1.25))) for k in range(n)]
    ondas(d, 82, "#6ea0ee", alturas, passo, larg)
    ondas(d, 174, "#6fdba6", alturas, passo, larg)
    w = 9 if poucas else 5
    d.rounded_rectangle([(128 - w) * K, 22 * K, (128 + w) * K, 234 * K], radius=w * K, fill="#ff5a45")
    return im


def main():
    fotos = []
    for lado in (256, 128, 64, 48, 40, 32, 24, 20, 16):
        fotos.append(desenho(lado < 40).resize((lado, lado), Image.Resampling.LANCZOS))
    alvo = AQUI.parent / "codigo" / "icone.ico"
    fotos[0].save(alvo, format="ICO", sizes=[f.size for f in fotos], append_images=fotos[1:])
    print(alvo)


if __name__ == "__main__":
    main()
