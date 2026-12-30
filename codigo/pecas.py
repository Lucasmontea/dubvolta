"""
pecas — as peças das telas: a paleta, as letras, os botões, as abas, as listas, a barra do episódio, as etiquetas e as prévias.

Só desenho: nada aqui sabe o que é uma comparação. O que muda de um sistema para o outro está no sistema.py.
"""
from __future__ import annotations

import math
import tkinter as tk
from tkinter import font as tkfont

import numpy as np
from PIL import Image, ImageDraw, ImageTk

import sistema
from montagem import curva
from sistema import letra, px

PRETO, FUNDO, PAINEL, LINHA = "#0b0b0c", "#1c1c1f", "#28282d", "#3a3a41"
TEXTO, FRACO, ACESO, DESTAQUE = "#d6d6da", "#8b8b93", "#ffffff", "#e8563f"
BOTAO, SOBRE = "#3a3a41", "#4a4a53"
# de quem é cada coisa: verde é português, azul é original, vermelho é o que falta, amarelo é só um aviso
VERDE, AZUL, FALTA, AVISO = "#7ae0b2", "#93c0fa", "#ff9d92", "#e9c46a"
LETRA, LETRA_P, TITULO, NUMEROS = letra(12), letra(11), letra(11, "bold"), letra(12, nome=sistema.NUMEROS)


def _rgb(cor):
    return np.array([int(cor[i:i + 2], 16) for i in (1, 3, 5)], np.uint8)


def encurtar(texto, fonte, larg, no_fim=False):
    """O texto inteiro, ou com um … no meio: num nome de arquivo, o começo e o fim é que dizem qual é. no_fim: para uma frase."""
    if fonte.measure(texto) <= larg:
        return texto

    def corta(n):
        fim = 0 if no_fim else n // 3
        return texto[:n - fim].rstrip() + "…" + texto[len(texto) - fim:].lstrip()
    a, z = 0, len(texto)                                   # quantas letras cabem
    while a < z:
        n = (a + z + 1) // 2
        a, z = (n, z) if fonte.measure(corta(n)) <= larg else (a, n - 1)
    return corta(a)


# ------------------------------------------------------------------ botões
def _icone(w, nome, cor=TEXTO):
    """O desenho de um botão, guardado na janela dele."""
    prontos = w._root().__dict__.setdefault("_icones", {})
    if (nome, cor) not in prontos:
        prontos[nome, cor] = ImageTk.PhotoImage(_desenho(nome, cor, px(16)), master=w)
    return prontos[nome, cor]


def _desenho(nome, cor, lado=16):
    k = 8
    im = Image.new("RGBA", (lado * k, lado * k), (0, 0, 0, 0))
    d, u = ImageDraw.Draw(im), lado * k / 16
    poli = lambda *p: d.polygon([(x * u, y * u) for x, y in p], fill=cor)                 # noqa: E731
    caixa = lambda x0, y0, x1, y1: d.rectangle((x0 * u, y0 * u, x1 * u, y1 * u), fill=cor)     # noqa: E731
    risco = lambda w, *p: d.line([(x * u, y * u) for x, y in p], fill=cor, width=round(w * u), joint="curve")     # noqa: E731
    if nome == "tocar":
        poli((4, 2), (14, 8), (4, 14))
    elif nome == "parar":
        caixa(3.5, 2.5, 6.8, 13.5), caixa(9.2, 2.5, 12.5, 13.5)
    elif nome in ("antes", "depois"):                    # corte anterior e seguinte
        f = (lambda x: x) if nome == "depois" else (lambda x: 16 - x)
        poli((f(3), 3), (f(10.5), 8), (f(3), 13)), poli((f(11), 3), (f(13), 3), (f(13), 13), (f(11), 13))
    elif nome in ("menos1", "mais1"):                    # um frame
        f = (lambda x: x) if nome == "mais1" else (lambda x: 16 - x)
        poli((f(4), 3.5), (f(5.6), 3.5), (f(5.6), 12.5), (f(4), 12.5)), poli((f(7.5), 3.5), (f(13), 8), (f(7.5), 12.5))
    elif nome == "seta":
        poli((4, 1.5), (13, 9.2), (8.6, 9.6), (11, 14), (9, 15), (6.8, 10.6), (4, 13.4))
    elif nome == "lamina":
        poli((2, 5), (14, 5), (14, 11), (11.5, 11), (10.5, 9.8), (5.5, 9.8), (4.5, 11), (2, 11))
        d.rectangle((5 * u, 6.9 * u, 11 * u, 7.9 * u), fill=(0, 0, 0, 0))
    elif nome == "fade":
        n = [i / 14 for i in range(15)]
        risco(1.5, *[(2 + 12 * x, 13 - 10 * curva(x)) for x in n]), risco(1.5, *[(2 + 12 * x, 13 - 10 * curva(1 - x)) for x in n])
    elif nome == "completar":
        caixa(1.5, 9, 5, 14), caixa(11, 9, 14.5, 14), caixa(6.4, 9, 9.6, 14)
        risco(1.4, (8, 1), (8, 6)), poli((5.4, 4.4), (10.6, 4.4), (8, 7.8))
    elif nome in ("desfazer", "refazer"):
        f = (lambda x: x) if nome == "desfazer" else (lambda x: 16 - x)
        arco = [(f(8 - 5 * math.cos(a)), 9.5 - 5 * math.sin(a)) for a in np.linspace(.55, 3.6, 20)]
        risco(1.7, *arco), poli((f(1), 6.8), (f(7.4), 7.6), (f(2.6), 1.6))
    elif nome == "cortar":                               # uma linha que parte o pedaço em dois
        caixa(1, 5, 6.2, 12), caixa(9.8, 5, 15, 12), risco(1.3, (8, 1.5), (8, 15))
    elif nome == "apagar":
        caixa(3.6, 5.4, 12.4, 14.6), caixa(2, 3, 14, 4.5), caixa(6, 1.4, 10, 3)
        for x in (6, 9.2):
            d.rectangle((x * u, 7 * u, (x + .8) * u, 13 * u), fill=(0, 0, 0, 0))
    elif nome in ("filme", "sem_filme"):                 # o botão que apaga uma faixa de vídeo
        caixa(1, 3, 15, 13)
        for y in (4.2, 10.2):
            for x in (2.2, 5.4, 8.6, 11.8):
                d.rectangle((x * u, y * u, (x + 1.8) * u, (y + 1.6) * u), fill=(0, 0, 0, 0))
        if nome == "sem_filme":
            d.line([(1.5 * u, 14.5 * u), (14.5 * u, 1.5 * u)], fill=(0, 0, 0, 0), width=round(4 * u))
            risco(1.6, (1.5, 14.5), (14.5, 1.5))
    elif nome == "uma":
        d.rectangle((2 * u, 3.5 * u, 14 * u, 12.5 * u), outline=cor, width=round(1.4 * u))
    elif nome == "duas":
        for x in (.6, 8.6):
            d.rectangle((x * u, 4.5 * u, (x + 6.8) * u, 11.5 * u), outline=cor, width=round(1.4 * u))
    elif nome == "lista":                                # o pool: um quadrinho e um nome por linha
        for y in (2, 7, 12):
            caixa(1.5, y, 5, y + 2.4), caixa(6.6, y + .4, 14.5, y + 2)
    elif nome == "copiar":
        d.rectangle((5.6 * u, 1.6 * u, 14 * u, 10.4 * u), outline=cor, width=round(1.4 * u)), caixa(2, 5.6, 10.4, 14.4)
    elif nome == "colar":                                # um trecho que entra entre dois
        caixa(1, 9.4, 4.6, 14), caixa(11.4, 9.4, 15, 14), caixa(5.8, 9.4, 10.2, 14)
        d.rectangle((3.6 * u, 1.2 * u, 12.4 * u, 7 * u), outline=cor, width=round(1.4 * u))
    elif nome == "tudo":
        risco(1.5, (2, 3), (2, 13)), risco(1.5, (14, 3), (14, 13)), risco(1.5, (5, 8), (11, 8))
        poli((3.4, 8), (6.6, 5.4), (6.6, 10.6)), poli((12.6, 8), (9.4, 5.4), (9.4, 10.6))
    return im.resize((lado, lado), Image.LANCZOS)


class Botao(tk.Label):
    """Um botão chato e escuro (os do Mac não aceitam cor). dica: o que aparece, com o mouse em cima, onde dicas() escreve."""

    def __init__(self, pai, texto="", acao=None, icone=None, dica="", cor=BOTAO, tinta=TEXTO, dicas=None, **kw):
        self.icone, self.tinta, self.nome = icone, tinta, texto
        self.folga = kw.pop("padx", px(10))
        super().__init__(pai, text=texto, bg=cor, fg=tinta, font=kw.pop("font", LETRA), padx=self.folga, pady=kw.pop("pady", px(4)), **kw)
        if icone:                                        # (só com desenho, a folga em volta dele tem de vir na largura)
            self.configure(image=_icone(self, icone, tinta), height=px(25))
            self.encurtar(not texto)
        self.acao, self.cor, self.vivo, self.aceso, self.dicas = acao, cor, True, None, dicas
        self.bind("<Enter>", lambda e: (self._pintar(True), dicas and dicas(dica)))
        self.bind("<Leave>", lambda e: (self._pintar(False), dicas and dicas("")))
        self.bind("<ButtonRelease-1>", self._soltou)

    def _soltou(self, e):
        if self.vivo and self.acao and 0 <= e.x < self.winfo_width() and 0 <= e.y < self.winfo_height():
            self.acao()

    def _pintar(self, sobre):
        if self.aceso:
            self["bg"] = self.aceso
        elif not self.vivo:                              # (um botão colorido que não serve agora não chama a atenção)
            self["bg"] = self.cor if self.cor != DESTAQUE else BOTAO
        else:
            claro = "#" + "".join(f"{min(255, int(c) + 22):02x}" for c in _rgb(self.cor))
            self["bg"] = claro if sobre else self.cor

    def ligar(self, sim=True):
        sim = bool(sim)
        if sim != self.vivo:
            self.vivo = sim
            tinta = self.tinta if sim else "#5d5d65"
            self.configure(fg=tinta, **({"image": _icone(self, self.icone, tinta)} if self.icone else {}))
            self._pintar(False)

    def tingir(self, cor):
        """Outra cor de base: a de destaque é só do botão que é o próximo passo."""
        if cor != self.cor:
            self.cor = cor
            self._pintar(False)

    def acender(self, cor):
        """cor de quem está ligado; None apaga."""
        self.aceso = cor
        self._pintar(False)

    def trocar(self, icone):
        if icone != self.icone:
            self.icone = icone
            self["image"] = _icone(self, icone, self.tinta)

    def encurtar(self, sim):
        """Só o desenho, sem o nome: para quando a janela é estreita."""
        self.configure(**(dict(compound="none", width=px(16) + 2 * self.folga) if sim else dict(compound="left", width=0)))


class Chave(tk.Frame):
    """Uma chavinha de ligar e desligar, com o nome ao lado."""

    def __init__(self, pai, texto, acao, dica="", dicas=None, fundo=PAINEL, fonte=LETRA_P, desligada=FRACO):
        super().__init__(pai, bg=fundo)
        self.sim, self.fundo, self.pino, self.desligada = None, fundo, tk.Label(self, bg=fundo, bd=0), desligada
        self.txt = tk.Label(self, text=texto, bg=fundo, fg=TEXTO, font=fonte, bd=0, padx=0)
        self.pino.pack(side="left")
        self.txt.pack(side="left", padx=(px(5), 0))
        for w in (self, self.pino, self.txt):
            w.bind("<ButtonRelease-1>", lambda e: acao())
            w.bind("<Enter>", lambda e: dicas and dicas(dica))
            w.bind("<Leave>", lambda e: dicas and dicas(""))
        self.por(False)

    def por(self, sim):
        if sim != self.sim:
            self.sim = sim
            self.pino["image"] = self._desenho(sim, px(24), px(14))
            self.txt["fg"] = TEXTO if sim else self.desligada

    def _desenho(self, sim, larg, alt):
        prontos = self._root().__dict__.setdefault("_icones", {})
        if ("chave", sim, self.fundo) not in prontos:
            k = 8
            im = Image.new("RGB", (larg * k, alt * k), self.fundo)
            d, r = ImageDraw.Draw(im), alt * k / 2
            d.rounded_rectangle((0, 0, larg * k - 1, alt * k - 1), r, fill="#3f9a70" if sim else "#55555e")
            x, m = larg * k - r if sim else r, .115 * alt * k
            d.ellipse((x - r + m, m, x + r - m, alt * k - m), fill="#ffffff" if sim else "#c4c4ca")
            prontos["chave", sim, self.fundo] = ImageTk.PhotoImage(im.resize((larg, alt), Image.LANCZOS), master=self)
        return prontos["chave", sim, self.fundo]


# ------------------------------------------------------------------ a janela
class Abas(tk.Frame):
    """A janela inteira: os nomes das abas numa faixa e, embaixo dela, a página escolhida. mudou() avisa quando ela troca."""

    def __init__(self, pai, mudou=lambda: None):
        super().__init__(pai, bg=PRETO)
        self.mudou, self.paginas, self.atual = mudou, {}, None
        self.faixa = tk.Frame(self, bg=PAINEL)
        self.faixa.pack(fill="x", pady=(0, 1))

    def add(self, pagina, text):
        nome = tk.Label(self.faixa, text=text, bg=PAINEL, fg=FRACO, font=letra(13, "bold"), padx=px(15), pady=px(9))
        nome.pack(side="left")
        risco = tk.Frame(nome, bg=PAINEL, height=px(2))
        risco.place(relx=0, rely=1, relwidth=1, anchor="sw")
        self.paginas[pagina] = nome, risco
        nome.bind("<Button-1>", lambda e: self.select(pagina))
        nome.bind("<Enter>", lambda e: nome.configure(fg=ACESO))
        nome.bind("<Leave>", lambda e: nome.configure(fg=ACESO if self.atual is pagina else FRACO))
        if self.atual is None:
            self._por(pagina)

    def _por(self, pagina):
        if self.atual is not None:
            self.atual.pack_forget()
        self.atual = pagina
        for p, (nome, risco) in self.paginas.items():
            nome["fg"], risco["bg"] = (ACESO, DESTAQUE) if p is pagina else (FRACO, PAINEL)
        pagina.pack(fill="both", expand=True)

    def select(self, qual=None):
        """Sem dizer qual, devolve o nome da que está na frente. qual: a página, ou a posição dela."""
        if qual is None:
            return str(self.atual)
        pagina = list(self.paginas)[qual] if isinstance(qual, int) else qual
        if pagina is not self.atual:
            self._por(pagina)
            self.mudou()


class Andamento(tk.Frame):
    """A faixa do que está sendo feito: o passo, quanto já foi e o botão de cancelar."""

    def __init__(self, pai, cancelar):
        super().__init__(pai, bg=PAINEL)
        trilho = tk.Frame(self, bg=FUNDO, height=px(3))
        trilho.pack(side="bottom", fill="x")
        self.cheio = tk.Frame(trilho, bg=DESTAQUE)
        self.botao = Botao(self, "Cancelar", cancelar)
        self.botao.pack(side="right", padx=px(12), pady=px(5))
        self.pct = tk.Label(self, bg=PAINEL, fg=FRACO, font=NUMEROS, width=5, anchor="e")
        self.pct.pack(side="right")
        self.txt = tk.Label(self, bg=PAINEL, fg=TEXTO, font=LETRA, anchor="w", width=1)
        self.txt.pack(side="left", fill="x", expand=True, padx=(px(12), 0))
        self.fonte, self.inteiro = tkfont.Font(font=LETRA), ""
        self.txt.bind("<Configure>", lambda e: self.por(texto=self.inteiro))

    def por(self, f=None, texto=None):
        """f: de 0 a 1; None deixa a barra onde está."""
        if texto is not None:
            self.inteiro = texto
            self.txt["text"] = encurtar(texto, self.fonte, max(px(100), self.txt.winfo_width() - px(4)))
        if f is not None:
            self.cheio.place(relwidth=max(0.0, min(1.0, f)), relheight=1)
            self.pct["text"] = f"{min(1.0, f) * 100:.0f}%"


def campo(pai, var, **kw):
    """Uma linha de texto que se pode mudar."""
    return tk.Entry(pai, textvariable=var, bg=FUNDO, fg=TEXTO, insertbackground=ACESO, selectbackground="#4a6fa5",
                    selectforeground=ACESO, font=kw.pop("font", LETRA), relief="flat", bd=0, highlightthickness=1,
                    highlightbackground=LINHA, highlightcolor=FRACO, **kw)


class Nota(tk.Frame):
    """Um texto curto, pronto para copiar, que dá para mudar antes. A primeira linha é o título dele.

    copiou(texto) no botão de copiar; outro() no que troca o formato."""

    def __init__(self, pai, copiou, outro, fundo=PAINEL, larg=520):
        super().__init__(pai, bg=fundo, width=px(larg))
        self.copiou = copiou
        lado = tk.Frame(self, bg=fundo)
        lado.pack(side="right", fill="y", padx=(px(6), 0))
        self.botao = Botao(lado, "Copiar", self.copiar, icone="copiar")
        self.botao.pack(fill="x")
        Botao(lado, "Outro formato", outro, font=LETRA_P, pady=px(3), tinta=FRACO, cor=fundo).pack(fill="x", pady=(px(4), 0))
        self.t = t = tk.Text(self, width=1, height=4, bg=FUNDO, fg=TEXTO, font=letra(13), wrap="word", undo=True, relief="flat", bd=0,
                             padx=px(12), pady=px(7), insertbackground=ACESO, selectbackground="#4a6fa5", selectforeground=ACESO,
                             highlightthickness=1, highlightbackground=LINHA, highlightcolor=FRACO, spacing3=px(2))
        t.pack(side="left", fill="both", expand=True)
        t.tag_configure("titulo", font=letra(14, "bold"), foreground=ACESO)
        t.tag_configure("risco", foreground="#5c5c66")
        t.bind("<KeyRelease>", lambda e: self._pintar())
        t.bind("<Configure>", lambda e: self._altura())

    def por(self, texto):
        self.t.delete("1.0", "end")
        self.t.insert("1.0", texto)
        self.t.edit_reset()
        self._pintar()

    def ler(self):
        return self.t.get("1.0", "end").strip()

    def copiar(self):
        self.clipboard_clear()
        self.clipboard_append(self.ler())
        self.copiou(self.ler())
        self.botao["text"] = "Copiado"
        self.after(1500, lambda: self.botao.configure(text="Copiar"))

    def _pintar(self):
        t = self.t
        for tag in ("titulo", "risco"):
            t.tag_remove(tag, "1.0", "end")
        t.tag_add("titulo", "1.0", t.search(" = ", "1.0", "1.end") or "1.end")
        if onde := t.search("─", "1.0", "end"):
            t.tag_add("risco", onde, onde + " lineend")
        self._altura()

    def _altura(self):
        """Quantas linhas ele ocupa, contando as que passam para baixo."""
        if self.t.winfo_width() > px(50):
            linhas = max(3, min(8, self.t.count("1.0", "end", "displaylines", return_ints=True) or 3))
            if int(self.t["height"]) != linhas:
                self.t["height"] = linhas


class Tabela(tk.Frame):
    """Uma lista que rola. colunas: [(título, largura)], com None em quem fica com o que sobrar; o que não cabe perde o meio, ou
    o fim, se a coluna for (título, largura, "fim").

    Cada linha é (chave, células), e cada célula um texto ou (texto, cor). Uma linha com a chave None é um título no meio da
    lista. escolheu(chave), abriu(chave) nos dois cliques, e botoes = {posição da coluna: o que um clique nela faz}."""

    def __init__(self, pai, colunas, escolheu=None, abriu=None, botoes=None, titulos=False, varias=False, fundo=FUNDO,
                 fonte=LETRA, alto=24, linhas=0):
        super().__init__(pai, bg=fundo)
        self.colunas, self.no_fim = [c[:2] for c in colunas], [len(c) > 2 for c in colunas]
        self.escolheu, self.abriu, self.botoes = escolheu, abriu, botoes or {}
        self.varias, self.fundo, self.alto = varias, fundo, px(alto)
        self.fonte, self.pequena = tkfont.Font(font=fonte), tkfont.Font(font=TITULO)
        self.dados, self.sel, self.sobre, self.lugar = [], [], None, {}      # lugar: {chave: (posição, y)}
        self.topo = tk.Canvas(self, bg=fundo, height=px(20), highlightthickness=0, bd=0) if titulos else None
        if titulos:
            self.topo.pack(fill="x")
        self.c = c = tk.Canvas(self, bg=fundo, highlightthickness=0, bd=0, takefocus=1, yscrollincrement=1, width=px(80),
                               height=max(1, linhas * self.alto))
        c.pack(fill="both", expand=True)
        self.trilho = tk.Frame(c, bg="#5c5c66")          # onde se está na lista, quando ela não cabe; dá para puxar
        self.trilho.bind("<B1-Motion>", lambda e: c.yview_moveto(
            (e.y_root - c.winfo_rooty() - self.trilho.winfo_height() / 2) / max(1, c.winfo_height())))
        c["yscrollcommand"] = self._trilho
        c.bind("<Configure>", lambda e: self._desenhar())
        c.bind("<Motion>", lambda e: self._passou(self._em(e)))
        c.bind("<Leave>", lambda e: self._passou(None))
        c.bind("<Button-1>", self._clicou)
        c.bind("<Double-ButtonRelease-1>", lambda e: self.abriu and (k := self._em(e)) is not None and self._coluna(e.x) not in
               self.botoes and self.abriu(k))
        c.bind("<Up>", lambda e: self._andar(-1))
        c.bind("<Down>", lambda e: self._andar(1))
        sistema.rolar(c, self.rolar)

    # ------------------------------------------------ o que há nela
    def por(self, linhas):
        """Troca as linhas. A escolhida continua escolhida, se ainda estiver na lista."""
        self.dados = [(k, [x if isinstance(x, tuple) else (x, TEXTO) for x in cs]) for k, cs in linhas]
        tem = {k for k, _ in self.dados}
        self.sel = [k for k in self.sel if k in tem]
        self._desenhar()

    def escolher(self, *chaves, avisar=True, rolar=True):
        self.sel = [k for k in chaves if k in self.lugar]
        self._marcar()
        if self.sel:
            if rolar:
                self.mostrar(self.sel[-1])
            if avisar and self.escolheu:
                self.escolheu(self.sel[-1])

    def mostrar(self, chave):
        """Rola até esta linha aparecer inteira."""
        y, alto, tudo = self.lugar[chave][1], self.c.winfo_height(), len(self.dados) * self.alto
        if alto > 1 and not self.c.canvasy(0) <= y <= self.c.canvasy(alto) - self.alto:
            self.c.yview_moveto((y if y < self.c.canvasy(0) else y + self.alto - alto) / max(1, tudo))

    # ------------------------------------------------ desenho
    def _larguras(self):
        """[(x, largura)] de cada coluna."""
        larg, folga = self.c.winfo_width(), px(10)
        fixas = [px(w) for _, w in self.colunas if w]
        cada = max(px(40), (larg - 2 * folga - sum(fixas)) / max(1, len(self.colunas) - len(fixas)))
        x, out = folga, []
        for _, w in self.colunas:
            w = px(w) if w else cada
            out.append((x, w - px(10)))
            x += w
        return out

    def _desenhar(self):
        c, onde, topo = self.c, self._larguras(), self.c.canvasy(0)
        c.delete("all")
        self.lugar = {}
        for n, (k, cs) in enumerate(self.dados):
            y = n * self.alto
            if k is None:
                c.create_text(onde[0][0], y + self.alto / 2 + px(2), text=cs[0][0], fill=FRACO, font=self.pequena, anchor="w")
                continue
            self.lugar[k] = n, y
            c.create_rectangle(0, y, c.winfo_width(), y + self.alto, width=0, fill=self.fundo, tags=(f"f{n}",))
            for col, ((x, larg), (txt, cor), no_fim) in enumerate(zip(onde, cs, self.no_fim)):
                if txt:
                    txt = encurtar(str(txt), self.fonte, larg, no_fim)
                    if col in self.botoes and len(txt) > 1:                      # (o ✕ já se explica sozinho)
                        c.create_rectangle(x, y + px(3), x + self.fonte.measure(txt) + px(14), y + self.alto - px(3), width=0, fill=BOTAO)
                        x += px(7)
                    c.create_text(x, y + self.alto / 2, text=txt, fill=cor, font=self.fonte, anchor="w")
        c["scrollregion"] = 0, 0, c.winfo_width(), max(1, len(self.dados) * self.alto)
        c.yview_moveto(topo / max(1, len(self.dados) * self.alto))
        if self.topo:
            self.topo.delete("all")
            for (x, _), (nome, _) in zip(onde, self.colunas):
                self.topo.create_text(x, px(11), text=nome, fill=FRACO, font=self.pequena, anchor="w")
        self._marcar()

    def _marcar(self):
        for k, (n, _) in self.lugar.items():
            self.c.itemconfigure(f"f{n}", fill="#4a4a53" if k in self.sel else "#2c2c32" if k == self.sobre else self.fundo)

    def _trilho(self, a, b):
        a, b = float(a), float(b)
        if b - a < 1:
            self.trilho.place(relx=1, x=-px(6), width=px(5), rely=a, relheight=b - a)
        else:
            self.trilho.place_forget()

    # ------------------------------------------------ mouse e teclado
    def _em(self, e):
        n = int(self.c.canvasy(e.y) // self.alto)
        return self.dados[n][0] if 0 <= n < len(self.dados) else None

    def _coluna(self, x):
        return next((n for n, (x0, w) in enumerate(self._larguras()) if x0 <= x < x0 + w + px(10)), None)

    def _passou(self, k):
        if k != self.sobre:
            self.sobre = k
            self._marcar()

    def _clicou(self, e):
        self.c.focus_set()
        k = self._em(e)
        if k is None:
            return
        if (faz := self.botoes.get(self._coluna(e.x))) is not None:
            return faz(k)
        if self.varias and e.state & sistema.VARIAS:       # uma a mais, ou uma a menos
            self.escolher(*([x for x in self.sel if x != k] if k in self.sel else [*self.sel, k]))
        elif self.varias and e.state & 0x1 and self.sel:   # ⇧: da escolhida até aqui
            a, z = sorted((self.lugar[self.sel[0]][0], self.lugar[k][0]))
            self.escolher(self.sel[0], *(x for x, _ in self.dados[a:z + 1] if x not in (None, self.sel[0])))
        else:
            self.escolher(k)

    def _andar(self, d):
        chaves = list(self.lugar)
        if chaves:
            n = chaves.index(self.sel[-1]) + d if self.sel else 0
            self.escolher(chaves[max(0, min(len(chaves) - 1, n))])
        return "break"

    def rolar(self, d):
        if self.c.yview() != (0.0, 1.0):
            self.c.yview_scroll(round(-d), "units")


class Passos(tk.Frame):
    """O que fazer, em ordem: um número e uma frase por linha."""

    def __init__(self, pai, passos, fundo=FUNDO):
        super().__init__(pai, bg=fundo)
        for n, passo in enumerate(passos, 1):
            linha = tk.Frame(self, bg=fundo)
            linha.pack(fill="x", pady=px(5))
            tk.Label(linha, text=str(n), bg=PAINEL, fg=ACESO, font=letra(14, "bold"), width=2, pady=px(4)).pack(side="left")
            tk.Label(linha, text=passo, bg=fundo, fg=TEXTO, font=letra(14), anchor="w").pack(side="left", padx=px(12))


class Mapa(tk.Canvas):
    """O episódio inteiro numa barra, com os minutos embaixo. escolheu(chave) num clique; diz(texto) com o mouse em cima."""
    PASSOS = (30, 60, 120, 300, 600, 900, 1800, 3600)    # segundos entre os números

    def __init__(self, pai, escolheu, diz=lambda txt: None, fundo=PAINEL):
        super().__init__(pai, bg=fundo, height=px(44), highlightthickness=0, bd=0)
        self.escolheu, self.diz, self.fonte, self.forte = escolheu, diz, tkfont.Font(font=LETRA_P), tkfont.Font(font=TITULO)
        self.dura, self.trechos, self.marcas, self.sel = 0, [], [], None
        self.bind("<Configure>", lambda e: self._desenhar())
        self.bind("<Motion>", lambda e: self._passou(self._em(e.x)))
        self.bind("<Leave>", lambda e: self._passou(None))
        self.bind("<Button-1>", lambda e: (t := self._em(e.x)) and t[-1] is not None and self.escolheu(t[-1]))

    def por(self, dura, trechos, marcas=()):
        """trechos: [(começo, fim, cor, nome, o que dizer, chave)], em segundos; marcas: [(quando, cor, o que dizer, chave)]."""
        self.dura, self.trechos, self.marcas, self.sel = dura, list(trechos), list(marcas), None
        self._desenhar()

    def escolher(self, chave):
        self.sel = chave
        self._contorno()

    def _x(self, t):
        return px(1) + t / max(1e-6, self.dura) * (self.winfo_width() - px(2))

    def _caixa(self, a, z):
        """Os pixels de um trecho: o que falta aparece mesmo quando dura menos que um deles."""
        x0, x1 = self._x(a), self._x(z)
        falta = max(0, px(4) - (x1 - x0)) / 2
        return max(0, x0 - falta), px(8), min(self.winfo_width(), x1 + falta), px(28)

    def _desenhar(self):
        self.delete("all")
        larg = self.winfo_width()
        self.create_rectangle(0, px(8), larg, px(28), fill=FUNDO, width=0)
        if not self.dura or larg < px(50):
            return
        for a, z, cor, nome, _, chave in sorted(self.trechos, key=lambda t: t[1] - t[0], reverse=True):
            x0, y0, x1, y1 = self._caixa(a, z)
            self.create_rectangle(x0, y0, x1, y1, fill=cor, outline=FUNDO, width=1 if x1 - x0 > px(8) else 0)
        for x0, x1, nome in self._nomes():
            if x1 - x0 > px(14) + self.forte.measure(nome):
                self.create_text(x0 + px(6), px(18), text=nome, anchor="w", font=self.forte, fill=ACESO)
        for t, cor, _, _ in self.marcas:
            x = self._x(t)
            self.create_polygon(x - px(4), px(1), x + px(4), px(1), x, px(8), fill=cor)
        passo = next((p for p in self.PASSOS if self._x(p) >= px(70)), self.PASSOS[-1])
        for t in range(0, int(self.dura) + 1, passo):
            x = self._x(t)
            if x < larg - px(34):
                self.create_line(x, px(29), x, px(33), fill="#5c5c66")
                h, m = divmod(t // 60, 60)
                self.create_text(x + (px(3) if t else 0), px(37), text=f"{h}:{m:02d}:{t % 60:02d}" if h else f"{m:02d}:{t % 60:02d}",
                                 anchor="w", font=self.fonte, fill=FRACO)
        self._contorno()

    def _nomes(self):
        """[(x0, x1, nome)]: os pedaços seguidos com o mesmo nome contam como um."""
        out = []
        for a, z, _, nome, *_ in sorted(self.trechos, key=lambda t: t[0]):
            x0, x1 = self._x(a), self._x(z)
            if out and out[-1][2] == nome and x0 - out[-1][1] < px(4):
                out[-1][1] = x1
            elif nome or x1 - x0 > px(4):
                out.append([x0, x1, nome])
        return [x for x in out if x[2]]

    def _contorno(self):
        self.delete("sel")
        for a, z, *_, chave in self.trechos:
            if self.sel is not None and chave == self.sel:
                x0, y0, x1, y1 = self._caixa(a, z)
                self.create_rectangle(x0 - px(1), y0 - px(1), x1, y1, outline=ACESO, width=px(2), tags="sel")
        for t, _, _, chave in self.marcas:
            if self.sel is not None and chave == self.sel:
                x = self._x(t)
                self.create_line(x, px(8), x, px(28), fill=ACESO, width=px(2), tags="sel")

    def realcar(self, lugares):
        """Acende estes pedaços [(começo, fim)] da barra; vazio apaga."""
        self.delete("luz")
        for a, z in lugares:
            x0, _, x1, y1 = self._caixa(a, z)
            self.create_rectangle(x0, px(4), x1, px(7), fill=ACESO, width=0, tags="luz")
            self.create_rectangle(x0, y1 - px(2), x1, y1, fill=ACESO, width=0, tags="luz")

    def _em(self, x):
        """O que está debaixo do mouse: antes de tudo o que falta (pode ser bem fino), depois as marcas e o trecho dali."""
        dentro = [t for t in self.trechos if self._caixa(*t[:2])[0] <= x <= self._caixa(*t[:2])[2]] if self.dura else []
        marcas = [m for m in self.marcas if abs(self._x(m[0]) - x) <= px(4)] if self.dura else []
        return next(iter([t for t in dentro if t[-1] is not None] + marcas + dentro), None)

    def _passou(self, t):
        self.diz(t[-2] if t else "")
        self["cursor"] = sistema.MAO if t and t[-1] is not None else ""


class Fichas(tk.Canvas):
    """Etiquetas que um clique acende e apaga, lado a lado, passando para a linha de baixo quando não cabem.

    mudou(chave) num clique; sobre(chave), ou sobre(None), com o mouse."""

    def __init__(self, pai, mudou, sobre=lambda k: None, fundo=PAINEL):
        super().__init__(pai, bg=fundo, height=px(24), highlightthickness=0, bd=0)
        self.mudou, self.sobre, self.grupos, self.caixas, self.em = mudou, sobre, [], [], None
        self.forte, self.fraca, self.titulo = (tkfont.Font(font=f) for f in (letra(12, "bold"), LETRA_P, TITULO))
        self.bind("<Configure>", lambda e: self._desenhar())
        self.bind("<Motion>", lambda e: self._passou(self._onde(e)))
        self.bind("<Leave>", lambda e: self._passou(None))
        self.bind("<ButtonRelease-1>", lambda e: (k := self._onde(e)) is not None and self.mudou(k))

    def por(self, grupos):
        """grupos: [(título, [(chave, nome, o que vai ao lado dele, está acesa)])]"""
        self.grupos = [g for g in grupos if g[1]]
        self._desenhar()

    def _lugares(self, larg, com_lado):
        """Onde cada coisa vai: ([(x, y, título)], [(x, y, largura, ficha)], altura)."""
        x, y, alto, vao, titulos, fichas = 0, 0, px(23), px(5), [], []
        for titulo, suas in self.grupos:
            w = self.titulo.measure(titulo) + px(8)
            x += px(10) if x else 0
            if x and x + w + px(60) > larg:
                x, y = 0, y + alto + vao
            titulos.append((x, y, titulo))
            x += w
            for ficha in suas:
                w = self.forte.measure(ficha[1]) + px(16) + (px(6) + self.fraca.measure(ficha[2]) if com_lado else 0)
                if x and x + w > larg:
                    x, y = 0, y + alto + vao
                fichas.append((x, y, w, ficha))
                x += w + vao
        return titulos, fichas, y + alto

    def _desenhar(self):
        larg, alto = self.winfo_width(), px(23)
        self.delete("all")
        self.caixas = []
        if larg < px(50):
            return
        titulos, fichas, tudo = self._lugares(larg, True)
        com_lado = tudo < 4 * alto
        if not com_lado:                                 # (muitas, numa janela estreita: o tempo aparece com o mouse em cima)
            titulos, fichas, tudo = self._lugares(larg, False)
        for x, y, titulo in titulos:
            self.create_text(x, y + alto / 2, text=titulo, font=self.titulo, fill=FRACO, anchor="w")
        for x, y, w, (chave, nome, lado, acesa) in fichas:
            self.create_rectangle(x, y, x + w, y + alto, fill="#2f6a52" if acesa else FUNDO, outline="#2f6a52" if acesa else LINHA)
            self.create_text(x + px(8), y + alto / 2, text=nome, font=self.forte, fill=ACESO if acesa else FRACO, anchor="w")
            if com_lado:
                self.create_text(x + w - px(8), y + alto / 2, text=lado, font=self.fraca, fill="#b9dccb" if acesa else "#6c6c75",
                                 anchor="e")
            self.caixas.append((x, y, x + w, y + alto, chave))
        if int(self["height"]) != tudo:
            self["height"] = tudo

    def _onde(self, e):
        return next((k for x0, y0, x1, y1, k in self.caixas if x0 <= e.x <= x1 and y0 <= e.y <= y1), None)

    def _passou(self, k):
        if k != self.em:
            self.em = k
            self["cursor"] = sistema.MAO if k is not None else ""
            self.sobre(k)


class Previa(tk.Frame):
    """As imagens de um ponto, o original ao lado do português: logo antes dele e já nele. As duas duplas ficam uma embaixo da
    outra ou, onde a altura é pouca, lado a lado."""
    TITULOS = {False: ("LOGO ANTES: AINDA BATE", "NO PONTO: JÁ NÃO BATE"), True: ("LOGO DEPOIS: JÁ BATE", "NO PONTO: AINDA NÃO BATE")}

    def __init__(self, pai, mudou=lambda: None, fundo=PAINEL):
        super().__init__(pai, bg=fundo)
        self.mudou, self.tam, self.ao_lado, self.fotos, self.telas = mudou, None, None, {}, {}     # mudou(): as imagens têm outro
        self.preto, self.fonte, self.duplas, self.titulos = "", tkfont.Font(font=LETRA_P), [], []  # tamanho
        for qual, titulo in zip(("ok", "bad"), self.TITULOS[False]):
            dupla = tk.Frame(self, bg=fundo)
            self.duplas.append(dupla)
            self.titulos.append(tk.Label(dupla, text=titulo, bg=fundo, fg=FRACO, font=TITULO, bd=0, pady=px(1), anchor="w"))
            self.titulos[-1].grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, px(3)))
            for col, cor in enumerate((AZUL, VERDE)):
                im = tk.Label(dupla, bg=FUNDO, bd=0)
                im.grid(row=1, column=col, padx=(px(8) * col, 0))
                txt = tk.Label(dupla, text=" ", bg=fundo, fg=cor, font=LETRA_P, bd=0, pady=px(1))
                txt.grid(row=2, column=col, pady=(px(2), 0))
                self.telas[qual, col] = im, txt
        self.linhas = sum(tkfont.Font(font=f).metrics("linespace") + px(5) for f in (TITULO, LETRA_P))      # (as de texto de uma dupla)

    def medir(self, larg, alto, forma=16 / 9):
        """As maiores imagens que cabem neste espaço."""
        embaixo = min((alto - px(12)) / 2 - self.linhas, (larg - px(8)) / 2 / forma)
        ao_lado = min(alto - self.linhas, (larg - px(32)) / 4 / forma)
        if (lado := ao_lado > embaixo) != self.ao_lado:
            self.ao_lado = lado
            for n, dupla in enumerate(self.duplas):
                dupla.grid(row=0 if lado else n, column=n if lado else 0, padx=(px(16) * (lado * n), 0), pady=(px(12) * (not lado) * n, 0))
        h = max(px(48), min(max(embaixo, ao_lado), px(300)))
        tam = round(h * forma) // 2 * 2, round(h) // 2 * 2
        if tam != self.tam:
            self.tam, self.preto = tam, ImageTk.PhotoImage(Image.new("RGB", tam, FUNDO), master=self)
            for im, _ in self.telas.values():
                im.configure(image=self.preto, width=tam[0], height=tam[1])
            self.fotos = {}
            self.mudou()

    def por(self, prontas, no_comeco=False):
        """{(qual dupla, coluna): (imagem ou None, legenda)}. no_comeco: o ponto abre o episódio, e o que bate vem depois dele."""
        for w, titulo in zip(self.titulos, self.TITULOS[no_comeco]):
            w["text"] = titulo
        for onde, (im, txt) in self.telas.items():
            foto, diz = prontas.get(onde, (None, " "))
            if foto is not None:
                self.fotos[onde] = ImageTk.PhotoImage(Image.fromarray(foto), master=self)
            im["image"] = self.preto if foto is None else self.fotos[onde]
            txt["text"] = encurtar(diz, self.fonte, self.tam[0]) if self.tam else diz


class Cartao(tk.Frame):
    """O quadro de um dos lados da comparação: o vídeo escolhido, com a miniatura; a lista deles, se são vários; ou onde soltar."""
    FOTO = 128, 72

    def __init__(self, pai, titulo, papel, cor, vazio, escolher, tirar):
        super().__init__(pai, bg=PAINEL)
        self.cor, self.tirar, self.foto = cor, tirar, None
        tk.Frame(self, bg=cor, width=px(4)).pack(side="left", fill="y")
        dentro = tk.Frame(self, bg=PAINEL)
        dentro.pack(side="left", fill="both", expand=True, padx=px(12), pady=(px(8), px(9)))
        self.topo = tk.Frame(dentro, bg=PAINEL)
        self.topo.pack(fill="x", pady=(0, px(6)))
        self.titulo = tk.Label(self.topo, text=titulo, bg=PAINEL, fg=cor, font=letra(13, "bold"))
        self.titulo.pack(side="left")
        self.papel = tk.Label(self.topo, text=papel, bg=PAINEL, fg=FRACO, font=LETRA, anchor="w")
        self.papel.pack(side="left", padx=(px(8), 0))
        self.corpo = tk.Frame(dentro, bg=PAINEL, height=px(self.FOTO[1]))
        self.pe = tk.Frame(dentro, bg=PAINEL)            # (uma linha a mais embaixo, para quem precisar)
        self.corpo.pack(side="top", fill="both", expand=True)
        self.corpo.pack_propagate(False)
        # nenhum vídeo ainda: um lugar para soltar, que também abre a escolha
        self.vazio = tk.Canvas(self.corpo, bg=PAINEL, highlightthickness=0, bd=0, height=px(20))
        self.vazio.bind("<Configure>", lambda e: self._tracejado(vazio))
        self.vazio.bind("<Enter>", lambda e: self._acender(self.cor, ACESO))
        self.vazio.bind("<Leave>", lambda e: self._acender("#5c5c66", TEXTO))
        self.vazio.bind("<ButtonRelease-1>", lambda e: escolher())
        # um vídeo: a miniatura, o nome e o que se sabe dele
        self.um = tk.Frame(self.corpo, bg=PAINEL)
        self.preto = ImageTk.PhotoImage(Image.new("RGB", [px(x) for x in self.FOTO], FUNDO), master=self)
        self.tela = tk.Label(self.um, bg=FUNDO, bd=0, image=self.preto)
        self.tela.pack(side="left")
        Botao(self.um, "✕", lambda: tirar(0), font=LETRA_P, padx=px(6), pady=px(1), tinta=FRACO, cor=PAINEL).pack(side="right",
                                                                                                                 anchor="n")
        txts = tk.Frame(self.um, bg=PAINEL)
        txts.pack(side="left", fill="both", expand=True, padx=(px(12), 0))
        self.nome, self.info, self.pasta = (tk.Label(txts, bg=PAINEL, fg=cor, font=fonte, anchor="w", bd=0, padx=0, pady=px(2))
                                            for cor, fonte in ((ACESO, letra(13, "bold")), (TEXTO, LETRA), (FRACO, LETRA_P)))
        for w in (self.nome, self.info, self.pasta):       # (a folga é da etiqueta: sem nenhuma, a perna do g e do p some)
            w.pack(fill="x", pady=px(1))
        self.fontes = {w: tkfont.Font(font=w["font"]) for w in (self.nome, self.info, self.pasta)}
        self.textos = {}
        txts.bind("<Configure>", lambda e: self._caber(e.width))
        # vários: uma linha para cada
        self.varios = Tabela(self.corpo, [("", 34), ("", None), ("", 150, "fim"), ("", 26)], botoes={3: tirar}, alto=21, fundo=PAINEL)
        self.agora = None
        self._trocar(self.vazio)

    def botao(self, texto, acao):
        """Mais um botão em cima do quadro. (Se faltar largura, quem encurta são as palavras ao lado do título.)"""
        b = Botao(self.topo, texto, acao, pady=px(2))
        b.pack(side="right", padx=(px(6), 0), before=self.titulo)
        return b

    def _trocar(self, qual):
        if qual is not self.agora:
            if self.agora:
                self.agora.pack_forget()
            self.agora = qual
            qual.pack(fill="both", expand=True)

    def _tracejado(self, texto):
        c, larg, alto = self.vazio, self.vazio.winfo_width(), self.vazio.winfo_height()
        c.delete("all")
        c.create_rectangle(1, 1, larg - 2, alto - 2, dash=(5, 4), tags="borda")
        c.create_text(larg / 2, alto / 2, text=texto, font=LETRA, justify="center", width=larg - px(20), tags="texto")
        self._acender("#5c5c66", TEXTO)

    def _acender(self, borda, texto):
        self.vazio.itemconfigure("borda", outline=borda)
        self.vazio.itemconfigure("texto", fill=texto)

    def _caber(self, larg):
        for w, txt in self.textos.items():
            w["text"] = encurtar(txt, self.fontes[w], larg - px(4))

    def alto(self, linhas):
        """A altura do quadro: a de um vídeo, ou a de quantas linhas a lista mostra."""
        self.corpo["height"] = max(px(self.FOTO[1]), linhas * px(21))

    def por(self, videos):
        """videos: [dict(nome, pasta, info, dura, foto, ruim)]. ruim: por que este não serve, no lugar do que se sabe dele."""
        if not videos:
            return self._trocar(self.vazio)
        if len(videos) > 1:
            self.varios.por([(n, [(str(n + 1), FRACO), (v["nome"], FALTA if v.get("ruim") else TEXTO), (v.get("ruim") or v["dura"], FRACO),
                                  ("✕", FRACO)]) for n, v in enumerate(videos)])
            return self._trocar(self.varios)
        v, = videos
        self.textos = {self.nome: v["nome"], self.info: v.get("ruim") or v["info"] or " ", self.pasta: v["pasta"]}
        self.info["fg"] = FALTA if v.get("ruim") else TEXTO
        self._caber(self.nome.master.winfo_width() if self.nome.master.winfo_width() > 1 else px(400))
        self.foto = ImageTk.PhotoImage(v["foto"], master=self) if v.get("foto") else None
        self.tela["image"] = self.foto or self.preto
        self._trocar(self.um)
