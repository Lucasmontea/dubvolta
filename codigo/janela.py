"""
janela — a janela do programa: os dois vídeos, a comparação, a fila e o resultado. É a mesma nas duas versões do programa.

ARRASTAR: soltar os vídeos na janela define sozinho qual é o original e qual é o português (arrastar.py). Um original preenche
os quadros; vários viram a fila, cada um com o português do mesmo número. As duas metades podem vir de pastas diferentes, uma
de cada vez.

FILA: "+ Adicionar à fila" guarda os vídeos escolhidos e limpa os quadros para os próximos; "▶ Comparar a fila" roda um por
vez. Cada comparação pronta vira uma timeline na lista do Editor (editor.py).

O que só uma das versões faz fica na classe que herda desta (app.py). O desenho das peças está
no pecas.py, as palavras do resultado no resumo.py, e o que muda de um sistema para o outro no sistema.py.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import arrastar
import legenda
import montagem
import nucleo
import resumo
import sistema
from arrastar import ordem
from editor import Editor
from pecas import (ACESO, AVISO, AZUL, BOTAO, DESTAQUE, FALTA, FRACO, FUNDO, LETRA, LETRA_P, PAINEL, PRETO, TEXTO, TITULO, VERDE, Abas,
                   Andamento, Botao, Cartao, Fichas, Mapa, Nota, Passos, Previa, Tabela)
from sistema import letra, px
from sync_engine import Cancelled, Engine

VIDEO_TYPES = [("Vídeos", " ".join(f"*{e}" for e in arrastar.EXTENSOES)), ("Todos os arquivos", "*")]
FPS_LONGE = 1.2                                            # daqui em diante, pergunta se converte o português
LEG_TYPES = [("Legendas", " ".join(f"*{e}" for e in legenda.EXTENSOES)), ("Todos os arquivos", "*")]
LEMBRA = sistema.DADOS / "janela.json"
IDIOMAS = {"por": "português", "pt": "português", "eng": "inglês", "en": "inglês", "spa": "espanhol", "es": "espanhol",
           "ita": "italiano", "fra": "francês", "fre": "francês", "deu": "alemão", "ger": "alemão", "tur": "turco",
           "kor": "coreano", "jpn": "japonês", "zho": "chinês", "chi": "chinês", "rus": "russo", "ara": "árabe", "hin": "hindi"}
CORES = dict(impar="#2f7a5c", par="#24604a", falta="#c2483f", preta="#4a4a53", sobra=AVISO, muda=AVISO)      # as da barra
NIVEIS = dict(bom=VERDE, medio=AVISO, ruim=FALTA)
LEGENDA_DO_MAPA = "Verde: tem português  ·  Vermelho: não tem  ·  Cinza: tela preta.   Clique para ver as imagens."


def tamanho(b):
    return f"{b / 1e9:.1f} GB".replace(".", ",") if b >= 1e9 else f"{max(1, round(b / 1e6))} MB"


def nomes(ps):
    return " + ".join(Path(p).name for p in ps)


class Memoria(dict):
    """O que a janela lembra de um dia para o outro: as opções, os últimos vídeos, o tamanho dela."""

    def __init__(self, arq):
        super().__init__()
        self.arq = None if os.environ.get("DUBVOLTA_SEM_HISTORICO") else Path(arq)       # (os testes não mexem na de verdade)
        try:
            if self.arq:
                self.update(json.loads(self.arq.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            pass

    def guardar(self, **novo):
        self.update(novo)
        if self.arq:
            tmp = self.arq.with_suffix(f".{os.getpid()}.part")
            try:
                self.arq.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(json.dumps(self, ensure_ascii=False, indent=1), encoding="utf-8")
                sistema.trocar(tmp, self.arq)
            except OSError:                                # (sem poder gravar, ela só esquece)
                pass


def ficha(path, foto=False):
    """O que o quadro diz de um vídeo: dict(nome, pasta, info, dura, foto, ruim). Lê o arquivo: é para rodar fora da janela."""
    p = Path(path)
    casa, pasta = str(Path.home()), str(p.parent)
    d = dict(nome=p.stem, pasta="~" + pasta[len(casa):] if pasta.startswith(casa) else pasta, info="", dura="", ruim="", foto=None)
    if not p.is_file():
        return {**d, "ruim": "não está mais aqui"}
    try:
        x = nucleo.probe(path)
    except nucleo.SemImagem as e:
        return {**d, "ruim": e.motivo}
    except Exception:                                      # noqa: BLE001 — tem imagem; o resto quem diz é a comparação
        return d
    d["dura"] = resumo.relogio(x["duration"])
    linguas = list(dict.fromkeys(IDIOMAS[k] for k in arrastar.idiomas(path)[0] if k in IDIOMAS))
    d["info"] = "  ·  ".join([d["dura"], f"{x['w']} x {x['h']}", f"{x['fps']:.2f} fps".replace(".", ",")]
                             + (["áudio em " + " e ".join(linguas)] if linguas else []))
    if foto:
        try:
            import tocador
            d["foto"] = tocador.capa(path, tuple(px(n) for n in Cartao.FOTO))
        except Exception:                                  # noqa: BLE001 — sem a miniatura, o resto continua dizendo qual ele é
            pass
    return d


class CancelarUma(threading.Event):
    """O cancelar de uma comparação da fila: o da fila também vale para ela, mas fechar o motor dela não para a fila."""

    def __init__(self, fila):
        super().__init__()
        self.fila = fila

    def is_set(self):
        return super().is_set() or self.fila.is_set()


def com_o_som(m, andamento, cancel):
    """A montagem m com o som já no lugar certo, para quem abrir ela na lista do Editor não ouvir nada fora do lugar, nem com o
    resto da fila ainda rodando. Se não der para medir, ela vai como está, e o Editor tenta de novo quando ela abrir."""
    try:
        medida = m.copia()
        medida.saber(*medida.medir(lambda f: andamento(f, "Acertando o som do português…"), cancel.is_set, calma=False))
        return medida
    except Exception:                                      # noqa: BLE001 — (o Editor diz o motivo)
        return m


def rodar(job, put, cancel, depois=None):
    """Uma comparação da fila: compara, guarda a timeline na lista do Editor e grava o relatório na pasta do original.

    put(evento) manda o andamento para a janela. depois(job, relatório, motor, andamento, put): o que mais esta versão faz com
    ela, e devolve o que saiu daí. Retorna (relatório, motor, o que saiu do depois)."""
    a, bs, tag = job["a"], job["bs"], job.get("tag", "")
    andamento = lambda f, m: put(("progress", f, f"{tag}{m}"))                   # noqa: E731
    faltam = [x for x in [a, *bs] if not Path(x).is_file()]
    if faltam:
        raise RuntimeError("não encontrei " + ", ".join(Path(x).name for x in faltam) + " (foi movido ou apagado?)")
    eng = Engine(a, bs if len(bs) > 1 else bs[0], on_progress=andamento, cancel=CancelarUma(cancel))
    eng.normalize_pt_fps = bool(job.get("fps"))            # (a resposta de _decidir_fps)
    job["engine"] = eng                                    # (se algo falhar daqui para a frente, a fila fecha este motor)
    r = eng.run()
    r.legendas = list(job.get("legs", ()))                 # (para quem abrir o resultado e exportar de novo)
    v = job["vista"] = resumo.olhar(r)
    put(("qcompared", job["id"], r, v))
    if v.m is not None:
        m = com_o_som(v.m, andamento, cancel)
        job["timeline"], v.m.nome = montagem.vaga(m, job.get("nome"))
        m.nome = v.m.nome
        m.guardar(job["timeline"])
        if cancel.is_set():
            raise Cancelled()
    saiu = depois(job, r, eng, andamento, put) if depois and r.segments else None
    if not saiu:
        rel = job["relatorio"] = Path(a).parent / (resumo.nome(r) + "_relatorio.txt")
        resumo.gravar(r, v, rel)
    return r, eng, saiu


def fps_longe(jobs):
    """[(português, fps dele, fps do original, a comparação)]: os que têm 20% ou mais de diferença, como 30 contra 23,976."""
    videos = list(dict.fromkeys(x for j in jobs for x in (j["a"], *j["bs"])))
    with ThreadPoolExecutor(6) as ex:
        fps = {x: d["fps"] for x, d in zip(videos, ex.map(nucleo.probe, videos))}
    return [(b, fps[b], fps[j["a"]], j) for j in jobs for b in j["bs"]
            if max(fps[b], fps[j["a"]]) / min(fps[b], fps[j["a"]]) >= FPS_LONGE]


def disco_apertado(videos):
    """O espaço livre, em bytes, se no disco destes vídeos não cabe com folga uma cópia de cada um; None se cabe."""
    discos = {}
    for v in videos:
        try:
            st = os.stat(v)
        except OSError:
            continue
        discos.setdefault(st.st_dev, [Path(v).parent, 0])[1] += st.st_size
    livres = [(shutil.disk_usage(pasta).free, soma) for pasta, soma in discos.values()]
    return min((livre for livre, soma in livres if livre < 2 * soma), default=None)


def adiantar_o_som(m, parar):
    """Enquanto a pessoa olha o resultado, já mede o som do português: o Editor e a exportação encontram a medida pronta."""
    try:
        if m is not None and m.mapa:                       # (sem ele, a exportação ainda vai medir a imagem ponto a ponto)
            m.copia().medir(parar=parar)
    except Exception:                                      # noqa: BLE001 — é só um adiantamento
        pass


class Janela(tk.Tk):
    FILA = [("", 26), ("Original", None), ("Português", None), ("Andamento", 400)]                 # as colunas da fila
    PASSOS = ("Arraste os vídeos para esta janela: o original e os em português, juntos ou separados.",
              "Clique em Comparar. O programa procura, pela imagem, onde cada cena está no português.",
              "Monte no Editor: o português já vem no lugar certo, e você completa o que faltar.")
    PROXIMO = {(False, False): "Arraste os vídeos para esta janela, ou escolha nos quadros.", (True, False): "Agora falta o português.",
               (False, True): "Agora falta o original.", (True, True): "Confira os dois quadros e clique em Comparar."}
    depois = None                                          # o que a fila ainda faz com cada comparação (veja rodar)

    def __init__(self):
        super().__init__()
        self.title(sistema.TITULO)
        self.configure(bg=PRETO)
        self.lembra = Memoria(LEMBRA)
        self.events: queue.Queue = queue.Queue()
        self.cancel = threading.Event()
        self.adianta = threading.Event()                   # manda parar a medida do som que roda depois da comparação
        self.worker: threading.Thread | None = None
        self.original, self.portugueses, self.legs = "", [], []                # os vídeos dos quadros, e as legendas escolhidas
        self.esperam = []                                  # originais já arrastados, à espera dos portugueses
        self.fichas, self.leitor = {}, ThreadPoolExecutor(3)                   # {vídeo: o que o quadro diz dele}
        self.report = self.vista = self.engine = None      # o resultado que está na tela, e o motor dele
        self.motor = None                                  # o da comparação avulsa que está rodando
        self.ponto, self.quadros, self._espera_previa = None, 0, None
        self.busy = False                                  # comparação ou exportação avulsa rodando
        self.jobs = []                                     # a fila: dict(id, a, bs, legs, opts, state, ...)
        self.qlock = threading.Lock()
        self.queue_running, self._qid, self._qrun = False, 0, 0
        self.created_files = []
        self._build()
        self._tamanho()
        self._cartoes()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(100, self._poll)
        self.bind("<Map>", self._apareceu)

    def _tamanho(self):
        """A janela abre como foi fechada; na primeira vez, quase do tamanho da tela."""
        tela_l, tela_a = self.winfo_screenwidth(), self.winfo_screenheight()
        self.minsize(px(1000), px(700))
        m = re.fullmatch(r"(\d+)x(\d+)\+(\d+)\+(\d+)", str(self.lembra.get("janela", "")))
        if m:
            larg, alt, x, y = map(int, m.groups())
            if larg <= tela_l and alt <= tela_a and x < tela_l - px(200) and y < tela_a - px(200):
                return self.geometry(m[0])
        larg, alt = min(px(1760), max(px(1000), tela_l - px(160))), min(px(1000), max(px(700), tela_a - px(150)))
        self.geometry(f"{larg}x{alt}+{max(0, (tela_l - larg) // 2)}+{max(0, (tela_a - alt) // 3)}")

    def _close(self):
        if self.state() == "normal":
            self.lembra.guardar(janela=self.geometry())
        self.editor.fechar()
        self.cancel.set()
        self.adianta.set()
        self.leitor.shutdown(wait=False, cancel_futures=True)
        for eng in (self.motor, self.engine, *(j.get("engine") for j in self.jobs)):
            if eng is not None:
                eng.close()
        self.destroy()

    # ------------------------------------------------------------ o desenho da janela
    def _build(self):
        self.status = tk.StringVar(value="")
        self.abas = Abas(self, self._trocou_aba)
        self.abas.pack(fill="both", expand=True)
        self.andamento = Andamento(self.abas, self._cancel)
        self.pag, self.editor, self.arquivos = tk.Frame(self.abas, bg=FUNDO), Editor(self.abas, self), tk.Frame(self.abas, bg=FUNDO)
        self.abas.add(self.pag, "Comparação")
        self.abas.add(self.editor, "Editor")
        self.abas.add(self.arquivos, "Arquivos")
        self._mais_abas()
        self.btn_mais = Botao(self.abas.faixa, "Mais ▾", self._menu_mais, cor=PAINEL)
        self.btn_mais.pack(side="right", padx=px(8))
        self._build_comparacao(self.pag)
        self._build_arquivos(self.arquivos)
        # cobre a janela enquanto os arquivos arrastados estão em cima dela
        self.capa = tk.Label(self, text="Solte os vídeos aqui\n\nO programa vê qual é o original e qual é o português",
                             font=letra(26, "bold"), bg="#16304f", fg="#dbe9fb")
        self.capa.bind("<Button-1>", lambda e: self._passando(False))

    def _mais_abas(self):
        """As abas que só esta versão tem."""

    def _extras_da_acao(self, pai):
        """O que esta versão põe à direita do botão de comparar."""

    def _extras_do_resultado(self, pai):
        """Os botões desta versão ao lado do "Montar no Editor"."""

    def _menu_extra(self, item):
        """As linhas desta versão no menu "Mais"."""

    def _build_comparacao(self, pag):
        lados = tk.Frame(pag, bg=FUNDO)
        lados.pack(fill="x", padx=px(12), pady=(px(12), px(8)))
        lados.columnconfigure((0, 1), weight=1, uniform="lado")
        self.cartao_a = Cartao(lados, "ORIGINAL", "a imagem que fica", AZUL, "Arraste o vídeo original para cá,\nou clique para escolher",
                               self._escolher_a, lambda n: self._videos(original=""))
        self.cartao_b = Cartao(lados, "PORTUGUÊS", "de onde vem o som", VERDE, "Arraste o vídeo em português para cá, ou vários deles,\n"
                               "ou clique para escolher", self._escolher_b, self._tirar_b)
        self.cartao_a.grid(row=0, column=0, sticky="nsew", padx=(0, px(5)))
        self.cartao_b.grid(row=0, column=1, sticky="nsew", padx=(px(5), 0))
        self.cartao_a.botao("Escolher…", self._escolher_a)
        self.cartao_b.botao("Escolher…", self._escolher_b)
        self.btn_outro = self.cartao_b.botao("+ Outro vídeo", self._outro_b)
        self.txt_leg = tk.Label(self.cartao_b.pe, bg=PAINEL, fg=TEXTO, font=LETRA_P, anchor="w")
        self.txt_leg.pack(side="left")
        Botao(self.cartao_b.pe, "✕", lambda: self._videos(legs=[]), font=LETRA_P, padx=px(6), pady=0, tinta=FRACO, cor=PAINEL
              ).pack(side="left", padx=px(4))

        acoes = tk.Frame(pag, bg=FUNDO)
        acoes.pack(fill="x", padx=px(12))
        self.btn_run = Botao(acoes, "▶  Comparar", self._start, cor=DESTAQUE, tinta=ACESO, font=letra(13, "bold"), padx=px(20),
                             pady=px(6))
        self.btn_run.pack(side="left")
        self.btn_qadd = Botao(acoes, "+ Adicionar à fila", self._queue_add, pady=px(6))
        self.btn_qadd.pack(side="left", padx=px(8))
        self._extras_da_acao(acoes)
        self.txt_status = tk.Label(pag, textvariable=self.status, bg=FUNDO, fg=FRACO, font=LETRA, anchor="w", justify="left")
        self.txt_status.pack(fill="x", padx=px(12), pady=(px(5), px(6)))
        self.txt_status.bind("<Configure>", lambda e: self.txt_status.configure(wraplength=e.width - px(4)))

        # --- a fila (aparece quando há algo nela)
        self.qf = tk.Frame(pag, bg=PAINEL)
        topo = tk.Frame(self.qf, bg=PAINEL)
        topo.pack(fill="x", padx=px(10), pady=(px(6), px(2)))
        self.qtitle = tk.StringVar(value="Fila")
        tk.Label(topo, textvariable=self.qtitle, bg=PAINEL, fg=ACESO, font=letra(13, "bold")).pack(side="left", padx=(0, px(12)))
        self.btn_qrun = Botao(topo, "▶  Comparar a fila", self._queue_run, cor=DESTAQUE, tinta=ACESO, pady=px(3))
        self.btn_qrun.pack(side="left")
        self.btn_qdel = Botao(topo, "Tirar da fila", self._queue_remove, pady=px(3))
        self.btn_qdel.pack(side="left", padx=px(6))
        self.btn_qclr = Botao(topo, "Limpar a fila", self._queue_clear, pady=px(3))
        self.btn_qclr.pack(side="left")
        tk.Label(topo, bg=PAINEL, fg=FRACO, font=LETRA_P, text="Clique numa pronta para ver o resultado dela").pack(side="right")
        self.fila = Tabela(self.qf, self.FILA, escolheu=self._queue_ver, abriu=self._queue_open, titulos=True, varias=True, fundo=PAINEL)
        self.fila.pack(fill="x", padx=px(2), pady=(0, px(4)))
        for tecla in ("<Delete>", "<BackSpace>"):
            self.fila.c.bind(tecla, lambda e: self._queue_remove())

        self.corpo = tk.Frame(pag, bg=FUNDO)
        self.corpo.pack(fill="both", expand=True, padx=px(12), pady=(0, px(12)))
        self.agora = None
        self._build_inicio()
        self.espera = tk.Label(self.corpo, bg=FUNDO, fg=FRACO, font=letra(14),
                               text="O resultado aparece aqui.\nEnquanto isso, você pode usar o Editor.")
        self._build_resultado()
        self._corpo(self.inicio)

    def _corpo(self, qual):
        """O que ocupa o resto da página: o começo, a espera ou o resultado."""
        if qual is not self.agora:
            if self.agora is not None:
                self.agora.pack_forget()
            self.agora = qual
            qual.pack(fill="both", expand=True)

    def _build_inicio(self):
        q = self.inicio = tk.Frame(self.corpo, bg=FUNDO)
        dentro = tk.Frame(q, bg=FUNDO)
        dentro.pack(fill="both", expand=True, padx=px(8), pady=px(14))
        Passos(dentro, self.PASSOS).pack(fill="x")
        self.ultimos_titulo = tk.Label(dentro, text="ÚLTIMAS COMPARAÇÕES: UM CLIQUE TRAZ OS VÍDEOS DE VOLTA", bg=FUNDO, fg=FRACO,
                                       font=TITULO, anchor="w")
        self.ultimos = Tabela(dentro, [("", None), ("", None), ("", 150)], escolheu=self._usar_ultimo, alto=26)
        self._mostrar_ultimos()

    def _build_resultado(self):
        q = self.resultado = tk.Frame(self.corpo, bg=FUNDO)
        placar = tk.Frame(q, bg=PAINEL)
        placar.pack(fill="x")
        lado = tk.Frame(placar, bg=PAINEL)
        lado.pack(side="left", padx=px(16), pady=px(6))
        self.numero = tk.Label(lado, bg=PAINEL, font=letra(32, "bold"), bd=0, pady=0)
        self.numero.pack()
        tk.Label(lado, text="em português", bg=PAINEL, fg=FRACO, font=LETRA_P, bd=0, pady=px(1)).pack()
        botoes = tk.Frame(placar, bg=PAINEL)
        botoes.pack(side="right", padx=px(12))
        self.btn_editor = Botao(botoes, "Montar no Editor", self._abrir_no_editor, cor=DESTAQUE, tinta=ACESO, font=letra(13, "bold"),
                                padx=px(16), pady=px(7))
        self.btn_editor.pack(side="right")
        self._extras_do_resultado(botoes)
        txt = tk.Frame(placar, bg=PAINEL)
        txt.pack(side="left", fill="both", expand=True, pady=px(8))
        self.frase, self.texto, self.notas = (
            tk.Label(txt, bg=PAINEL, fg=cor, font=fonte, anchor="w", justify="left", bd=0, pady=px(1))
            for cor, fonte in ((ACESO, letra(16, "bold")), (TEXTO, letra(13)), (AVISO, letra(13))))
        self.frase.pack(fill="x")
        self.texto.pack(fill="x")
        txt.bind("<Configure>", lambda e: [w.configure(wraplength=e.width - px(8)) for w in (self.frase, self.texto, self.notas)])

        self.mapa = Mapa(q, self._ponto, lambda diz: self.do_mapa.configure(text=diz or LEGENDA_DO_MAPA))
        self.mapa.pack(fill="x", pady=(px(8), 0), ipadx=px(6))
        self.do_mapa = tk.Label(q, text=LEGENDA_DO_MAPA, bg=PAINEL, fg=FRACO, font=LETRA_P, anchor="w", padx=px(8), pady=px(3))
        self.do_mapa.pack(fill="x")

        # --- de que capítulos ele foi feito, e a anotação para copiar (só quando o português são vários vídeos)
        self.balanco = tk.Frame(q, bg=PAINEL)
        self.balanco.bind("<Configure>", lambda e: [self.balanco.columnconfigure(n, weight=w, uniform="b") for n, w in enumerate(
            (3, 2) if e.width > px(1250) else (1, 1))])
        self.etiquetas = Fichas(self.balanco, self._etiqueta, self._etiqueta_sobre)
        self.etiquetas.grid(row=0, column=0, sticky="new", padx=px(10), pady=px(10))
        self.anota = Nota(self.balanco, self._copiou_anotacao, self._outro_formato)
        self.anota.grid(row=0, column=1, sticky="new", padx=(0, px(10)), pady=px(8))

        # --- os pontos, e as imagens do escolhido
        baixo = tk.Frame(q, bg=FUNDO)
        baixo.pack(fill="both", expand=True, pady=(px(8), 0))
        baixo.columnconfigure(0, weight=1)
        baixo.rowconfigure(0, weight=1)
        esq = tk.Frame(baixo, bg=PAINEL)
        esq.grid(row=0, column=0, sticky="nsew", padx=(0, px(8)))
        pe = tk.Frame(esq, bg=PAINEL)
        pe.pack(side="bottom", fill="x", padx=px(10), pady=(px(2), px(6)))
        self.btn_texto = Botao(pe, "Ver em texto", self._trocar_lista, pady=px(2), font=LETRA_P)
        self.btn_texto.pack(side="right", anchor="s", padx=(px(8), 0))
        self.detalhe = tk.Label(pe, bg=PAINEL, fg=TEXTO, font=LETRA, anchor="w", justify="left")
        self.detalhe.pack(side="left", fill="x", expand=True)
        self.detalhe.bind("<Configure>", lambda e: self.detalhe.configure(wraplength=e.width - px(4)))
        self.lista = Tabela(esq, [("", 74), ("", 230), ("", None, "fim"), ("", 90)], escolheu=self._ponto, fundo=PAINEL, alto=26)
        self.lista.pack(fill="both", expand=True, pady=(px(4), 0))
        self.em_texto = Tabela(esq, [("", None, "fim")], fundo=PAINEL, fonte=letra(11, nome=sistema.NUMEROS), alto=19)
        self.direita = tk.Frame(baixo, bg=PAINEL)
        self.direita.grid(row=0, column=1, sticky="ns")
        self.previa = Previa(self.direita, self._pedir_previas)
        self.previa.pack(padx=px(10), pady=px(8))
        baixo.bind("<Configure>", lambda e: self.previa.medir(e.width * .55, e.height - px(18)))

    # ------------------------------------------------------------ as abas
    def _no_editor(self):
        return self.abas.atual is self.editor

    def _trocou_aba(self):
        if self._no_editor():
            self._passando(False)
            self.editor.mostrar()
        elif self.editor.visivel:
            self.editor.esconder()
        self._refresh_file_list()

    def _abrir_no_editor(self):
        self.abas.select(self.editor)

    def _menu_mais(self):
        menu, livre = tk.Menu(self, tearoff=0), not (self.busy or self.queue_running)

        def item(texto, acao, pode=True):
            menu.add_command(label=texto, command=acao, state="normal" if pode else "disabled")
        item("Escolher a legenda em português…", self._choose_leg)
        item("Salvar o relatório desta comparação…", self._save, self.report is not None)
        self._menu_extra(item)
        menu.add_separator()
        n, size = nucleo.cache_usage()
        item(f"Apagar o cache… ({tamanho(size)})" if n else "Apagar o cache (está vazio)", self._ask_clear_cache, livre and n)
        menu.tk_popup(self.btn_mais.winfo_rootx(), self.btn_mais.winfo_rooty() + self.btn_mais.winfo_height() + px(2))

    # ------------------------------------------------------------ a aba dos arquivos
    def _build_arquivos(self, pai):
        tk.Label(pai, bg=FUNDO, fg=FRACO, font=LETRA, anchor="w", justify="left",
                 text="Os vídeos desta comparação e o que o programa criou. Ele nunca muda os seus vídeos.").pack(
                     fill="x", padx=px(14), pady=(px(12), px(6)))
        pe = tk.Frame(pai, bg=FUNDO)
        pe.pack(side="bottom", fill="x", padx=px(12), pady=px(10))
        Botao(pe, "Mostrar no " + sistema.PASTAS, self._reveal_file).pack(side="right")
        Botao(pe, "Copiar o caminho", self._copy_file_path).pack(side="right", padx=px(6))
        self.file_path = tk.Label(pe, bg=FUNDO, fg=TEXTO, font=LETRA, anchor="w")
        self.file_path.pack(side="left", fill="x", expand=True)
        self.arqs = []                                     # [(tipo, o que dizer, Path)]
        self.lista_arqs = Tabela(pai, [("Tipo", 190), ("Arquivo", None), ("Sobre ele", 460)], titulos=True, alto=26,
                                 escolheu=lambda k: self.file_path.configure(text=str(self.arqs[k][2])),
                                 abriu=lambda k: self._reveal_file())
        self.lista_arqs.pack(fill="both", expand=True, padx=px(4))

    def _refresh_file_list(self):
        if self.abas.atual is not self.arquivos:           # (ela é refeita quando aparece)
            return
        self.arqs, vistos = [], set()

        def por(tipo, nota, path):
            path = Path(path).expanduser()
            if (chave := str(path.resolve(strict=False))) not in vistos:
                vistos.add(chave)
                self.arqs.append((tipo, nota, path))
        r = self.report
        if r or self.original:
            por("Vídeo original", "", r.a if r else self.original)
        fonte = {str(c["output"]): c["source"] for c in r.fps_conversions} if r else {}
        bs = [fonte.get(p["path"], p["path"]) for p in r.pt_parts()] if r else self.portugueses
        for n, path in enumerate(bs, 1):
            por(f"Português {n}" if len(bs) > 1 else "Português", "", path)
        for nota, path in self.created_files:
            por("Criado aqui", nota, path)
        self._mais_arquivos(por)
        n, size = nucleo.cache_usage()
        por("Cache", f"{tamanho(size)} do que já foi lido dos vídeos", nucleo.CACHE)
        linhas = []
        for k, (tipo, nota, path) in enumerate(self.arqs):
            try:
                diz = tamanho(path.stat().st_size) if path.is_file() else "" if path.exists() else "não está mais aqui"
            except OSError:
                diz = "não está mais aqui"
            linhas.append((k, [tipo, path.name, ("  ·  ".join(filter(None, (nota, diz))), FRACO)]))
        self.lista_arqs.por(linhas)
        self.file_path["text"] = str(self.arqs[self.lista_arqs.sel[0]][2]) if self.lista_arqs.sel else ""

    def _mais_arquivos(self, por):
        """Os arquivos que só esta versão mostra: por(tipo, nota, caminho)."""

    def _record_created_file(self, path, description):
        path = str(Path(path).expanduser())
        if all(existing != path for _, existing in self.created_files):
            self.created_files.append((description, path))
        self._refresh_file_list()

    def _registrar_copias(self, r):
        for c in r.fps_conversions:
            self._record_created_file(c["output"], "Cópia com o fps do original: guarde enquanto usar a timeline")

    def _copy_file_path(self):
        if self.lista_arqs.sel:
            path = str(self.arqs[self.lista_arqs.sel[0]][2])
            self.clipboard_clear()
            self.clipboard_append(path)
            self.file_path["text"] = f"Copiado: {path}"

    def _reveal_file(self):
        if self.lista_arqs.sel:
            try:
                sistema.mostrar(self.arqs[self.lista_arqs.sel[0]][2])
            except OSError as e:
                messagebox.showerror(f"Não consegui abrir o {sistema.PASTAS}", str(e))

    # ------------------------------------------------------------ os vídeos escolhidos
    def _videos(self, original=None, portugueses=None, legs=None):
        """Troca os vídeos dos quadros, e as legendas; None deixa como está."""
        if original is not None:
            self.original = original
        if portugueses is not None:                        # (o mesmo vídeo duas vezes entra uma só)
            self.portugueses = list({str(Path(p).resolve()): str(p) for p in reversed(portugueses)}.values())[::-1]
        if legs is not None:
            self.legs = list(legs)
        self._cartoes()

    def _cartoes(self):
        """Refaz os dois quadros com o que já se sabe dos vídeos, e manda ler o que falta."""
        for cartao, ps in ((self.cartao_a, [self.original] if self.original else []), (self.cartao_b, self.portugueses)):
            foto = len(ps) == 1
            for p in ps:
                sabe = self.fichas.get(p)
                if sabe is None or foto and sabe["sem_foto"]:
                    vazia = dict(nome=Path(p).stem, pasta=str(Path(p).parent), info="", dura="")
                    self.fichas[p] = {**(sabe or vazia), "sem_foto": False}
                    self.leitor.submit(self._ler_ficha, p, foto)
            cartao.por([self.fichas[p] for p in ps])
        n = len(self.portugueses)
        self.cartao_b.papel["text"] = f"{n} vídeos, em sequência" if n > 1 else "de onde vem o som"
        linhas = min(n, max(3, self.winfo_height() // px(170)))
        for cartao in (self.cartao_a, self.cartao_b):
            cartao.alto(linhas)
        self.btn_outro.ligar(n)
        if self.legs:
            self.txt_leg["text"] = "Legenda: " + nomes(self.legs)
            self.cartao_b.pe.pack(side="bottom", fill="x", pady=(px(5), 0))
        else:
            self.cartao_b.pe.pack_forget()
        if self.status.get() in ("", *self.PROXIMO.values()):                  # (um aviso que está lá não é apagado)
            self.status.set(self.PROXIMO[bool(self.original), n > 0])
        self._botoes()
        self._refresh_file_list()

    def _ler_ficha(self, path, foto):
        d = ficha(path, foto)
        self.events.put(("ficha", path, {**d, "sem_foto": not foto}))

    def _ev_ficha(self, path, d):
        self.fichas[path] = d
        if path == self.original or path in self.portugueses:
            self._cartoes()

    def _botoes(self):
        """Liga cada botão que serve agora, e desliga os outros."""
        livre, pode = not (self.busy or self.queue_running), bool(self.original and self.portugueses)
        espera = any(j["state"] == "esperando" for j in self.jobs)
        self.btn_run.ligar(livre and pode)
        self.btn_qadd.ligar(pode)
        self.btn_qrun.ligar(livre and espera)
        self.btn_qdel.ligar(self.jobs)
        self.btn_qclr.ligar(self.jobs)
        self.btn_editor.ligar(self.report is not None and self.report.segments)
        na_tela = [self.report.a, *(p["path"] for p in self.report.pt_parts())] if self.report is not None else []
        self.btn_run.tingir(BOTAO if na_tela == [self.original, *self.portugueses] else DESTAQUE)    # (com o resultado, o próximo é outro)

    def _escolher_a(self):
        if p := filedialog.askopenfilename(title="Escolher o vídeo original", filetypes=VIDEO_TYPES):
            self.esperam = []
            self._videos(original=p)

    def _escolher_b(self):
        if ps := filedialog.askopenfilenames(title="Escolher os vídeos em português (pode escolher vários)", filetypes=VIDEO_TYPES):
            self._videos(portugueses=sorted(ps, key=ordem))

    def _outro_b(self):
        if ps := filedialog.askopenfilenames(title="Mais vídeos em português, que vêm depois", filetypes=VIDEO_TYPES):
            self._videos(portugueses=[*self.portugueses, *sorted(ps, key=ordem)])

    def _tirar_b(self, n):
        self._videos(portugueses=self.portugueses[:n] + self.portugueses[n + 1:])

    def _choose_leg(self):
        ps = filedialog.askopenfilenames(title="Escolher a legenda em português (vários vídeos: uma para cada)", filetypes=LEG_TYPES)
        if ps:
            self._videos(legs=sorted(ps, key=ordem))

    # --- os últimos
    def _lembrar_videos(self, a, bs, legs):
        outros = [u for u in self.lembra.get("ultimos", []) if u.get("a") != a]
        self.lembra.guardar(ultimos=[dict(a=a, bs=list(bs), legs=list(legs), quando=time.time()), *outros][:8])

    def _mostrar_ultimos(self):
        us = self.lembra.get("ultimos", [])
        pts = [Path(u["bs"][0]).stem if len(u["bs"]) == 1 else f"{len(u['bs'])} vídeos em português" for u in us]
        self.ultimos.por([(k, [Path(u["a"]).stem, (pt, FRACO), (montagem.quando(u["quando"]), FRACO)])
                          for k, (u, pt) in enumerate(zip(us, pts))])
        if us:
            self.ultimos_titulo.pack(fill="x", pady=(px(22), px(4)))
            self.ultimos.pack(fill="both", expand=True)

    def _usar_ultimo(self, k):
        u = self.lembra["ultimos"][k]
        a, bs, legs = ([p for p in ps if Path(p).is_file()] for ps in ([u["a"]], u["bs"], u.get("legs", [])))
        self._videos(original=a[0] if a else "", portugueses=bs, legs=legs)
        sumiram = len(u["bs"]) - len(bs) + (not a)
        self.status.set(f"{sumiram} vídeo(s) desta comparação não estão mais onde estavam: escolha de novo." if sumiram else
                        "Os vídeos estão de volta. Confira e clique em Comparar.")

    # ------------------------------------------------------------ arrastar para a janela
    def _apareceu(self, _e):
        """Antes de aparecer, a janela ainda não existe para o sistema (e ele a cria logo depois deste aviso)."""
        self.unbind("<Map>")
        self.after(150, self._aceitar_arquivos)

    def _aceitar_arquivos(self):
        put = self.events.put                              # (no meio do arrastar, só avisa: quem age é o _poll)
        arrastar.ligar(self, lambda ps: put(("soltou", ps)), lambda dentro: put(("passando", dentro)),
                       lambda: not self.editor.visivel)    # (no Editor, arrastar é mexer na timeline)

    def _passando(self, dentro):
        if dentro and not self.editor.visivel:
            self.capa.place(relx=0, rely=0, relwidth=1, relheight=1)
            self.capa.lift()
        else:
            self.capa.place_forget()

    def _soltou(self, caminhos):
        self.status.set("Vendo qual vídeo é o original e qual é o português…")
        a, b = bool(self.original), bool(self.portugueses)
        falta = "pt" if self.esperam or a and not b else "orig" if b and not a else None

        def work():
            try:
                achado = arrastar.ler(caminhos, falta)
                self.events.put(("definidos", achado, "", self._olhar_soltos(achado)))
            except Exception as e:                         # noqa: BLE001 — mostra o erro na janela
                self.events.put(("definidos", None, str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _olhar_soltos(self, achado):
        """O que mais esta versão precisa saber dos vídeos que chegaram (roda fora da janela). Vai para o _avisos."""

    def _avisos(self, pt, sobre):
        """Os vídeos em português que chegaram. Devolve uma função que, com os originais, diz o que avisar antes do resto."""
        return lambda originais: ""

    def _definidos(self, achado, erro, sobre=None):
        """Usa os vídeos arrastados: um original preenche os quadros; vários vão para a fila."""
        if achado is None:
            self.status.set("Não consegui ler os vídeos: " + erro)
            messagebox.showerror("Não consegui ler os vídeos", erro)
            return
        orig, pt, legs = achado.originais, achado.portugueses, achado.legendas
        if legs and not (orig or pt):
            self._videos(legs=legs)
            self.status.set(f"Legenda: {nomes(legs)}." + ("" if self.original and self.portugueses else "  Agora arraste os vídeos."))
            return
        if not (orig or pt):
            self.status.set("Nenhum vídeo no que foi arrastado.")
            messagebox.showwarning("Nenhum vídeo", "Não achei vídeos no que você arrastou:\n\n"
                                   + "\n".join(Path(p).name for p in achado.fora))
            return
        if achado.duvida:
            todos = sorted(orig + pt, key=ordem)
            orig = self._perguntar_originais(todos, orig)
            if orig is None:
                self.status.set("Arrastar cancelado: nada mudou.")
                return
            pt = [p for p in todos if p not in orig]
        aviso, esperavam = self._avisos(pt, sobre), self.esperam
        dos_quadros = len(orig) > 1 and not pt and not self.original
        if dos_quadros:                                    # os portugueses vieram antes: estão nos quadros
            pt = self.portugueses
        elif not orig:                                     # os originais vieram antes
            orig = self.esperam
        self.esperam = [] if pt or len(orig) < 2 else orig
        if self.esperam:
            self._videos(legs=self.legs + legs)
            self.status.set(f"{len(orig)} originais: {nomes(orig)}.  Agora arraste os vídeos em português deles.")
            return
        if len(orig) <= 1:                                 # (outro português: a legenda de antes não é dele)
            self._videos(orig[0] if orig else None, pt or None, legs if legs or pt else None)
            self.status.set(aviso([self.original]) + self.PROXIMO[bool(self.original), bool(self.portugueses)])
            return
        pares, sozinhos, como = arrastar.juntar(orig, pt)
        jobs = [dict(a=a, bs=bs) for a, bs in pares]
        if self.queue_running and not self._decidir_fps(jobs):                   # (parada, ela pergunta quando começar)
            self.esperam = esperavam
            self.status.set("Arrastar cancelado: nada mudou.")
            return
        legs = legs + self.legs
        de_quem = legenda.repartir(orig, pt, legs) if legs else {}
        novos = sum(self._enfileirar(**j, segue=True, legs=[x for v in (j["a"], *j["bs"]) for x in de_quem.get(v, ())]) for j in jobs)
        perdidas = [x for x in legs if not any(x in v for v in de_quem.values())]
        self._videos(legs=[], portugueses=[] if dos_quadros else None)
        self._queue_refresh()
        jeito = {"número": "cada um com o português do mesmo número",
                 "ordem": "juntados pela ordem dos nomes, porque os números não combinam: confira",
                 "todos": "cada um com todos os vídeos em português, porque não dá para saber qual é de qual"}[como]
        sem_dono = f"Não sei de qual vídeo é a legenda {nomes(perdidas)}: ficou de fora.  " if perdidas else ""
        self.status.set(f"{aviso(orig)}{sem_dono}{novos} vídeo(s) na fila, {jeito}. Clique em ▶ Comparar a fila."
                        if novos else "Esses vídeos já estavam na fila.")
        if sozinhos:
            messagebox.showwarning("Sem português", "Estes originais ficaram de fora, porque não veio o português "
                                   "com o número deles:\n\n" + "\n".join(Path(p).name for p in sozinhos))

    def _perguntar_originais(self, todos, palpite):
        """O idioma do áudio não disse quem é quem: pergunta. Retorna os originais, ou None (cancelar)."""
        dlg = tk.Toplevel(self)
        dlg.title("Qual é o original?")
        dlg.transient(self)
        dlg.resizable(False, False)
        ttk.Label(dlg, wraplength=px(560), justify="left", text=(
            "O áudio destes vídeos não diz o idioma, então não dá para saber sozinho qual é qual.\n\n"
            "Marque o ORIGINAL (se forem vários, marque todos os originais). "
            "Os que ficarem sem marca entram como português.")).pack(padx=px(20), pady=(px(18), px(10)), anchor="w")
        marcas = [(p, tk.BooleanVar(value=p in palpite)) for p in todos]
        for p, v in marcas:
            ttk.Checkbutton(dlg, text=Path(p).name, variable=v).pack(padx=px(28), pady=1, anchor="w")
        certo = []
        botoes = ttk.Frame(dlg)
        botoes.pack(fill="x", padx=px(20), pady=(px(14), px(16)))
        ttk.Button(botoes, text="Usar assim", command=lambda: (certo.append(1), dlg.destroy())).pack(side="right")
        ttk.Button(botoes, text="Cancelar", command=dlg.destroy).pack(side="right", padx=px(6))
        dlg.bind("<Escape>", lambda e: dlg.destroy())
        dlg.grab_set()
        self.wait_window(dlg)
        return [p for p, v in marcas if v.get()] if certo else None

    # ------------------------------------------------------------ comparar
    def _faltam(self):
        """Diz o que falta para comparar; True se faltou."""
        sumiram = [p for p in (self.original, *self.portugueses) if p and not Path(p).is_file()]
        if self.original and self.portugueses and not sumiram:
            return False
        messagebox.showwarning("Faltam vídeos", "Estes vídeos não estão mais onde estavam:\n\n" + "\n".join(sumiram) if sumiram else
                               "Escolha o vídeo original e o vídeo em português.")
        return True

    def _por_que_nao(self, video):
        """Por que este vídeo não serve para comparar ("só tem legenda, sem imagem"), ou ""."""
        d = self.fichas.get(video, {})
        return (d if "ruim" in d else ficha(video))["ruim"]                      # (se o quadro já o leu, não lê de novo)

    def _so_com_imagem(self, bs):
        """Os vídeos em português que têm imagem. Se algum não tem, diz quais e pergunta se segue sem eles (None = não seguir).
        Em alguns sistemas, a janelinha de aviso não mostra o título."""
        with ThreadPoolExecutor(6) as ex:
            ruins = {b: m for b, m in zip(bs, ex.map(self._por_que_nao, bs)) if m}
        if not ruins:
            return bs
        n, partes = len(ruins), []
        for m in dict.fromkeys(ruins.values()):
            quais = [Path(b).name for b in ruins if ruins[b] == m]
            partes.append(f"{m[0].upper()}{m[1:]}:\n" + "\n".join(quais[:15])
                          + (f"\n… e mais {len(quais) - 15}" if len(quais) > 15 else ""))
        aviso = f"{n} vídeos em português não têm imagem." if n > 1 else "Um vídeo em português não tem imagem."
        partes.append("O download deve ter falhado: baixe de novo.")
        if n == len(bs):
            messagebox.showerror("Sem imagem", aviso, detail="\n\n".join(partes))
            return None
        segue = messagebox.askyesno("Sem imagem", f"{aviso} Comparar sem {'eles' if n > 1 else 'ele'}?", detail="\n\n".join(partes))
        return [b for b in bs if b not in ruins] if segue else None

    def _decidir_fps(self, jobs):
        """Se algum português está longe do fps do original, pergunta (uma vez para todas estas comparações) se converte uma
        cópia dele, e anota a resposta em cada uma. False: a pessoa cancelou, ou um vídeo não abriu."""
        try:
            longe = fps_longe(jobs)
        except Exception as e:                             # noqa: BLE001 — o motivo aparece na tela
            messagebox.showerror("Não consegui ler os vídeos", str(e))
            return False
        sim = self._perguntar_fps(list(dict.fromkeys(x[:3] for x in longe))) if longe else False
        if sim is None:
            return False
        for j in jobs:
            j["fps"] = sim and any(x[3] is j for x in longe)
        return True

    def _perguntar_fps(self, casos):
        """Converter uma cópia do português para o fps do original? True, False (seguir sem converter) ou None (cancelar).
        casos: [(vídeo em português, fps dele, fps do original)]."""
        diz = lambda x: f"{x:.3f}".replace(".", ",")                             # noqa: E731
        um, igual = len(casos) == 1, len({diz(o) for _, _, o in casos}) == 1
        linhas = [f"• {Path(p).name}: {diz(f)} fps" + ("" if igual else f" (o original dele tem {diz(o)})") for p, f, o in casos[:12]]
        if len(casos) > 12:
            linhas.append(f"… e mais {len(casos) - 12}")
        texto = (f"O original tem {diz(casos[0][2])} fps, e o português tem uma diferença grande:" if igual else
                 "O português tem uma diferença grande para o fps do original:") + "\n\n" + "\n".join(linhas) + "\n\n" + (
            "Quer converter uma cópia do português para o fps do original? A comparação, o Editor e a timeline usam a cópia. "
            "Ela fica na pasta do vídeo, em alta qualidade (H.264, CRF 18), com o mesmo som. O seu vídeo não muda." if um else
            "Quer converter cópias em português para o fps do original? A comparação, o Editor e a timeline usam as cópias. "
            "Elas ficam na pasta de cada vídeo, em alta qualidade (H.264, CRF 18), com o mesmo som. Os seus vídeos não mudam.")
        if (livre := disco_apertado([p for p, _, _ in casos])) is not None:
            texto += f"\n\nAtenção: só há {tamanho(livre)} livres no disco, e cada cópia pode ocupar tanto quanto o vídeo, ou mais."
        return self._perguntar("Diferença grande de fps", texto, (
            ("Converter cópia" if um else "Converter cópias", True, True), ("Seguir sem converter", False, True), ("Cancelar", None, True)),
            enter=True)

    def _perguntar(self, titulo, texto, botoes, enter):
        """Uma pergunta com vários botões: [(nome, a resposta dele, dá para clicar?)]. enter: a resposta da tecla Return. A do Esc
        e a de fechar a janelinha é None."""
        dlg, disse = tk.Toplevel(self), []
        dlg.title(titulo)
        dlg.transient(self)
        dlg.resizable(False, False)
        ttk.Label(dlg, wraplength=px(560), justify="left", text=texto).pack(padx=px(20), pady=(px(18), px(12)), anchor="w")
        linha = ttk.Frame(dlg)
        linha.pack(padx=px(16), pady=(0, px(16)), anchor="w")
        responde = lambda x: (disse.append(x), dlg.destroy())                    # noqa: E731
        for nome, x, pode in botoes:
            ttk.Button(linha, text=nome, command=lambda x=x: responde(x), state="normal" if pode else "disabled").pack(
                side="left", padx=px(4))
        dlg.bind("<Return>", lambda e: responde(enter))
        dlg.bind("<Escape>", lambda e: responde(None))
        dlg.grab_set()
        dlg.focus_set()
        self.wait_window(dlg)
        return disse[0] if disse else None

    def _antes_de_comparar(self, bs):
        """O que esta versão confere nos vídeos em português antes de começar."""

    def _start(self):
        if self.busy or self.queue_running or self._faltam():
            return
        if ruim := self._por_que_nao(self.original):
            messagebox.showerror("Sem imagem", f"{Path(self.original).name}: {ruim}")
            return
        a, bs = self.original, self._so_com_imagem(self.portugueses)
        if bs is None:
            return
        job = dict(a=a, bs=bs)
        if not self._decidir_fps([job]):
            return
        if bs != self.portugueses:                         # o quadro mostra só os que vão ser comparados
            self._videos(portugueses=bs)
        self._antes_de_comparar(bs)
        self._lembrar_videos(a, bs, self.legs)
        self.report = self.vista = self.engine = self.ponto = None
        self._comecou("Comparando…")
        self._corpo(self.espera)
        self.adianta.set()                                 # (a medida do som da comparação anterior não atrapalha esta)
        adianta, legs, put = threading.Event(), list(self.legs), self.events.put
        self.adianta = adianta

        def work():
            try:
                eng = self.motor = Engine(a, bs if len(bs) > 1 else bs[0], on_progress=lambda f, m: put(("progress", f, m)),
                                          cancel=self.cancel)
                eng.normalize_pt_fps = job["fps"]
                r = eng.run()
                r.legendas = legs
                v = resumo.olhar(r)
                put(("done", r, v, eng))
                adiantar_o_som(v.m, adianta.is_set)
            except Exception as e:                         # noqa: BLE001 — mostra o erro na janela
                if self.motor is not None:
                    self.motor.close()
                put(("cancelled",) if isinstance(e, Cancelled) else ("error", str(e)))
        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _comecou(self, o_que):
        """Uma comparação ou exportação começou: a faixa do andamento aparece, e só ela dá para cancelar."""
        self.cancel.clear()
        self.busy = True
        self.status.set("")
        self._andando(o_que)
        self._botoes()

    def _andando(self, o_que):
        self.andamento.por(0.0, o_que)
        self.andamento.botao.ligar()
        self.andamento.pack(fill="x", after=self.abas.faixa, pady=(0, 1))

    def _idle(self):
        """Terminou o que estava rodando."""
        self.busy, self.motor = False, None
        if not self.queue_running:                         # (a fila segue: a faixa continua)
            self.andamento.pack_forget()
        if self.report is None and self.agora is self.espera:
            self._mostrar_ultimos()
            self._corpo(self.inicio)
        self._botoes()

    def _cancel(self):
        self.cancel.set()
        self.andamento.botao.ligar(False)
        self.andamento.por(texto="Cancelando…")

    # ------------------------------------------------------------ o resultado
    def _finish(self, r, v):
        """Mostra o resultado de uma comparação. v: o que o resumo.olhar() tirou dela."""
        self.report, self.vista, self.ponto, x = r, v, None, v.placar
        self.numero.configure(text=x["numero"], fg=NIVEIS[x["nivel"]])
        self.frase["text"] = resumo.titulo(Path(r.a).stem)
        self.texto["text"], self.notas["text"] = x["texto"], "\n".join(x["notas"])
        if x["notas"]:
            self.notas.pack(fill="x")
        else:
            self.notas.pack_forget()
        self.mapa.por(r.dur_a, [(a, z, CORES[tipo], nome, diz, k) for a, z, tipo, nome, diz, k in v.trechos],
                      [(t, CORES[tipo], diz, k) for t, tipo, diz, k in v.marcas])
        self._mostrar_balanco()
        linhas = []
        for titulo, tipos in (("FICAM SEM SOM EM PORTUGUÊS", ("falta", "preta")),
                              ("SÓ PARA SABER: NÃO PRECISA FAZER NADA", ("sobra", "muda"))):
            seus = [(k, p) for k, p in enumerate(v.pontos) if p.tipo in tipos]
            if seus:
                linhas.append((None, [f"{titulo} ({len(seus)})"]))
            linhas += [(k, [resumo.relogio(p.a0), (p.nome, dict(falta=FALTA, preta=TEXTO).get(p.tipo, AVISO)), (p.detalhe, FRACO),
                            (resumo.segundos(p.dura), FRACO)]) for k, p in seus]
        if not linhas:
            linhas = [(None, ["NÃO FALTA NADA EM PORTUGUÊS" if r.segments else "NENHUM TRECHO EM COMUM"])]
        if v.cortes:
            linhas.append((None, [f"MAIS {v.cortes} CORTES DA EDIÇÃO, JÁ NO LUGAR: ESTÃO EM “VER EM TEXTO”"]))
        self.lista.sel = []
        self.lista.por(linhas)
        cores = dict(bate=VERDE, parte=AZUL, falta=FALTA, preta=FRACO, troca=AVISO, nota=FRACO)
        self.em_texto.por([(k, [(txt, cores[tipo])]) for k, (txt, tipo) in enumerate(resumo.mapa(r))])
        self._corpo(self.resultado)
        self.previa.por({})
        self.detalhe["text"] = ""
        primeiro = next((k for k, p in enumerate(v.pontos) if p.tipo == "falta"), 0 if v.pontos else None)
        if primeiro is not None:
            self._ponto(primeiro)
        self._botoes()
        self._refresh_file_list()

    def _trocar_lista(self):
        """A lista dos pontos com as imagens, ou o mapa inteiro em texto, que precisa da largura toda."""
        texto = self.em_texto.winfo_manager() == ""
        self.direita.grid_remove() if texto else self.direita.grid()
        (self.lista if texto else self.em_texto).pack_forget()
        (self.em_texto if texto else self.lista).pack(fill="both", expand=True, pady=(px(4), 0))
        self.btn_texto["text"] = "Ver a lista" if texto else "Ver em texto"

    def _ponto(self, k):
        """Um ponto escolhido, na lista ou na barra: os dois o marcam, e o texto e as imagens passam a ser dele."""
        self.ponto, p = k, self.vista.pontos[k]
        self.lista.escolher(k, avisar=False)
        self.mapa.escolher(k)
        self.detalhe["text"] = f"{p.nome}. {p.detalhe}  {resumo.lugar(self.report, p)}"
        self.previa.por({})
        self._pedir_previas()

    def _pedir_previas(self):
        """Lê as imagens do ponto daqui a pouco: quem passa depressa por vários, ou muda o tamanho da janela, só espera a última."""
        if self._espera_previa:
            self.after_cancel(self._espera_previa)
        self._espera_previa = self.after(120, self._previas)

    def _previas(self):
        self._espera_previa = None
        if self.ponto is None or self.previa.tam is None:
            return
        p, r, tam = self.vista.pontos[self.ponto], self.report, self.previa.tam
        self.quadros += 1
        vez, pedidos = self.quadros, {}
        for qual, (ta, tb) in (("ok", p.antes), ("bad", p.depois)):
            pedidos[qual, 0] = r.a, ta, f"original  {resumo.relogio(ta)}"
            arq, t = r.locate_b(tb) if tb is not None else (None, 0)
            pedidos[qual, 1] = arq, t, f"português  {resumo.relogio(t)}" if arq else "não tem"

        def ler(onde):
            arq, t, diz = pedidos[onde]
            try:
                fotos = nucleo.grab(arq, max(0.0, t), 1, (0, 0, 1, 1), 0.0, tam) if arq and vez == self.quadros else ()
            except Exception:                              # noqa: BLE001 — sem a imagem, o texto já diz o que é
                fotos = ()
            return (fotos[0] if len(fotos) else None), diz

        def work():
            with ThreadPoolExecutor(4) as ex:
                self.events.put(("previa", vez, dict(zip(pedidos, ex.map(ler, pedidos))), p.antes[0] > p.depois[0]))
        threading.Thread(target=work, daemon=True).start()

    def _ev_previa(self, vez, prontas, no_comeco):
        if vez == self.quadros and all(f is None or f.shape[1::-1] == self.previa.tam for f, _ in prontas.values()):
            self.previa.por(prontas, no_comeco)

    # --- de que capítulos ele foi feito, e a anotação
    def _mostrar_balanco(self):
        caps = self.vista.capitulos
        if len(self.report.pt_parts()) < 2 or not caps:
            return self.balanco.pack_forget()
        grupo = lambda c: 2 if not c.vale else 1 if c.proximo else 0             # noqa: E731
        self.grupos = [[k for k, c in enumerate(caps) if grupo(c) == g] for g in range(3)]         # (um clique não muda o lugar deles)
        self._etiquetas(resumo.titulo(Path(self.report.a).stem, self.lembra.get("titulos", {})))
        self.balanco.pack(fill="x", pady=(px(8), 0), after=self.do_mapa)

    def _etiquetas(self, titulo=None):
        """Refaz as etiquetas e a anotação. titulo: o dela; None deixa o que está escrito, que a pessoa pode ter mudado."""
        caps = self.vista.capitulos
        self.etiquetas.por([(titulo, [(k, caps[k].nome, resumo.relogio(caps[k].dura), caps[k].vale) for k in ks]) for titulo, ks in
                            zip(("CAPÍTULOS DESTE EPISÓDIO", "CENAS DO PRÓXIMO", "SÓ DE PASSAGEM"), self.grupos)])
        titulo = resumo.titulo_escrito(self.anota.ler()) if titulo is None else titulo
        self.anota.por(resumo.anotacao(titulo, caps, self.lembra.get("formato", 0)))

    def _etiqueta(self, k):
        """Um clique põe ou tira o capítulo da anotação."""
        self.vista.capitulos[k].vale = not self.vista.capitulos[k].vale
        self._etiquetas()
        self._etiqueta_sobre(k)

    def _etiqueta_sobre(self, k):
        c = self.vista.capitulos[k] if k is not None else None
        self.mapa.realcar(c.onde if c else ())
        self.do_mapa["text"] = LEGENDA_DO_MAPA if c is None else (
            f"{c.nome}: {resumo.segundos(c.dura)} neste vídeo, {resumo.onde_fica(c.onde)}.   "
            f"Clique para {'tirar da' if c.vale else 'pôr na'} anotação.")

    def _outro_formato(self):
        self.lembra.guardar(formato=(self.lembra.get("formato", 0) + 1) % resumo.FORMATOS)
        self._etiquetas()

    def _copiou_anotacao(self, texto):
        """Um título mudado à mão serve de modelo para os próximos episódios da mesma novela."""
        modelos = resumo.aprender(Path(self.report.a).stem, resumo.titulo_escrito(texto), self.lembra.get("titulos", {}))
        self.lembra.guardar(titulos=modelos)

    def _save(self):
        p = filedialog.asksaveasfilename(title="Salvar o relatório", defaultextension=".txt", filetypes=[("Texto", "*.txt")],
                                         initialfile=resumo.nome(self.report)[:120] + ".txt")
        if p:
            resumo.gravar(self.report, self.vista, p)
            self._registrar_relatorio(p)
            self.status.set(f"Relatório salvo em {p}")

    def _registrar_relatorio(self, p):
        self._record_created_file(p, "Relatório da comparação")
        self._record_created_file(Path(p).with_suffix(".json"), "O mesmo relatório, para outros programas")

    # ------------------------------------------------------------ a fila
    def _opcoes(self):
        """As opções marcadas agora, que cada comparação da fila leva com ela."""
        return {}

    @staticmethod
    def _job_msg(j):
        st = j["state"]
        return ("cancelada: continua na fila" if j.get("cancelled") else "esperando") if st == "esperando" else \
            "comparando…" if st == "comparando" else "exportando a timeline…" if st == "exportando" else \
            "erro: " + j.get("err", "") if st == "erro" else j.get("done", "pronta")

    def _linha_da_fila(self, n, j):
        cor = dict(pronto=VERDE, erro=FALTA, comparando=AZUL, exportando=AZUL).get(j["state"], FRACO)
        pts = nomes(j["bs"]) if len(j["bs"]) < 4 else f"{len(j['bs'])} vídeos"
        return [(str(n), FRACO), Path(j["a"]).name, pts, (self._job_msg(j), cor)]

    def _job(self, jid):
        return next((j for j in self.jobs if j["id"] == jid), None)

    def _queue_add(self):
        """Põe os vídeos escolhidos na fila e limpa os quadros."""
        if self._faltam():
            return
        job = dict(a=self.original, bs=self.portugueses)
        if self.queue_running and not self._decidir_fps([job]):                  # (parada, ela pergunta quando começar)
            return
        self._antes_de_comparar(self.portugueses)
        if not self._enfileirar(**job, legs=self.legs):
            messagebox.showinfo("Já está na fila", "Esta comparação já está na fila.")
            return
        self._videos("", [], [])
        self._queue_refresh()
        n = sum(j["state"] == "esperando" for j in self.jobs)
        self.status.set(f"Na fila: {n} esperando. Escolha os próximos vídeos, ou clique em ▶ Comparar a fila.")

    def _enfileirar(self, a, bs, segue=False, legs=(), fps=False):
        """Põe uma comparação na fila, com as opções ligadas agora. segue: as opções dela acompanham as da janela até a fila
        começar. legs: os arquivos de legenda dela. fps: converte o português para o fps do original. False se ela já estava lá."""
        key, opts = (str(Path(a).resolve()), tuple(str(Path(b).resolve()) for b in bs)), self._opcoes()
        with self.qlock:
            if any(j["key"] == key and j["state"] != "erro" and j["opts"] == opts and j["legs"] == list(legs) for j in self.jobs):
                return False
            self._qid += 1
            self.jobs.append(dict(id=self._qid, key=key, a=a, bs=list(bs), opts=opts, legs=list(legs), fps=fps,
                                  state="esperando", segue=segue))
        return True

    def _queue_refresh(self):
        if self.jobs:
            self.fila.c["height"] = min(6, max(2, len(self.jobs))) * self.fila.alto
            self.qf.pack(fill="x", padx=px(12), pady=(0, px(8)), before=self.corpo)
        else:
            self.qf.pack_forget()
        self.fila.por([(j["id"], self._linha_da_fila(n, j)) for n, j in enumerate(self.jobs, 1)])
        wait, done = (sum(j["state"] == s for j in self.jobs) for s in ("esperando", "pronto"))
        self.qtitle.set(f"Fila: {wait} esperando" + (f", {done} pronta{'s' if done > 1 else ''}" if done else ""))
        self._botoes()

    def _queue_remove(self):
        with self.qlock:                                   # (a que está rodando não sai)
            self.jobs = [j for j in self.jobs if j["id"] not in self.fila.sel or j["state"] in ("comparando", "exportando")]
        self._queue_refresh()

    def _queue_clear(self):
        pend = sum(j["state"] == "esperando" for j in self.jobs)
        if pend and not messagebox.askyesno("Limpar a fila", f"Tirar tudo da fila? ({pend} ainda esperando.)"):
            return
        with self.qlock:
            self.jobs = [j for j in self.jobs if j["state"] in ("comparando", "exportando")]
        self._queue_refresh()

    def _queue_run(self):
        if self.queue_running or self.busy:
            return
        with self.qlock:
            pending = [j for j in self.jobs if j["state"] == "esperando"]
        for job in pending:
            bons = self._so_com_imagem(job["bs"])
            if bons is None:
                return self._queue_refresh()
            job["bs"] = bons
        if not pending or not self._decidir_fps(pending):
            return self._queue_refresh()
        for job in pending:                                # daqui em diante, as opções dela não mudam mais
            job["segue"], job["nome"] = False, resumo.titulo(Path(job["a"]).stem, self.lembra.get("titulos", {}))
        for job in reversed(pending):
            self._lembrar_videos(job["a"], job["bs"], job["legs"])
        self.queue_running = True
        self._qrun += 1
        self.cancel.clear()
        self.status.set("")
        self._andando("Começando a fila…")
        if self.report is None:
            self._corpo(self.espera)
        self._queue_refresh()
        threading.Thread(target=self._queue_work, args=(self._qrun,), daemon=True).start()

    def _queue_work(self, run):
        """Roda a fila, uma comparação por vez (o que entrar na fila enquanto ela roda também é feito). Erro numa não para as
        outras; Cancelar para tudo."""
        put = self.events.put
        while not self.cancel.is_set():
            with self.qlock:
                pend = [j for j in self.jobs if j["state"] == "esperando"]
                if not pend:
                    break
                job = pend[0]
                pos = sum(1 for j in self.jobs if j.get("run") == run) + 1
                job.update(state="comparando", run=run, tag=f"[{pos} de {pos + len(pend) - 1}]  ")
                job.pop("cancelled", None)
                for j in self.jobs:
                    if j is not job:
                        j["engine"] = None                 # só o motor da última fica na memória
            put(("qstate", job["id"]))
            try:
                r, eng, res = rodar(job, put, self.cancel, self.depois)
                job.update(report=r, engine=eng, result=res, done=self._feito(job, r, res), state="pronto")
                put(("qdone", job["id"]))
            except Cancelled:
                self._soltar_motor(job)
                job.update(state="esperando", cancelled=True, run=None)
                put(("qstate", job["id"]))
                break
            except Exception as e:                         # noqa: BLE001 — segue para a próxima
                self._soltar_motor(job)
                job.update(state="erro", err=str(e))
                put(("qstate", job["id"]))
        put(("qend", run))

    @staticmethod
    def _feito(job, r, res):
        """O que a fila diz de uma comparação pronta."""
        x = job["vista"].placar
        return (f"pronta: {x['numero']} em português" if r.segments else "pronta: nada bate") + ", fps convertido" * bool(r.fps_conversions)

    @staticmethod
    def _soltar_motor(job):
        """Fecha o motor de uma comparação que parou no meio; ele pode nem ter sido criado."""
        eng, job["engine"] = job.get("engine"), None
        if eng is not None:
            eng.close()

    def _queue_ver(self, k):
        """Um clique numa pronta mostra o resultado dela."""
        j = self._job(k)
        if j and j.get("report") and self.report is not j["report"]:
            self.engine = j.get("engine")
            self._finish(j["report"], j["vista"])

    def _queue_open(self, k):
        """Dois cliques abrem a timeline dela no Editor."""
        j = self._job(k)
        if j and j.get("report"):
            if (arq := j.get("timeline")) and arq.exists():                      # (se ela saiu da lista, o Editor monta de novo)
                self.editor.abrir_guardada(arq)
            self._abrir_no_editor()

    def _queue_finished(self, run):
        ok, bad = ([j for j in self.jobs if j.get("run") == run and j["state"] == s] for s in ("pronto", "erro"))
        if not ok and not bad:
            self.status.set("Fila parada: o que faltou continua nela." if self.cancel.is_set() else "Fila: nada para comparar.")
            return
        frase = f"{len(ok)} pronta{'' if len(ok) == 1 else 's'}" + (f", {len(bad)} com erro" if bad else "") \
            + (". A fila foi parada, e o que faltou continua nela." if self.cancel.is_set() else ".")
        self.status.set(frase)
        linhas = [f"✓ {Path(j['a']).name}: {j['done']}" for j in ok] + [f"✗ {Path(j['a']).name}: {j['err']}" for j in bad]
        self._fim_da_fila(frase, linhas, ok)

    def _fim_da_fila(self, frase, linhas, prontas):
        messagebox.showinfo("Fila concluída", frase, detail="\n".join(linhas) + (
            "\n\nCada uma já está na lista da aba Editor, e o relatório dela, na pasta do vídeo original." if prontas else ""))

    # ------------------------------------------------------------ o que chega das outras threads
    def _poll(self):
        try:
            while True:
                tipo, *dados = self.events.get_nowait()
                getattr(self, "_ev_" + tipo)(*dados)
        except queue.Empty:
            pass
        finally:                                           # (um erro num deles não pode deixar a janela surda)
            self.after(100, self._poll)

    def _ev_progress(self, f, texto):
        if not self.cancel.is_set():
            self.andamento.por(f, texto)

    def _ev_done(self, r, v, eng):
        self.engine = eng
        self._idle()
        self._finish(r, v)
        self._registrar_copias(r)
        self.status.set(f"Comparado em {resumo.segundos(r.elapsed)}." + (f"   Enquadramento: {r.geometry}." if r.geometry else ""))

    def _ev_cancelled(self):
        self._idle()
        self.status.set("Cancelado.")

    def _ev_error(self, erro):
        self._idle()
        self.status.set("Erro: " + erro)
        messagebox.showerror("Erro", erro)

    def _ev_passando(self, dentro):
        self._passando(dentro)

    def _ev_soltou(self, caminhos):
        self._soltou(caminhos)

    def _ev_definidos(self, *dados):
        self._definidos(*dados)

    def _ev_qcompared(self, k, r, v):
        self.engine = (self._job(k) or {}).get("engine")
        self._finish(r, v)
        self._registrar_copias(r)
        self.fila.escolher(k, avisar=False)
        self._queue_refresh()

    def _ev_qstate(self, k):
        self._queue_refresh()

    def _ev_qdone(self, k):
        j = self._job(k)
        if j:
            if j.get("relatorio"):
                self._registrar_relatorio(j["relatorio"])
            self._registrar_da_fila(j)
        self._queue_refresh()

    def _registrar_da_fila(self, j):
        """Anota na aba Arquivos o que esta versão criou para uma comparação da fila."""

    def _ev_qend(self, run):
        self.queue_running = False
        self._idle()
        self._queue_refresh()
        self._queue_finished(run)

    # ------------------------------------------------------------ o cache: só é apagado quando se pede e se confirma
    def _ask_clear_cache(self):
        n, size = nucleo.cache_usage()
        fazer = self._perguntar(
            "Apagar o cache", f"O cache guarda o que já foi lido de cada vídeo, para a próxima comparação do mesmo vídeo ser rápida. "
            f"Agora: {n} arquivo{'s' if n != 1 else ''}, {tamanho(size)}.\n\nSem ele, cada vídeo é lido do zero na próxima comparação. "
            "Os vídeos, as timelines e os relatórios não são tocados.",
            (("Cancelar", None, True), ("Só apagar", "apagar", True),
             ("Apagar e comparar de novo", "comparar", bool(self.original and self.portugueses))), enter=None)
        if fazer is None:
            return
        n, size = nucleo.clear_cache()
        self.status.set(f"Cache apagado: {n} arquivo{'s' if n != 1 else ''}, {tamanho(size)} liberados.")
        self._refresh_file_list()
        if fazer == "comparar":
            self._start()
