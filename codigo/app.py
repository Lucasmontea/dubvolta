"""
luc_sync — painel visual.

Escolha o vídeo ORIGINAL e o vídeo em PORTUGUÊS e clique em Comparar. O
painel mostra só os pontos onde as imagens deixam de bater, com prévia lado a
lado. Se o original junta dois capítulos, "+ Outro vídeo" acrescenta o vídeo
em português que vem DEPOIS (a comparação segue nele quando o 1º acaba; os
arquivos não são emendados).

EDITOR: depois de comparar, a aba Editor abre com o episódio já montado
(editor.py): ouvir com a imagem do original, completar o que falta, pôr fades
e gerar o som pronto.

FILA: "+ Adicionar à fila" guarda os vídeos escolhidos e limpa os campos para o
próximo; "▶ Comparar a fila" compara um por vez. Cada um vira uma timeline na
lista do Editor, com o relatório na pasta do vídeo original.

ARRASTAR: soltar os vídeos na janela define sozinho qual é o original e qual é
o português (arrastar.py). Um original preenche os campos; vários viram a fila,
cada um com o português do mesmo número. As duas metades podem vir de pastas
diferentes, uma de cada vez.

    python app.py [original portugues [portugues2 ...] [--run]]
"""
from __future__ import annotations

import json
import queue
import sys
import threading
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, ttk

from PIL import Image, ImageTk

import arrastar
import legenda
import montagem
import novela_sync
import sequencia
import sistema
from arrastar import ordem as natural_key
from editor import Editor, letra
from novela_sync import tc
from sistema import px
from sync_engine import Cancelled, Engine, preview_frames

VIDEO_TYPES = [("Vídeos", " ".join(f"*{e}" for e in arrastar.EXTENSOES)), ("Todos os arquivos", "*")]
PREV = px(256), px(144)
INICIO = "Escolha os dois vídeos e clique em Comparar."
LEG_TYPES = [("Legendas", " ".join(f"*{e}" for e in legenda.EXTENSOES)), ("Todos os arquivos", "*")]
SEM_LEG = "automática: a que vier com o vídeo em português (dentro dele, ou ao lado e com o mesmo nome)"


def _tamanho(b):
    return f"{b / 1e9:.1f} GB".replace(".", ",") if b >= 1e9 else f"{max(1, round(b / 1e6))} MB"


def summary_for(r):
    """Texto do resumo de uma comparação (a linha grande do painel) e se bate tudo."""
    speed = ""
    if abs(r.speed - 1) > 0.0005:
        pct = (1 / r.speed - 1) * 100
        speed = f"   (o português passa {abs(pct):.2f}% {'mais rápido' if pct > 0 else 'mais devagar'})"
    converted = (f"\n✓ {len(r.fps_conversions)} cópia(s) H.264 de alta qualidade (CRF 18) do português "
                 "convertida(s) "
                 "para o fps do original; os originais foram mantidos."
                 if r.fps_conversions else "")
    # com vários vídeos em português: algum deles não bate com nada?
    ps = r.pt_parts()
    aviso = ""
    if len(ps) > 1:
        used = {sequencia.locate(ps, s["v"] * (s["a0"] + s["a1"]) / 2 + s["c"])[0] for s in r.segments}
        nao = [f"{k + 1}º vídeo em português ({p['name']})" for k, p in enumerate(ps) if k not in used]
        if len(nao) == 1:
            aviso = f"\n⚠ O {nao[0]} não bate com nenhum trecho deste original — confira se é o arquivo certo"
        elif nao:
            aviso = (f"\n⚠ Estes vídeos não batem com nenhum trecho deste original: {'; '.join(nao)} — "
                     f"confira se são os arquivos certos")
    if r.problems:
        n = len(r.problems)
        ok_s = sum(max(0.0, s["a1"] - s["a0"]) for s in r.segments)
        return (f"✗ {n} ponto{'s' if n > 1 else ''} onde as imagens não batem{speed}{converted}\n"
                f"{ok_s / max(1e-6, r.dur_a) * 100:.0f}% do original bate com o português"
                + (f" ({len(ps)} vídeos)" if len(ps) > 1 else "") + ", em "
                f"{len(r.segments)} trecho(s) — o mapa abaixo mostra onde cada um está no português" + aviso), False
    return f"✓ As imagens batem do início ao fim{speed}{converted}" + aviso, True


def write_report(r, summary, p):
    """Relatório em texto (e .json ao lado) de uma comparação."""
    ps = r.pt_parts()
    lines = [f"Original:  {r.a}"]
    lines += ([f"Português: {r.b}"] if len(ps) == 1 else
              [f"Português ({len(ps)} vídeos, em sequência):"] + [f"   {k + 1}º vídeo: {q['path']}" for k, q in enumerate(ps)])
    lines += [f"Velocidade do português em relação ao original: {r.speed:.5f}",
              f"Enquadramento: {r.geometry}", ""]
    for item in r.fps_conversions:
        lines.append(f"Cópia convertida H.264 CRF 18 ({item['target_fps']:.3f} fps): {item['output']}")
        lines.append(f"   Original preservado: {item['source']}")
    if r.fps_conversions:
        lines.append("")
    lines += [summary, ""]
    for n, pr in enumerate(r.problems, 1):
        lines.append(f"{n}. {pr.kind}")
        lines.append(f"   Original:  {tc(pr.a_start)} → {tc(pr.a_end)}")
        lines.append(f"   Português: {r.tcb(pr.b_start)} → {r.tcb(pr.b_end)}")
        lines.append(f"   {pr.desc}")
    lines += ["", "Mapa (onde cada trecho do original está no português):"]
    lines += [txt for txt, _ in App._map_rows(r)]
    Path(p).write_text("\n".join(lines), encoding="utf-8")
    Path(p).with_suffix(".json").write_text(json.dumps(r.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")


def export_name(r):
    """Nome padrão dos arquivos: "<original> x <português> [+ <português 2>...]"."""
    return f"{Path(r.a).stem} x " + " + ".join(
        Path(q.get("name", q["path"])).stem for q in r.pt_parts())


class CancelarUma(threading.Event):
    """O cancelar de uma comparação da fila: o da fila também vale para ela, mas fechar o motor dela não para a fila."""
    def __init__(self, fila):
        super().__init__()
        self.fila = fila

    def is_set(self):
        return super().is_set() or self.fila.is_set()


def guardar_montagem(r):
    """Põe o episódio montado na lista do Editor. Retorna (arquivo dele lá, montagem)."""
    m = montagem.da_comparacao(r)
    arq, m.nome = montagem.vaga(m)
    m.guardar(arq)
    return arq, m


def run_job(job, put, cancel):
    """Uma comparação da fila: compara, monta o episódio e grava o relatório na pasta do vídeo original. put(evento)
    manda o andamento para o painel. Retorna (relatório, motor, (arquivo da montagem, montagem) ou None)."""
    a, bs = job["a"], job["bs"]
    tag = job.get("tag", "")
    prog = lambda f, m: put(("progress", f, f"{tag}{m}"))                    # noqa: E731
    faltam = [x for x in [a] + list(bs) if not Path(x).is_file()]
    if faltam:
        raise RuntimeError("não encontrei " + ", ".join(Path(x).name for x in faltam) + " (foi movido ou apagado?)")
    eng = Engine(a, bs if len(bs) > 1 else bs[0], 5, on_progress=prog,
                 on_checkpoint=lambda c: put(("checkpoint", c)), on_problem=lambda p: put(("problem", p)),
                 cancel=CancelarUma(cancel))
    job["engine"] = eng                                # (se algo falhar daqui para a frente, a fila fecha este motor)
    eng.normalize_pt_fps = bool(job.get("fps_convert"))
    put(("qengine", job["id"], eng))
    r = eng.run()
    r.legendas = list(job.get("legs", ()))
    put(("qcompared", job["id"], r))
    write_report(r, summary_for(r)[0], Path(a).parent / (export_name(r) + "_relatorio.txt"))
    if not r.segments:                                  # nada bate: não há o que montar
        return r, eng, None
    job["state"] = "montando"
    put(("qstate", job["id"]))
    eng.on_problem = lambda pr: None
    eng.measure_map(on_progress=prog)
    prog(1.0, "Montando o episódio…")
    return r, eng, guardar_montagem(r)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(sistema.TITULO)
        W, H = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{min(px(1440), W)}x{min(px(820), H - px(80))}")
        self.minsize(min(px(1000), W), min(px(640), H - px(80)))
        if W < px(1500) or H < px(900):                    # numa tela pequena, a janela já abre no tamanho dela
            self.state("zoomed")
        icone = sistema.PASTA / "icone.ico"
        if icone.is_file():
            self.iconbitmap(default=str(icone))
        ttk.Style(self).configure("Treeview", rowheight=tkfont.nametofont("TkDefaultFont").metrics("linespace") + px(5))
        self.events: queue.Queue = queue.Queue()
        self.cancel = threading.Event()
        self.worker: threading.Thread | None = None
        self.report = None
        self.engine = None
        self.created_files = []
        self.problems = []
        self._photos = []
        self.busy = False                                  # uma comparação avulsa rodando?
        self.jobs = []                                     # fila: dict(id, a, bs, legs, state, ...)
        self.esperam = []                                  # originais já arrastados, à espera dos portugueses
        self.legs = []                                     # arquivos de legenda escolhidos
        self.qlock = threading.Lock()
        self.queue_running = False
        self._qid = 0
        self._qrun = 0
        self._qf_shown = False
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(100, self._poll)
        self.bind("<Map>", self._apareceu)

    def _close(self):
        self.editor.fechar()
        self.cancel.set()
        if self.engine is not None:
            self.engine.close()
        self.destroy()

    # ------------------------------------------------------------ layout
    def _build(self):
        pad = dict(padx=px(10), pady=px(6))
        cima = self.cima = ttk.Frame(self)                 # tudo o que fica acima das abas (o Editor usa a janela inteira)
        cima.pack(fill="x")
        top = ttk.Frame(cima)
        top.pack(fill="x", **pad)
        self.top = top
        self.path_a = tk.StringVar()
        self.path_b = tk.StringVar()                       # 1º vídeo em português
        self.path_a.trace_add("write", self._input_paths_changed)
        self.path_b.trace_add("write", self._input_paths_changed)
        self.pt_rows = []                                  # vídeos em português seguintes: (var, widgets...)
        self.pt_titulo = tk.StringVar(value="2. Vídeo em português")
        for row, (label, var, cmd) in enumerate((
                (dict(text="1. Vídeo original (imagem original)"), self.path_a, lambda: self._choose(self.path_a)),
                (dict(textvariable=self.pt_titulo), self.path_b, self._choose_pt))):
            ttk.Label(top, width=32, **label).grid(row=row, column=0, sticky="w", pady=px(3))
            ttk.Entry(top, textvariable=var).grid(row=row, column=1, sticky="ew", padx=px(6))
            ttk.Button(top, text="Escolher…", command=cmd).grid(row=row, column=2)
        outro = ttk.Button(top, text="+ Outro vídeo", command=self._add_pt_click)
        outro.grid(row=1, column=3, padx=(px(6), 0))
        # os seguintes ficam numa lista que rola: com muitos, o resto da janela continua aparecendo
        self.pt_canvas = tk.Canvas(top, height=1, highlightthickness=0, borderwidth=0, yscrollincrement=1)
        self.pt_lista = ttk.Frame(self.pt_canvas)
        self.pt_lista.columnconfigure(1, weight=1)
        self.pt_lista.columnconfigure(3, minsize=outro.winfo_reqwidth() + 6)      # (as colunas batem com as de cima)
        self.pt_canvas.create_window(0, 0, window=self.pt_lista, anchor="nw", tags="lista")
        self.pt_barra = ttk.Scrollbar(top, orient="vertical", command=self.pt_canvas.yview)
        self.pt_canvas.configure(yscrollcommand=self.pt_barra.set)
        self.pt_canvas.bind("<Configure>", lambda e: self.pt_canvas.itemconfigure("lista", width=e.width))
        self.pt_lista.bind("<Configure>", self._ajustar_lista)
        self.bind("<Configure>", lambda e: e.widget is self and self._ajustar_lista(), add="+")
        self.bind_class("ListaPt", "<MouseWheel>", lambda e: self._rolar_lista(e.delta / 120 * self._altura_da_linha()))
        self.bind_class("ListaPt", "<FocusIn>", lambda e: self._mostrar_na_lista(e.widget))
        self._na_lista(self.pt_canvas, self.pt_lista)
        self.leg_txt = tk.StringVar(value=SEM_LEG)         # (embaixo dos vídeos em português que vierem depois)
        ttk.Label(top, text="3. Legenda em português (opcional)", width=32).grid(row=99, column=0, sticky="w", pady=px(3))
        ttk.Entry(top, textvariable=self.leg_txt, state="readonly").grid(row=99, column=1, sticky="ew", padx=px(6))
        ttk.Button(top, text="Escolher…", command=self._choose_leg).grid(row=99, column=2)
        self.btn_leg = ttk.Button(top, text="✕", width=3, command=lambda: self._set_legs([]))
        top.columnconfigure(1, weight=1)

        opts = ttk.Frame(cima)
        opts.pack(fill="x", **pad)
        self.interval = tk.StringVar(value="5")            # (a comparação é sempre completa)
        self.btn_run = ttk.Button(opts, text="▶  Comparar", command=self._start)
        self.btn_run.pack(side="left", padx=(0, px(6)))
        self.btn_qadd = ttk.Button(opts, text="+ Adicionar à fila", command=self._queue_add)
        self.btn_qadd.pack(side="left", padx=(0, px(12)))
        self.btn_cancel = ttk.Button(opts, text="Cancelar", command=self._cancel, state="disabled")
        self.btn_cancel.pack(side="left")
        self.btn_cache = ttk.Button(opts, text="Apagar cache…", command=self._ask_clear_cache)
        self.btn_cache.pack(side="left", padx=(px(18), 0))
        self.btn_save = ttk.Button(opts, text="Salvar relatório…", command=self._save, state="disabled")
        self.btn_save.pack(side="right")
        self.btn_editor = ttk.Button(opts, text="Abrir no Editor", command=self._abrir_no_editor, state="disabled")
        self.btn_editor.pack(side="right", padx=px(6))

        # --- fila (aparece quando há algo nela)
        self.qf = ttk.Frame(cima)
        qtop = ttk.Frame(self.qf)
        qtop.pack(fill="x")
        self.qtitle = tk.StringVar(value="Fila")
        ttk.Label(qtop, textvariable=self.qtitle, font=letra(14, "bold")).pack(side="left")
        self.btn_qrun = ttk.Button(qtop, text="▶  Comparar a fila", command=self._queue_run)
        self.btn_qrun.pack(side="left", padx=(px(12), px(6)))
        self.btn_qdel = ttk.Button(qtop, text="Tirar da fila", command=self._queue_remove)
        self.btn_qdel.pack(side="left")
        self.btn_qclr = ttk.Button(qtop, text="Limpar a fila", command=self._queue_clear)
        self.btn_qclr.pack(side="left", padx=px(6))
        ttk.Label(qtop, foreground="#555", text="cada uma vira uma timeline no Editor · dois cliques numa pronta abrem ela").pack(side="left", padx=(px(10), 0))
        qlist = ttk.Frame(self.qf)
        qlist.pack(fill="x", pady=(px(4), 0))
        qcols = ("n", "orig", "pt", "estado")
        self.qtree = ttk.Treeview(qlist, columns=qcols, show="headings", height=4, selectmode="extended")
        for c, title, w, stretch in (("n", "#", 32, False), ("orig", "Original", 330, False),
                                     ("pt", "Português", 330, False), ("estado", "Andamento", 420, True)):
            self.qtree.heading(c, text=title)
            self.qtree.column(c, width=px(w), anchor="center" if c == "n" else "w", stretch=stretch)
        for tag, color in (("pronto", "#1a7f37"), ("erro", "#c0392b"), ("comparando", "#2563eb"),
                           ("montando", "#2563eb")):
            self.qtree.tag_configure(tag, foreground=color)
        qsb = ttk.Scrollbar(qlist, orient="vertical", command=self.qtree.yview)
        self.qtree.configure(yscrollcommand=qsb.set)
        self.qtree.pack(side="left", fill="x", expand=True)
        qsb.pack(side="right", fill="y")
        self.qtree.bind("<Double-1>", self._queue_open)
        self.qtree.bind("<Delete>", lambda e: self._queue_remove())
        self.qtree.bind("<BackSpace>", lambda e: self._queue_remove())

        prog = ttk.Frame(cima)
        prog.pack(fill="x", **pad)
        self.prog_frame = prog
        self.progress = ttk.Progressbar(prog, mode="determinate", maximum=1000)
        self.progress.pack(fill="x")
        self.status = tk.StringVar(value=INICIO)
        ttk.Label(prog, textvariable=self.status).pack(anchor="w", pady=(px(4), 0))

        # cobre a janela enquanto os arquivos arrastados estão em cima dela
        self.capa = tk.Label(self, text="Solte os vídeos aqui\n\nO programa vê qual é o original e qual é o português",
                             font=letra(27, "bold"), bg="#dbeafe", fg="#1d4ed8")
        self.capa.bind("<Button-1>", lambda e: self._passando(False))

        self.summary = tk.StringVar(value="")
        self.summary_lbl = tk.Label(cima, textvariable=self.summary, font=letra(18, "bold"),
                                    anchor="w", justify="left")
        self.summary_lbl.pack(fill="x", padx=px(10), pady=(px(4), px(2)))
        self.summary_lbl.bind("<Configure>", lambda e: self.summary_lbl.configure(wraplength=max(px(200), e.width - px(8))))

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True, padx=px(10), pady=(0, px(10)))
        body = ttk.Frame(self.tabs)
        files = ttk.Frame(self.tabs, padding=px(10))
        self.editor = Editor(self.tabs, self)
        self.tabs.add(body, text="Comparação")
        self.tabs.add(self.editor, text="Editor")
        self.tabs.add(files, text="Arquivos")
        self.tabs.bind("<<NotebookTabChanged>>", self._trocou_aba)
        # (clicar no nome da aba que já está na frente levaria as teclas do Editor para a barra das abas)
        self.tabs.bind("<FocusIn>", lambda e: self._no_editor() and self.editor.tl.focus_set())
        self._build_files_tab(files)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)

        # --- esquerda: pontos onde não bate + checkpoints
        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, px(12)))
        ttk.Label(left, text="Pontos onde as imagens NÃO batem", font=letra(14, "bold")).pack(anchor="w")
        cols = ("n", "tipo", "para", "volta", "pt", "dur")
        self.tree = ttk.Treeview(left, columns=cols, show="headings", height=9, selectmode="browse")
        for c, title, w, anchor in (("n", "#", 32, "center"), ("tipo", "O que aconteceu", 210, "w"),
                                    ("para", "Para de bater (original)", 150, "center"),
                                    ("volta", "Volta a bater (original)", 150, "center"),
                                    ("pt", "No português", 240, "center"), ("dur", "Duração", 66, "center")):
            self.tree.heading(c, text=title)
            self.tree.column(c, width=px(w), anchor=anchor, stretch=(c == "tipo"))
        self.tree.pack(fill="both", expand=True, pady=(px(4), px(4)))
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.detail = tk.StringVar(value="")
        ttk.Label(left, textvariable=self.detail, wraplength=px(700), justify="left").pack(anchor="w", pady=(0, px(8)))

        ttk.Label(left, text="Mapa — onde cada trecho do original está no português (em ordem)",
                  font=letra(13, "bold")).pack(anchor="w")
        mapf = ttk.Frame(left)
        mapf.pack(fill="both", expand=False)
        self.log = tk.Listbox(mapf, height=11, font=letra(12, nome="Consolas"), activestyle="none")
        sb = ttk.Scrollbar(mapf, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        self.log.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        # --- direita: prévia
        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky="n")
        ttk.Label(right, text="Prévia (clique num ponto da lista)", font=letra(14, "bold")).pack(anchor="w")
        self.prev_labels = {}
        self._blank = ImageTk.PhotoImage(Image.new("RGB", PREV, (40, 40, 40)))
        for key, title in (("ok", "Logo antes — ainda bate"), ("bad", "Logo depois — já não bate")):
            box = ttk.LabelFrame(right, text=title)
            box.pack(fill="x", pady=px(6))
            for col, who in enumerate(("Original", "Português")):
                f = ttk.Frame(box)
                f.grid(row=0, column=col, padx=px(6), pady=px(4))
                img = tk.Label(f, image=self._blank, bd=0)
                img.pack()
                cap = ttk.Label(f, text=who)
                cap.pack()
                self.prev_labels[(key, col)] = (img, cap)
        self._refresh_file_list()

    def _no_editor(self):
        return self.tabs.select() == str(self.editor)

    def _trocou_aba(self, _e=None):
        """O Editor usa a janela inteira: o resto some enquanto ele está na frente."""
        if self._no_editor():
            self._passando(False)
            self.cima.pack_forget()
            self.tabs.pack_configure(padx=0, pady=0)
            self.editor.mostrar()
        elif self.editor.visivel:
            self.editor.esconder()
            self.tabs.pack_configure(padx=px(10), pady=(0, px(10)))
            self.cima.pack(fill="x", before=self.tabs)

    def _build_files_tab(self, parent):
        ttk.Label(
            parent,
            text=("Os vídeos são só lidos, nunca alterados: mantenha eles no lugar enquanto o episódio estiver no Editor. O mesmo "
                  "vale para as cópias com o fps ajustado. O cache pode ser limpo pelo botão “Apagar cache…”."),
            wraplength=px(1250), justify="left"
        ).pack(fill="x", pady=(0, px(8)))
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        columns = ("category", "status", "path")
        self.file_tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse")
        self.file_tree.heading("category", text="Tipo")
        self.file_tree.heading("status", text="Estado / orientação")
        self.file_tree.heading("path", text="Caminho completo")
        self.file_tree.column("category", width=px(170), stretch=False)
        self.file_tree.column("status", width=px(370), stretch=False)
        self.file_tree.column("path", width=px(780), stretch=True)
        yscroll = ttk.Scrollbar(frame, orient="vertical", command=self.file_tree.yview)
        xscroll = ttk.Scrollbar(parent, orient="horizontal", command=self.file_tree.xview)
        self.file_tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.file_tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        xscroll.pack(fill="x")
        self.file_tree.bind("<<TreeviewSelect>>", self._file_selected)
        self.file_tree.bind("<Double-1>", self._reveal_file)

        controls = ttk.Frame(parent)
        controls.pack(fill="x", pady=(px(8), 0))
        self.file_path = tk.StringVar(value="Selecione um item para ver o caminho completo.")
        ttk.Label(controls, textvariable=self.file_path, wraplength=px(1000), justify="left").pack(
            side="left", fill="x", expand=True)
        ttk.Button(controls, text="Copiar caminho", command=self._copy_file_path).pack(side="right", padx=(px(6), 0))
        ttk.Button(controls, text="Mostrar na pasta", command=self._reveal_file).pack(side="right")

    def _input_paths_changed(self, *_):
        self._refresh_file_list()

    def _file_selected(self, _event=None):
        selected = self.file_tree.selection()
        if selected:
            self.file_path.set(self.file_tree.set(selected[0], "path"))

    def _selected_file_path(self):
        selected = self.file_tree.selection()
        return Path(self.file_tree.set(selected[0], "path")) if selected else None

    def _copy_file_path(self):
        path = self._selected_file_path()
        if path is None:
            return
        self.clipboard_clear()
        self.clipboard_append(str(path))
        self.file_path.set(f"Caminho copiado: {path}")

    def _reveal_file(self, _event=None):
        path = self._selected_file_path()
        if path is not None:
            try:
                sistema.mostrar(path)
            except OSError as exc:
                messagebox.showerror("Não consegui abrir a pasta", str(exc))

    def _refresh_file_list(self):
        if not hasattr(self, "file_tree"):
            return
        self.file_tree.delete(*self.file_tree.get_children())
        entries = []
        seen = set()

        def add(category, note, raw_path):
            path = Path(raw_path).expanduser()
            key = str(path.resolve(strict=False))
            if key not in seen:
                entries.append((category, note, path))
                seen.add(key)

        report = self.report
        a = report.a if report else self.path_a.get().strip()
        bs = [part["path"] for part in report.pt_parts()] if report else self._pt_paths()
        if a:
            add("Vídeo original", "Fonte — não é alterado", a)
        for i, path in enumerate(bs, 1):
            add(f"Português {i}", "Fonte — não é alterada", path)
        if report:
            for item in report.fps_conversions:
                add("Cópia com FPS ajustado",
                    "H.264 CRF 18 (com perdas); a montagem usa este arquivo", item["output"])
        for description, path in self.created_files:
            category = "Cópia com FPS ajustado" if "Cópia temporária H.264" in description else "Arquivo gerado"
            add(category, description, path)
        n_cache, size_cache = novela_sync.cache_usage()
        add("Cache de miniaturas",
            f"{n_cache} arquivo(s), {_tamanho(size_cache)} — limpável pelo botão acima",
            novela_sync.CACHE)
        if sistema.REGISTRO.exists():
            add("Registro de erros", "Mande este arquivo se algo der errado", sistema.REGISTRO)
        for index, (category, note, path) in enumerate(entries):
            status = note
            try:
                if path.is_file():
                    status += f" · {_tamanho(path.stat().st_size)}"
                elif not path.exists():
                    status += " · não encontrado"
            except OSError:
                status += " · não encontrado"
            self.file_tree.insert("", "end", iid=str(index), values=(category, status, str(path)))
        if entries:
            self.file_tree.selection_set("0")
            self._file_selected()
        else:
            self.file_path.set("Selecione um item para ver o caminho completo.")

    def _record_created_file(self, path, description):
        if path is None:
            return
        path = str(Path(path).expanduser())
        if all(existing != path for _, existing in self.created_files):
            self.created_files.append((description, path))
        self._refresh_file_list()

    # ----------------------------------------------------------- actions
    def _choose(self, var):
        p = filedialog.askopenfilename(title="Escolher vídeo", filetypes=VIDEO_TYPES)
        if p:
            if var is self.path_a:
                self.esperam = []
            var.set(p)

    # --- vídeos em português: o 1º e, se o original junta capítulos, os seguintes
    def _choose_pt(self):
        """1º vídeo em português. Escolhendo VÁRIOS de uma vez (Ctrl-clique), eles
        entram todos, em ordem de nome, substituindo os que estavam."""
        ps = filedialog.askopenfilenames(title="Escolher vídeo(s) em português — vários = em sequência",
                                         filetypes=VIDEO_TYPES)
        ps = sorted(ps, key=natural_key) if ps else []
        if len(ps) == 1:
            self.path_b.set(ps[0])
        elif ps:
            self._set_pts(ps)

    def _set_pts(self, ps):
        """Os vídeos em português passam a ser estes, nesta ordem."""
        while self.pt_rows:
            self._remove_pt_row(self.pt_rows[-1][0])
        self.path_b.set(ps[0] if ps else "")
        for p in ps[1:]:
            self._add_pt_row(p)
        self.pt_canvas.yview_moveto(0)

    def _add_pt_click(self):
        ps = filedialog.askopenfilenames(title="Vídeo em português que vem DEPOIS", filetypes=VIDEO_TYPES)
        for p in sorted(ps, key=natural_key) if ps else []:
            if not self.path_b.get().strip():
                self.path_b.set(p)
            else:
                self._add_pt_row(p)
                self._mostrar_na_lista(self.pt_rows[-1][2])

    def _add_pt_row(self, path=""):
        var = tk.StringVar(value=path)
        var.trace_add("write", self._input_paths_changed)
        lbl = ttk.Label(self.pt_lista, width=-32)          # (largura mínima: o texto não é cortado)
        ent = ttk.Entry(self.pt_lista, textvariable=var)
        btn = ttk.Button(self.pt_lista, text="Escolher…", command=lambda: self._choose(var))
        rm = ttk.Button(self.pt_lista, text="✕", width=3, command=lambda: self._remove_pt_row(var))
        self._na_lista(lbl, ent, btn, rm)
        self.pt_rows.append((var, lbl, ent, btn, rm))
        self._regrid_pt()

    def _remove_pt_row(self, var):
        for row in self.pt_rows:
            if row[0] is var:
                for w in row[1:]:
                    w.destroy()
                self.pt_rows.remove(row)
                break
        self._regrid_pt()
        self._refresh_file_list()

    def _regrid_pt(self):
        for i, (var, lbl, ent, btn, rm) in enumerate(self.pt_rows):
            lbl.configure(text=f"   ↳ depois, o {i + 2}º vídeo em português")
            lbl.grid(row=i, column=0, sticky="w", pady=px(3))
            ent.grid(row=i, column=1, sticky="ew", padx=px(6))
            btn.grid(row=i, column=2)
            rm.grid(row=i, column=3, sticky="w", padx=(px(6), 0))
        self.pt_titulo.set(f"2. Vídeos em português ({len(self.pt_rows) + 1})" if self.pt_rows else "2. Vídeo em português")
        self._ajustar_lista()

    # a lista que rola
    def _altura_da_linha(self):
        return self.pt_lista.winfo_reqheight() / max(1, self.pt_lista.grid_size()[1])

    def _ajustar_lista(self, _=None):
        """Mostra as linhas que cabem em 1/6 da altura da janela (no mínimo 3); as outras aparecem com a rolagem."""
        n = len(self.pt_rows)
        if not n:
            self.pt_canvas.grid_remove()
            self.pt_barra.grid_remove()
            return
        linha = self._altura_da_linha()
        cabem = max(3, int(self.winfo_height() / 6 / linha))
        self.pt_canvas.configure(height=round(min(n, cabem) * linha), scrollregion=(0, 0, 1, round(n * linha)))
        self.pt_canvas.grid(row=2, column=0, columnspan=4, sticky="ew")
        if n > cabem:
            self.pt_barra.grid(row=2, column=3, sticky="nse")      # (à direita do ✕, onde sobra espaço)
        else:
            self.pt_barra.grid_remove()
            self.pt_canvas.yview_moveto(0)

    def _na_lista(self, *widgets):
        """A roda do mouse em cima deles rola a lista, e quem recebe o cursor pelo teclado aparece."""
        for w in widgets:
            w.bindtags(("ListaPt", *w.bindtags()))

    def _rolar_lista(self, pixels):
        self.pt_canvas.yview_scroll(-round(pixels), "units")
        return "break"

    def _mostrar_na_lista(self, w):
        if w.master is not self.pt_lista:
            return
        self.update_idletasks()                            # (uma linha recém-criada ainda não tem lugar)
        self._ajustar_lista()
        y, h, vista = w.winfo_y(), w.winfo_height(), self.pt_canvas.winfo_height()
        topo, tudo = self.pt_canvas.canvasy(0), self.pt_lista.winfo_reqheight()
        if y < topo or y + h > topo + vista:
            self.pt_canvas.yview_moveto((y if y < topo else y + h - vista) / tudo)

    def _pt_paths(self):
        """Vídeos em português, na ordem (linhas extras vazias são ignoradas)."""
        return [p for p in [self.path_b.get().strip()] + [r[0].get().strip() for r in self.pt_rows] if p]

    # --- legenda em português
    def _choose_leg(self):
        ps = filedialog.askopenfilenames(title="Escolher a legenda em português (vários vídeos = uma para cada)",
                                         filetypes=LEG_TYPES)
        if ps:
            self._set_legs(sorted(ps, key=natural_key))

    def _set_legs(self, ps):
        self.legs = list(ps)
        self.leg_txt.set(" + ".join(Path(p).name for p in ps) or SEM_LEG)
        if ps:
            self.btn_leg.grid(row=99, column=3, sticky="w", padx=(px(6), 0))
        else:
            self.btn_leg.grid_remove()

    # --- arrastar arquivos para a janela
    def _apareceu(self, _e):
        """Antes de aparecer, a janela ainda não existe para o Windows (e ele a cria logo depois deste aviso)."""
        self.unbind("<Map>")
        self.after(150, self._aceitar_arquivos)

    def _aceitar_arquivos(self):
        put = self.events.put                              # (no meio do arrastar, só avisa: quem age é o _poll)
        if arrastar.ligar(self, lambda ps: put(("soltou", ps)), lambda dentro: put(("passando", dentro)),
                          lambda: not self.editor.visivel):                    # (no Editor, arrastar é mexer na timeline)
            if self.status.get() == INICIO:
                self.status.set("Arraste os vídeos para esta janela, ou escolha nos botões, e clique em Comparar.")

    def _passando(self, dentro):
        if dentro and not self.editor.visivel:
            self.capa.place(relx=0, rely=0, relwidth=1, relheight=1)
            self.capa.lift()
        else:
            self.capa.place_forget()

    def _soltou(self, caminhos):
        self.status.set("Vendo qual vídeo é o original e qual é o português…")
        a, b = bool(self.path_a.get().strip()), bool(self._pt_paths())
        falta = "pt" if self.esperam or a and not b else "orig" if b and not a else None

        def work():
            try:
                self.events.put(("definidos", arrastar.ler(caminhos, falta), ""))
            except Exception as e:                         # noqa: BLE001 — mostra o erro no painel
                self.events.put(("definidos", None, str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _definidos(self, achado, erro):
        """Usa os vídeos arrastados: um original preenche os campos; vários vão para a fila."""
        if achado is None:
            self.status.set("Não consegui ler os vídeos: " + erro)
            messagebox.showerror("Não consegui ler os vídeos", erro)
            return
        orig, pt, legs = achado.originais, achado.portugueses, achado.legendas
        if legs and not (orig or pt):
            self._set_legs(legs)
            self.status.set(f"Legenda: {self.leg_txt.get()}." + ("" if self.path_a.get().strip() and self._pt_paths()
                                                                  else "  Agora arraste os vídeos."))
            return
        if not (orig or pt):
            self.status.set("Nenhum vídeo no que foi arrastado.")
            messagebox.showwarning("Nenhum vídeo", "Não achei vídeos no que você arrastou:\n\n"
                                   + "\n".join(Path(p).name for p in achado.fora))
            return
        if achado.duvida:
            todos = sorted(orig + pt, key=natural_key)
            orig = self._perguntar_originais(todos, orig)
            if orig is None:
                self.status.set("Arrastar cancelado: nada mudou.")
                return
            pt = [p for p in todos if p not in orig]
        nomes = lambda ps: " + ".join(Path(p).name for p in ps)                  # noqa: E731
        dos_campos = len(orig) > 1 and not pt and not self.path_a.get().strip()
        if dos_campos:                                     # os portugueses vieram antes: estão nos campos
            pt = self._pt_paths()
        elif not orig:                                     # os originais vieram antes
            orig = self.esperam
        self.esperam = [] if pt or len(orig) < 2 else orig
        if self.esperam:
            self._set_legs(self.legs + legs)
            self.status.set(f"{len(orig)} originais: {nomes(orig)}.  Agora arraste os vídeos em português deles.")
            return
        if len(orig) <= 1:
            if orig:
                self.path_a.set(orig[0])
            if pt:
                self._set_pts(pt)
            if legs or pt:                                 # (outro português: a legenda de antes não é dele)
                self._set_legs(legs)
            a, bs = self.path_a.get().strip(), self._pt_paths()
            self.status.set(f"Original: {nomes([a]) if a else 'falta escolher'}  ·  português: "
                            f"{nomes(bs) if bs else 'falta escolher'}" + (f"  ·  legenda: {nomes(legs)}" if legs else "")
                            + ("  —  confira e clique em Comparar." if a and bs else ""))
            return
        pares, sozinhos, como = arrastar.juntar(orig, pt)
        legs = legs + self.legs
        de_quem = legenda.repartir(orig, pt, legs) if legs else {}
        novos = sum(self._enfileirar(a, bs, legs=[x for v in (a, *bs) for x in de_quem.get(v, ())]) for a, bs in pares)
        perdidas = [x for x in legs if not any(x in v for v in de_quem.values())]
        self._set_legs([])
        if dos_campos:
            self._set_pts([])
        self._queue_refresh()
        jeito = {"número": "cada um com o português do mesmo número",
                 "ordem": "juntados pela ordem dos nomes, porque os números não combinam — confira",
                 "todos": "cada um com todos os vídeos em português, porque não dá para saber qual é de qual"}[como]
        sem_dono = f"Não sei de qual episódio é a legenda {nomes(perdidas)}: ficou de fora.  " if perdidas else ""
        self.status.set(f"{sem_dono}{novos} episódio(s) na fila, {jeito}. Clique em ▶ Comparar a fila."
                        if novos else "Esses episódios já estavam na fila.")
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
            "Marque o ORIGINAL (se forem vários episódios, marque todos os originais). "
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

    def _so_com_imagem(self, bs):
        """Os vídeos em português que têm imagem. Se algum não tem, diz quais e pergunta se segue sem eles
        (None = não seguir)."""
        def motivo(b):
            try:
                novela_sync.probe(b)
            except novela_sync.SemImagem as e:
                return e.motivo
            except Exception:                              # noqa: BLE001 — tem imagem; o resto quem diz é a comparação
                return None
        with ThreadPoolExecutor(6) as ex:
            ruins = {b: m for b, m in zip(bs, ex.map(motivo, bs)) if m}
        if not ruins:
            return bs
        n, partes = len(ruins), []
        for m in dict.fromkeys(ruins.values()):
            nomes = [Path(b).name for b in ruins if ruins[b] == m]
            partes.append(f"{m[0].upper()}{m[1:]}:\n" + "\n".join(nomes[:15])
                          + (f"\n… e mais {len(nomes) - 15}" if len(nomes) > 15 else ""))
        aviso = f"{n} vídeos em português não têm imagem." if n > 1 else "Um vídeo em português não tem imagem."
        partes.append("O download deve ter falhado: baixe de novo.")
        if n == len(bs):
            messagebox.showerror("Sem imagem", aviso, detail="\n\n".join(partes))
            return None
        segue = messagebox.askyesno("Sem imagem", f"{aviso} Comparar sem {'eles' if n > 1 else 'ele'}?",
                                    detail="\n\n".join(partes))
        return [b for b in bs if b not in ruins] if segue else None

    def _fps_conversion_decision(self, a, bs):
        info_a = novela_sync.probe(a)
        info_bs = [(path, novela_sync.probe(path)) for path in bs]
        target = info_a["fps"]
        differences = [(path, info["fps"], max(target, info["fps"]) / min(target, info["fps"]) - 1)
                       for path, info in info_bs
                       if max(target, info["fps"]) / min(target, info["fps"]) >= 1.20]
        if not differences:
            return False

        dlg = tk.Toplevel(self)
        dlg.title("Diferença grande de fps")
        dlg.transient(self)
        dlg.resizable(False, False)
        rows = "\n".join(f"• {Path(path).name}: {source_fps:.3f} fps "
                         f"({difference * 100:.1f}% diferente)"
                         for path, source_fps, difference in differences)
        ttk.Label(dlg, wraplength=px(560), justify="left", text=(
            f"O original tem {target:.3f} fps e o vídeo em português tem uma diferença grande:\n\n{rows}\n\n"
            "Quer gerar cópias em Matroska/H.264 de alta qualidade na cadência do original e usá-las na comparação e na "
            "montagem? As cópias ficam ao lado dos vídeos em português, são pequenas e usam CRF 18/veryfast. "
            "A conversão ajusta a cadência sem criar detalhe novo e preserva qualidade suficiente para a sincronização visual. "
            "Os arquivos originais não serão alterados."
        )).pack(padx=px(20), pady=(px(18), px(12)))

        choice = {"convert": None}
        buttons = ttk.Frame(dlg)
        buttons.pack(padx=px(16), pady=(0, px(14)))
        ttk.Button(buttons, text="Converter cópia", command=lambda: (choice.update(convert=True), dlg.destroy())
                   ).pack(side="left", padx=px(4))
        ttk.Button(buttons, text="Seguir sem converter", command=lambda: (choice.update(convert=False), dlg.destroy())
                   ).pack(side="left", padx=px(4))
        ttk.Button(buttons, text="Cancelar", command=dlg.destroy).pack(side="left", padx=px(4))
        dlg.protocol("WM_DELETE_WINDOW", dlg.destroy)
        dlg.grab_set()
        self.wait_window(dlg)
        return choice["convert"]

    def _start(self):
        a, bs = self.path_a.get().strip(), self._pt_paths()
        if not (Path(a).is_file() and bs and all(Path(b).is_file() for b in bs)):
            faltam = [b for b in bs if not Path(b).is_file()]
            messagebox.showwarning("Faltam vídeos", "Escolha o vídeo original e o vídeo em português."
                                   + (f"\n\nNão encontrei: {', '.join(faltam)}" if faltam else ""))
            return
        if len({str(Path(b).resolve()) for b in bs}) < len(bs):
            messagebox.showwarning("Vídeo repetido", "O mesmo vídeo em português foi escolhido mais de uma vez.")
            return
        try:
            interval = float(self.interval.get().replace(",", "."))
            assert interval > 0
        except Exception:
            messagebox.showwarning("Intervalo inválido", "Informe o intervalo em minutos (ex.: 5).")
            return
        bons = self._so_com_imagem(bs)
        if bons is None:
            return
        if bons != bs:                                     # os campos mostram só os que vão ser comparados
            bs = bons
            self._set_pts(bs)
        b = bs if len(bs) > 1 else bs[0]
        try:
            convert_fps = self._fps_conversion_decision(a, bs)
        except Exception as e:
            messagebox.showerror("Não consegui ler os vídeos", str(e))
            return
        if convert_fps is None:
            return
        self.tree.delete(*self.tree.get_children())
        self.log.delete(0, "end")
        self.problems.clear()
        self.report = None
        self.summary.set("")
        self.detail.set("")
        self.progress["value"] = 0
        self._refresh_file_list()
        self.cancel.clear()
        self.busy = True
        self.btn_run["state"] = self.btn_cache["state"] = self.btn_qrun["state"] = "disabled"
        self.btn_cancel["state"] = "normal"
        self.btn_save["state"] = "disabled"
        self.btn_editor["state"] = "disabled"
        self.engine = None
        legs = list(self.legs)

        def work():
            try:
                eng = Engine(a, b, interval,
                             on_progress=lambda f, m: self.events.put(("progress", f, m)),
                             on_checkpoint=lambda c: self.events.put(("checkpoint", c)),
                             on_problem=lambda p: self.events.put(("problem", p)),
                             cancel=self.cancel)
                eng.normalize_pt_fps = convert_fps
                self.engine = eng
                r = eng.run()
                r.legendas = legs
                if r.segments and not eng.rapida:          # a rápida já mede tudo no frame exato; a completa, só agora
                    eng.on_problem = lambda p: None
                    eng.measure_map(on_progress=lambda f, m: self.events.put(("progress", f, m)))
                self.events.put(("done", r))
            except Cancelled:
                if self.engine is not None:
                    self.engine.close()
                self.events.put(("cancelled",))
            except Exception as e:                       # mostra o erro no painel
                if self.engine is not None:
                    self.engine.close()
                self.events.put(("error", str(e)))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _cancel(self):
        self.cancel.set()
        self.status.set("Cancelando…")

    def _save(self):
        if not self.report:
            return
        p = filedialog.asksaveasfilename(title="Salvar relatório", defaultextension=".txt",
                                         initialfile="relatorio_comparacao.txt",
                                         filetypes=[("Texto", "*.txt")])
        if not p:
            return
        write_report(self.report, self.summary.get(), p)
        self._record_created_file(p, "Relatório da comparação")
        self._record_created_file(Path(p).with_suffix(".json"), "Relatório estruturado JSON")
        self.status.set(f"Relatório salvo em {p} (e .json ao lado)")

    # ------------------------------------------------------------- fila
    @staticmethod
    def _job_msg(j):
        if j["state"] == "erro":
            return "erro: " + j.get("err", "")
        return {"esperando": "cancelada: continua na fila" if j.get("cancelled") else "esperando", "comparando": "comparando…",
                "montando": "montando o episódio…"}.get(j["state"]) or j.get("done", "pronta")

    def _job(self, jid):
        return next((j for j in self.jobs if j["id"] == jid), None)

    def _queue_add(self):
        """Põe os vídeos escolhidos na fila e limpa os campos."""
        a, bs = self.path_a.get().strip(), self._pt_paths()
        if not (Path(a).is_file() and bs and all(Path(b).is_file() for b in bs)):
            faltam = [b for b in [a] + bs if b and not Path(b).is_file()]
            messagebox.showwarning("Faltam vídeos", "Escolha o vídeo original e o vídeo em português antes de pôr na fila."
                                   + (f"\n\nNão encontrei: {', '.join(faltam)}" if faltam else ""))
            return
        if len({str(Path(b).resolve()) for b in bs}) < len(bs):
            messagebox.showwarning("Vídeo repetido", "O mesmo vídeo em português foi escolhido mais de uma vez.")
            return
        if not self._enfileirar(a, bs, legs=self.legs):
            messagebox.showinfo("Já está na fila", "Essa comparação já está na fila.")
            return
        self.path_a.set("")
        self._set_pts([])
        self._set_legs([])
        self._queue_refresh()
        n = sum(j["state"] == "esperando" for j in self.jobs)
        self.status.set(f"Na fila: {n} esperando. Escolha os próximos vídeos e adicione, ou clique em ▶ Comparar a fila.")

    def _enfileirar(self, a, bs, legs=()):
        """Põe uma comparação na fila. legs: os arquivos de legenda dela. False se ela já estava lá."""
        key = (str(Path(a).resolve()), tuple(str(Path(b).resolve()) for b in bs))
        with self.qlock:
            if any(j["key"] == key and j["state"] != "erro" and j["legs"] == list(legs) for j in self.jobs):
                return False
            self._qid += 1
            self.jobs.append(dict(id=self._qid, key=key, a=a, bs=list(bs), legs=list(legs), state="esperando"))
        return True

    def _queue_refresh(self):
        if self.jobs and not self._qf_shown:
            self.qf.pack(fill="x", padx=px(10), pady=(0, px(4)), before=self.prog_frame)
            self._qf_shown = True
        elif not self.jobs and self._qf_shown:
            self.qf.pack_forget()
            self._qf_shown = False
        self.qtree.configure(height=max(4, min(8, len(self.jobs))))
        sel = set(self.qtree.selection())
        self.qtree.delete(*self.qtree.get_children())
        for n, j in enumerate(self.jobs, 1):
            self.qtree.insert("", "end", iid=str(j["id"]), tags=(j["state"],), values=(
                n, Path(j["a"]).name, " + ".join(Path(b).name for b in j["bs"]), self._job_msg(j)))
        keep = [i for i in sel if self.qtree.exists(i)]
        if keep:
            self.qtree.selection_set(keep)
        wait = sum(j["state"] == "esperando" for j in self.jobs)
        done = sum(j["state"] == "pronto" for j in self.jobs)
        self.qtitle.set(f"Fila: {wait} esperando" + (f" · {done} pronta(s)" if done else ""))
        self.btn_qrun["state"] = "normal" if wait and not (self.queue_running or self.busy) else "disabled"
        self.btn_qdel["state"] = self.btn_qclr["state"] = "normal" if self.jobs else "disabled"

    def _queue_remove(self):
        ids = {int(i) for i in self.qtree.selection()}
        if not ids:
            return
        with self.qlock:                                # (a que está rodando não sai)
            self.jobs = [j for j in self.jobs if j["id"] not in ids or j["state"] in ("comparando", "montando")]
        self._queue_refresh()

    def _queue_clear(self):
        pend = sum(j["state"] == "esperando" for j in self.jobs)
        if pend and not messagebox.askyesno("Limpar a fila",
                                            f"Tirar tudo da fila? ({pend} comparação(ões) ainda esperando.)"):
            return
        with self.qlock:
            self.jobs = [j for j in self.jobs if j["state"] in ("comparando", "montando")]
        self._queue_refresh()

    def _queue_run(self):
        if self.queue_running or self.busy:
            return
        with self.qlock:
            pending = [j for j in self.jobs if j["state"] == "esperando"]
            if not pending:
                return
        for job in pending:
            bons = self._so_com_imagem(job["bs"])
            if bons is None:
                self._queue_refresh()
                return
            job["bs"] = bons
            try:
                convert_fps = self._fps_conversion_decision(job["a"], job["bs"])
            except Exception as e:
                messagebox.showerror("Não consegui ler os vídeos", str(e))
                return
            if convert_fps is None:
                return
            job["fps_convert"] = convert_fps
        self._queue_refresh()
        self.queue_running = True
        self._qrun += 1
        self.cancel.clear()
        for b in (self.btn_run, self.btn_cache, self.btn_editor, self.btn_save, self.btn_qrun):
            b["state"] = "disabled"
        self.btn_cancel["state"] = "normal"
        threading.Thread(target=self._queue_work, args=(self._qrun,), daemon=True).start()

    def _queue_work(self, run):
        """Roda a fila, uma comparação por vez (o que entrar na fila enquanto ela
        roda também é feito). Erro numa não para as outras; Cancelar para tudo."""
        put = self.events.put
        while not self.cancel.is_set():
            with self.qlock:
                pend = [j for j in self.jobs if j["state"] == "esperando"]
                if not pend:
                    break
                job = pend[0]
                pos = sum(1 for j in self.jobs if j.get("run") == run) + 1
                job.update(state="comparando", run=run, tag=f"[fila {pos}/{pos + len(pend) - 1}] ")
                job.pop("cancelled", None)
                for j in self.jobs:
                    if j is not job:
                        j["engine"] = None              # só o motor da última fica na memória
            put(("qstart", job["id"]))
            try:
                r, eng, res = run_job(job, put, self.cancel)
                n = len(r.problems)
                pts = f"{n} ponto(s) que não batem" if n else "batem do início ao fim"
                converted = (f" · {len(r.fps_conversions)} cópia(s) H.264 CRF 18"
                             if r.fps_conversions else "")
                if res:
                    vazios = len(res[1].buracos())
                    done = (f"pronta ✓ — {pts}{converted} · no Editor: {res[1].nome}"
                            + (f", com {vazios} lugar{'es' if vazios > 1 else ''} sem som" if vazios else ""))
                else:
                    done = f"nada bate: não há o que montar{converted} (o relatório foi salvo)"
                job.update(report=r, engine=eng, result=res, done=done, state="pronto")
                put(("qdone", job["id"]))
            except Cancelled:
                self._soltar_motor(job)
                job.update(state="esperando", cancelled=True, run=None)
                put(("qstate", job["id"]))
                break
            except Exception as e:                       # noqa: BLE001 — segue para a próxima
                self._soltar_motor(job)
                job.update(state="erro", err=str(e))
                put(("qstate", job["id"]))
        put(("qend", run))

    @staticmethod
    def _soltar_motor(job):
        """Fecha o motor de uma comparação que parou no meio; ele pode nem ter sido criado."""
        eng, job["engine"] = job.get("engine"), None
        if eng is not None:
            eng.close()

    def _queue_open(self, _e=None):
        """Dois cliques numa pronta: o resultado aparece no painel, e o episódio montado abre no Editor."""
        if self.queue_running or self.busy:
            return
        sel = self.qtree.selection()
        j = self._job(int(sel[0])) if sel else None
        if not j or not j.get("report"):
            return
        self.engine = j.get("engine")
        self._finish(j["report"])
        self.status.set(f"Resultado da fila: {Path(j['a']).name} — {j.get('done', '')}")
        if j.get("result"):
            arq = j["result"][0]
            if arq.exists():                             # (se ela saiu da lista, o Editor monta de novo)
                self.editor.abrir_guardada(arq)
            self._abrir_no_editor()

    def _abrir_no_editor(self):
        self.tabs.select(self.editor)

    def _queue_finished(self, run):
        ok = [j for j in self.jobs if j.get("run") == run and j["state"] == "pronto"]
        bad = [j for j in self.jobs if j.get("run") == run and j["state"] == "erro"]
        parou = self.cancel.is_set()
        if not ok and not bad:
            self.status.set("Fila parada (Cancelar): o que faltou continua nela." if parou else "Fila: nada para comparar.")
            return
        lines = [f"{len(ok)} comparação(ões) pronta(s)" + (f", {len(bad)} com erro" if bad else "")
                 + (" — a fila foi parada (Cancelar); o que faltou continua nela" if parou else "") + "."]
        lines += [f"✓ {Path(j['a']).name}: {j['done']}" for j in ok]
        lines += [f"✗ {Path(j['a']).name}: {j['err']}" for j in bad]
        self.status.set(lines[0])
        messagebox.showinfo("Fila concluída", "\n".join(lines) + (
            "\n\nOs episódios montados estão na aba Editor, na lista de timelines. O relatório de cada um está na pasta do vídeo "
            "original dele." if any(j.get("result") for j in ok) else ""))

    # ------------------------------------------------------------ events
    def _tcb(self, t):
        """Tempo do português para mostrar: com vários vídeos, diz qual."""
        if self.report is not None:
            return self.report.tcb(t)
        B = getattr(getattr(self, "engine", None), "B", None)
        return B.tc(t) if B is not None else tc(t)

    def _real_b(self, b0, b1):
        """Segundos de português de verdade em [b0, b1] (sem o vazio entre dois vídeos)."""
        if self.report is not None:
            ps = self.report.pt_parts()
        else:
            B = getattr(getattr(self, "engine", None), "B", None)
            ps = B.parts if B is not None else []
        if len(ps) <= 1:
            return b1 - b0
        return sum(max(0.0, min(b1, p["start"] + p["dur"]) - max(b0, p["start"])) for p in ps)

    def _cp_text(self, c):
        mark = "✓ bate    " if c.ok else "✗ não bate"
        b = self._tcb(c.t_b) if c.t_b is not None else "      —     "
        q = f"nota {c.score:.2f}" if c.score is not None else ""
        return f"{mark}  original {tc(c.t_a)}  ↔  português {b}   {q}  {c.note}"

    @staticmethod
    def _map_rows(r):
        """Linhas do mapa: cada trecho do original, em ordem, com a posição no
        português (✓) ou o motivo de não ter par (✗), e as observações."""
        rows = []
        tc_b = r.tcb
        segs = sorted(r.segments, key=lambda s: s["a0"])

        def gap(a0, a1):
            if any(x < a0 + 0.05 and y > a1 - 0.05 for x, y in r.black_spans):
                rows.append((f"·  original {tc(a0)} → {tc(a1)}   tela preta (não falta nada no português)", "#6b7280"))
                return
            kinds = [p.kind for p in r.problems if p.a_start < a1 - 0.05 and p.a_end > a0 + 0.05]
            why = f"   ({kinds[0]})" if kinds else ""
            rows.append((f"✗  original {tc(a0)} → {tc(a1)}   não existe no português{why}", "#c0392b"))
        cur = 0.0
        for s in segs:
            if s["a0"] - cur > 0.3:
                gap(cur, s["a0"])
            b0, b1 = s["v"] * s["a0"] + s["c"], s["v"] * s["a1"] + s["c"]
            weak = s.get("weak")
            rows.append((f"✓  original {tc(s['a0'])} → {tc(s['a1'])}   =   português {tc_b(b0)} → {tc_b(b1)}"
                         + ("   (bate em parte: letreiros diferentes)" if weak else ""),
                         "#0e7490" if weak else "#1a7f37"))
            cur = max(cur, s["a1"])
        if r.dur_a - cur > 0.3:
            gap(cur, r.dur_a)
        for c in r.checkpoints:
            if c.note and not c.note.startswith(("não bate", "tela preta")):
                troca = c.note.startswith("aqui o original passa")
                rows.append((f"{'↪' if troca else '·'}  {tc(c.t_a)}   {c.note}", "#7c3aed" if troca else "#2563eb"))
        return rows

    def _add_problem(self, p):
        self.problems.append(p)
        self.problems.sort(key=lambda x: x.a_start)
        self.tree.delete(*self.tree.get_children())
        for n, pr in enumerate(self.problems, 1):
            da, db = pr.a_end - pr.a_start, pr.b_end - pr.b_start
            jump = pr.kind in ("Fora de ordem", "Montagem / fora de ordem")
            if jump:
                dur = f"{da:.1f} s" if da >= 0.3 else "pulo"
                pt = f"pula de {self._tcb(pr.b_start)} p/ {self._tcb(pr.b_end)}"
            else:
                db = self._real_b(pr.b_start, pr.b_end)          # (o vazio entre vídeos não conta)
                dur = f"{(db if pr.kind.startswith('Trecho extra') else max(da, db)):.1f} s"
                pt = f"{self._tcb(pr.b_start)} → {self._tcb(pr.b_end)}"
            self.tree.insert("", "end", iid=str(n - 1), values=(n, pr.kind, tc(pr.a_start), tc(pr.a_end), pt, dur))

    def _poll(self):
        try:
            while True:
                ev = self.events.get_nowait()
                kind = ev[0]
                if kind == "progress":
                    _, f, m = ev
                    if f is not None:
                        self.progress["value"] = f * 1000
                    self.status.set(m)
                elif kind == "checkpoint":
                    c = ev[1]
                    preta = c.note.startswith("tela preta")    # um buraco que está certo: nem verde nem vermelho
                    self.log.insert("end", f"·            original {tc(c.t_a)}      {c.note}" if preta else self._cp_text(c))
                    self.log.itemconfig("end", foreground="#6b7280" if preta else "#1a7f37" if c.ok else "#c0392b")
                    self.log.see("end")
                elif kind == "problem":
                    self._add_problem(ev[1])
                elif kind == "done":
                    self._finish(ev[1])
                elif kind == "cancelled":
                    self.status.set("Cancelado.")
                    self._idle()
                elif kind == "error":
                    self.status.set("Erro: " + ev[1])
                    messagebox.showerror("Erro", ev[1])
                    self._idle()
                elif kind == "preview":
                    self._show_preview(*ev[1:])
                # --- arrastar
                elif kind == "passando":
                    self._passando(ev[1])
                elif kind == "soltou":
                    self._soltou(ev[1])
                elif kind == "definidos":
                    self._definidos(*ev[1:])
                # --- fila
                elif kind == "qstart":
                    self.tree.delete(*self.tree.get_children())
                    self.log.delete(0, "end")
                    self.problems.clear()
                    self.report = None
                    self.summary.set("")
                    self.detail.set("")
                    self.progress["value"] = 0
                    self._queue_refresh()
                elif kind == "qengine":
                    self.engine = ev[2]
                elif kind == "qcompared":
                    self._finish(ev[2])
                    self._queue_refresh()
                elif kind in ("qstate", "qdone"):
                    j = self._job(ev[1])
                    if kind == "qdone" and j:
                        report_path = Path(j["a"]).parent / (export_name(j["report"]) + "_relatorio.txt")
                        self.editor.pool.refazer()
                        self._record_created_file(report_path, "Relatório da comparação")
                        self._record_created_file(report_path.with_suffix(".json"),
                                                  "Relatório estruturado JSON")
                    self._queue_refresh()
                elif kind == "qend":
                    self.queue_running = False
                    self._idle()
                    if self.report is not None:
                        self.btn_save["state"] = "normal"
                        self.btn_editor["state"] = "normal" if self.report.segments else "disabled"
                    self._queue_finished(ev[1])
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _idle(self):
        if self.queue_running:                          # a fila segue: botões continuam travados
            return
        self.busy = False
        self.btn_run["state"] = self.btn_cache["state"] = "normal"
        self.btn_cancel["state"] = "disabled"
        self._queue_refresh()

    # --- cache: só é apagado quando você aperta o botão e confirma
    def _ask_clear_cache(self):
        n, size = novela_sync.cache_usage()
        if n == 0:
            messagebox.showinfo("Apagar cache", "O cache já está vazio.")
            return
        dlg = tk.Toplevel(self)
        self._cache_dlg = dlg
        dlg.title("Apagar cache")
        dlg.transient(self)
        dlg.resizable(False, False)
        ttk.Label(dlg, wraplength=px(460), justify="left", text=(
            "O cache guarda as miniaturas de cada vídeo já lido, para a próxima comparação do mesmo "
            f"vídeo ser rápida. Agora: {n} arquivo{'s' if n > 1 else ''}, {_tamanho(size)}.\n\n"
            "Apagando, cada vídeo é lido do zero na próxima comparação (demora mais um pouco). "
            "Vídeos, timelines e relatórios não são tocados.")).pack(padx=px(20), pady=(px(18), px(14)))
        row = ttk.Frame(dlg)
        row.pack(fill="x", padx=px(20), pady=(0, px(16)))
        pode = bool(self.path_a.get().strip() and self._pt_paths())

        def go(rerun):
            dlg.destroy()
            self._clear_cache(rerun)
        cancel = ttk.Button(row, text="Cancelar", command=dlg.destroy)
        cancel.pack(side="right")
        ttk.Button(row, text="Só apagar", command=lambda: go(False)).pack(side="right", padx=px(6))
        ttk.Button(row, text="Apagar e comparar de novo", command=lambda: go(True),
                   state="normal" if pode else "disabled").pack(side="right")
        dlg.bind("<Escape>", lambda e: dlg.destroy())
        dlg.grab_set()
        cancel.focus_set()
        self.wait_window(dlg)

    def _clear_cache(self, rerun=False):
        n, size = novela_sync.clear_cache()
        self.status.set(f"Cache apagado: {n} arquivo{'s' if n != 1 else ''}, {_tamanho(size)} liberados."
                        + (" Comparando de novo, lendo os vídeos do zero…" if rerun else ""))
        if rerun:
            self._start()

    def _finish(self, r):
        self.report = r
        self.problems = []
        for p in r.problems:
            self._add_problem(p)
        rows = self._map_rows(r)
        self.log.delete(0, "end")
        for txt, color in rows:
            self.log.insert("end", txt)
            self.log.itemconfig("end", foreground=color)
        text, ok = summary_for(r)
        self.summary.set(text)
        self.summary_lbl.configure(fg="#1a7f37" if ok else "#c0392b")
        if r.problems:
            self.tree.selection_set("0")
        self.status.set(f"Concluído em {r.elapsed:.1f} s.   Enquadramento: {r.geometry}.")
        self.progress["value"] = 1000
        self._refresh_file_list()
        if not self.queue_running:
            self.btn_save["state"] = "normal"
            self.btn_editor["state"] = "normal" if r.segments else "disabled"
        self._idle()

    def _on_select(self, _):
        sel = self.tree.selection()
        if not sel:
            return
        p = self.problems[int(sel[0])]
        self.detail.set(f"{p.kind}: {p.desc}.")
        r = self.report
        a = r.a if r is not None else self.path_a.get()

        def where(tb):                                       # (arquivo do português, tempo nele)
            return r.locate_b(tb) if r is not None else (self.path_b.get(), tb)

        def load():
            out = {}
            for key, pt in (("ok", p.preview_ok), ("bad", p.preview_bad)):
                if pt:
                    pb, lb = where(pt[1])
                    out[key] = (preview_frames(a, pb, pt[0], lb, PREV), pt)
            self.events.put(("preview", out))
        threading.Thread(target=load, daemon=True).start()

    def _show_preview(self, out):
        self._photos = []
        for key in ("ok", "bad"):
            if key not in out:
                continue
            (fa, fb), (ta, tb) = out[key]
            for col, (arr, t, who) in enumerate(((fa, ta, "Original"), (fb, tb, "Português"))):
                ph = ImageTk.PhotoImage(Image.fromarray(arr))
                self._photos.append(ph)
                img, cap = self.prev_labels[(key, col)]
                img.configure(image=ph, width=PREV[0], height=PREV[1])
                cap.configure(text=f"{who}  {tc(t) if col == 0 else self._tcb(t)}")


def main():
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    if not args and not sistema.so_uma():    # já está aberto: a janela dele veio para a frente
        return
    app = App()
    if len(args) >= 2:                       # python app.py original.mp4 portugues.mp4 [portugues2.mp4 ...] [--run]
        app.path_a.set(args[0])
        app._set_pts(args[1:])
        if "--run" in sys.argv:
            app.after(300, app._start)
    app.mainloop()


if __name__ == "__main__":
    main()
