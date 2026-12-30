"""
arrastar — soltar vídeos na janela do programa, e descobrir sozinho qual é
o original, qual é o português e, com vários episódios, qual vai com qual.

ligar(janela, soltou, passando, aceita): a janela passa a aceitar arquivos. O Tk não traz isso
pronto: o "destino" do arrastar é criado direto no Windows (OLE), sem instalar nada. Se algo
falhar, retorna False e o programa segue com os botões.

ler(caminhos, falta) -> Achado: o idioma do áudio diz quem é quem (o nome e a
qualidade enganam: "03.mkv" é o português numa novela e o original em outra). Quem
não tem idioma marcado é definido por eliminação; sem certeza, duvida=True e o
painel pergunta.

juntar(originais, portugueses): os pares, pelo número do episódio no nome.
"""
from __future__ import annotations

import json
import re
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from sistema import subprocess

EXTENSOES = (".mp4", ".mkv", ".mov", ".avi", ".ts", ".m4v", ".wmv", ".mpg", ".mpeg", ".webm")
LEGENDAS = (".srt", ".ass", ".ssa", ".vtt")
PORTUGUES = {"por", "pt", "ptb", "pob", "ptbr"}
INGLES = {"eng", "en"}                                     # é o que a edição e o YouTube gravam em qualquer vídeo
SEM_IDIOMA = {"", "und", "mul", "mis", "zxx"} | INGLES
NOME_PT = re.compile(r"(?<![a-zà-ú])(dublad[oa]s?|dublagem|dub|pt[-_. ]?br|portugu[eê]se?)(?![a-zà-ú])", re.I)
NOME_ORIG = re.compile(r"[¡¿]|(?<![a-zà-ú])(spa|esp|espa[nñ]ol|castellano|original)(?![a-zà-ú])", re.I)
# o fim do nome das cópias que o programa faz ao lado dos vídeos
COPIA = re.compile(r"( \(som convertido( \d+)?\)|_fps\d+\.\d{3}_[0-9a-f]{12})(\..*part)?$")


def ordem(path):
    """Ordem "humana" dos nomes: 9.mkv antes de 10.mkv."""
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", Path(path).name)]


# ------------------------------------------------------------- quem é quem
@dataclass
class Achado:
    originais: list = field(default_factory=list)
    portugueses: list = field(default_factory=list)
    duvida: bool = False                                   # os originais são só um palpite
    fora: list = field(default_factory=list)               # o que foi solto e não é vídeo nem legenda
    legendas: list = field(default_factory=list)


def videos(caminhos):
    """(vídeos em ordem de nome, o que não é vídeo). Uma pasta vale pelos vídeos dentro dela, menos as cópias
    que o programa fez deles."""
    dentro, fora = {}, []
    for c in caminhos:
        p = Path(c)
        itens = [x for x in p.iterdir() if not x.name.startswith(".")] if p.is_dir() else [p]
        achou = [x for x in itens if x.suffix.lower() in EXTENSOES and x.is_file()]
        for x in achou:
            dentro.setdefault(str(x.resolve()), str(x))
        if not achou and not legendas([p]):
            fora.append(str(p))
    vieram = {(Path(n).parent, Path(n).stem) for n in dentro.values()}
    copia = lambda n: (Path(n).parent, COPIA.sub("", Path(n).stem)) in vieram and COPIA.search(Path(n).stem)   # noqa: E731
    return sorted((n for n in dentro.values() if not copia(n)), key=ordem), fora


def legendas(caminhos):
    """Os arquivos de legenda no que foi solto (ou dentro da pasta solta), menos os que o programa fez."""
    itens = [x for c in caminhos for x in (Path(c).iterdir() if Path(c).is_dir() else [Path(c)])]
    return sorted((str(x) for x in itens if x.suffix.lower() in LEGENDAS and not x.name.startswith(".")
                   and not re.search(r" \(legenda (forçada )?sincronizada\)\.srt$", x.name)), key=ordem)


def idiomas(path):
    """Os idiomas marcados nas faixas de áudio, e os títulos delas."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                          "stream_tags=language,title", "-of", "json", str(path)], capture_output=True, text=True).stdout
    tags = [s.get("tags", {}) for s in json.loads(out or "{}").get("streams", [])]
    return ([re.split(r"[-_]", t.get("language", "").lower())[0] for t in tags], [t.get("title", "") for t in tags])


def papel(path, faixas=((), ())):
    """"pt", "orig" ou None (não dá para saber só por este arquivo)."""
    langs, titulos = set(faixas[0]) - SEM_IDIOMA, " ".join(faixas[1])
    if langs & PORTUGUES or NOME_PT.search(titulos):       # (com as duas dublagens, é o português)
        return "pt"
    if langs:
        return "orig"
    nome = Path(path).stem
    pt, orig = bool(NOME_PT.search(nome)), bool(NOME_ORIG.search(nome))
    return None if pt == orig else "pt" if pt else "orig"


def _familia(path, faixas):
    """Vídeos da mesma origem: mesmo formato, mesma marca de idioma e o mesmo nome fora os números."""
    p = Path(path)
    return p.suffix.lower(), tuple(faixas[0]), re.sub(r"[\d\W_]+", " ", p.stem.lower()).strip()


def definir(paths, faixas, falta=None):
    """Achado para os vídeos paths; faixas = {vídeo: idiomas(vídeo)}. falta: a metade que ainda não
    chegou ao painel ("orig" ou "pt"), para quando os originais e os portugueses vêm em duas vezes."""
    def resto(ps, **k):
        return Achado(ps, [p for p in paths if p not in ps], **k)
    quem = {p: papel(p, faixas[p]) for p in paths}
    orig, pt, sem = ([p for p in paths if quem[p] == x] for x in ("orig", "pt", None))
    if orig or not sem:                                    # os originais são estes: o que sobrar é o português
        return resto(orig)
    # "inglês" no meio de vídeos sem marca é o original que passou por uma edição (o português vem direto do download)
    ingles = [p for p in sem if set(faixas[p][0]) & INGLES]
    if 0 < len(ingles) <= len(paths) - len(ingles):
        return resto(ingles)
    if falta == "pt":
        return resto([])
    if falta == "orig" and not pt or pt and len(sem) == 1:
        return resto(sem)
    grupos = {}
    for p in sem:
        grupos.setdefault(_familia(p, faixas[p]), []).append(p)
    if len(grupos) > 1:                                    # palpite: em geral é um original para vários em português
        return resto(min(grupos.values(), key=len), duvida=True)
    return resto(sem[:1] if not pt else sem if len(sem) <= len(pt) else [], duvida=True)


def ler(caminhos, falta=None):
    vs, fora = videos(caminhos)
    with ThreadPoolExecutor(6) as ex:
        faixas = dict(zip(vs, ex.map(idiomas, vs)))
    a = definir(vs, faixas, falta)
    a.fora, a.legendas = fora, legendas(caminhos)
    return a


# ------------------------------------------------------------- quem vai com quem
def _colunas(paths):
    """Os números dos nomes, por posição: ["cdu 01 v2", "cdu 02 v2"] -> [[1, 2], [2, 2]]."""
    return [list(c) for c in zip(*([int(x) for x in re.findall(r"\d+", Path(p).stem)] for p in paths))]


def juntar(originais, portugueses):
    """([(original, [português, ...]), ...], originais que ficaram sem português, como).
    como: "número" (o do episódio, igual nos dois nomes), "ordem" (os nomes não combinam, mas a
    quantidade sim) ou "todos" (não dá para saber: cada original com todos, e a comparação acha)."""
    orig, pt = sorted(originais, key=ordem), sorted(portugueses, key=ordem)
    if not orig or not pt:
        return [], orig, ""
    if len(orig) == 1:
        return [(orig[0], pt)], [], "todos"
    co = [c for c in _colunas(orig) if len(set(c)) == len(c)]
    cp = _colunas(pt)
    iguais = [(a, b) for a in co for b in cp if set(a) == set(b)]
    menos = [(a, b) for a in co for b in cp if set(b) < set(a) and len(set(b)) == len(b) > 1]
    for a, b in iguais + menos:
        pares = [(o, [p for p, y in zip(pt, b) if y == x]) for o, x in zip(orig, a)]
        return [(o, ps) for o, ps in pares if ps], [o for o, ps in pares if not ps], "número"
    if len(orig) == len(pt):
        return [(o, [p]) for o, p in zip(orig, pt)], [], "ordem"
    return [(o, pt) for o in orig], [], "todos"


# ------------------------------------------------------------- a janela
_vivos = []                                                # o que o Windows usa sem dizer ao Python (não pode sumir)


def ligar(janela, soltou, passando=lambda dentro: None, aceita=lambda: True):
    """Faz a janela do Tk aceitar arquivos. soltou([caminhos]) e passando(True/False) são chamados no meio do arrastar:
    só devem anotar o aviso (o painel usa a fila de eventos dele). aceita() diz se a janela os quer naquela hora."""
    try:
        return _ligar(janela, soltou, passando, aceita)
    except Exception:                                      # noqa: BLE001 — é um conforto: sem ele, os botões
        traceback.print_exc()
        return False


def _ligar(janela, soltou, passando, aceita):
    """Cria um IDropTarget: na memória, é o endereço de uma tabela com o endereço de sete funções."""
    import ctypes
    from ctypes import POINTER, byref, c_int64, c_long, c_void_p as P
    from ctypes.wintypes import DWORD, HWND, UINT
    ole32, shell32 = ctypes.WinDLL("ole32"), ctypes.WinDLL("shell32")
    FUNCAO, EFEITO = ctypes.WINFUNCTYPE, POINTER(DWORD)

    class Formato(ctypes.Structure):                       # FORMATETC
        _fields_ = [("qual", ctypes.c_ushort), ("ptd", P), ("aspecto", DWORD), ("indice", c_long), ("meio", DWORD)]

    class Meio(ctypes.Structure):                          # STGMEDIUM
        _fields_ = [("tipo", DWORD), ("dado", P), ("dono", P)]
    lista = Formato(15, None, 1, -1, 1)                    # CF_HDROP: uma lista de arquivos, na memória
    pergunta, conta = shell32.DragQueryFileW, 0xFFFFFFFF
    pergunta.argtypes, pergunta.restype = [P, UINT, P, UINT], UINT
    ole32.ReleaseStgMedium.argtypes, ole32.ReleaseStgMedium.restype = [POINTER(Meio)], None
    ole32.RegisterDragDrop.argtypes = [HWND, P]

    def manda(dados, n, *args):
        """Chama a função n da tabela deste IDataObject."""
        tabela = ctypes.cast(dados, POINTER(POINTER(P)))[0]
        return FUNCAO(c_long, P, *(P for _ in args))(tabela[n])(dados, *(ctypes.cast(a, P) for a in args))

    def arquivos(dados):
        m = Meio()
        if manda(dados, 3, byref(lista), byref(m)):        # GetData
            return []
        try:
            nomes = []
            for k in range(pergunta(m.dado, conta, None, 0)):
                b = ctypes.create_unicode_buffer(pergunta(m.dado, k, None, 0) + 1)
                pergunta(m.dado, k, b, len(b))
                nomes.append(b.value)
            return nomes
        finally:
            ole32.ReleaseStgMedium(byref(m))
    quer = [False]                                         # este arrastar interessa?

    def quem_e(eu, qual, volta):                           # QueryInterface: IUnknown ou IDropTarget
        sim = ctypes.string_at(qual, 16) in (bytes.fromhex("0000000000000000c000000000000046"),
                                             bytes.fromhex("2201000000000000c000000000000046"))
        volta[0] = eu if sim else None
        return 0 if sim else -2147467262

    def seguro(f):
        def g(*a):
            try:
                return f(*a) or 0
            except Exception:                              # noqa: BLE001 — daqui não pode subir para o Windows
                traceback.print_exc()
                return 0
        return g

    def entrou(_eu, dados, _teclas, _onde, efeito):
        quer[0] = bool(aceita()) and not manda(dados, 5, byref(lista))            # QueryGetData
        efeito[0] = 1 if quer[0] else 0                    # DROPEFFECT_COPY: o cursor mostra o "+"
        if quer[0]:
            passando(True)

    def segue(_eu, _teclas, _onde, efeito):
        efeito[0] = 1 if quer[0] else 0

    def saiu(_eu):
        passando(False)

    def largou(_eu, dados, _teclas, _onde, efeito):
        passando(False)
        caminhos = arquivos(dados) if quer[0] else []
        efeito[0] = 1 if caminhos else 0
        if caminhos:
            soltou(caminhos)
    funcoes = [FUNCAO(c_long, P, P, POINTER(P))(quem_e), FUNCAO(c_long, P)(lambda eu: 1), FUNCAO(c_long, P)(lambda eu: 1),
               FUNCAO(c_long, P, P, DWORD, c_int64, EFEITO)(seguro(entrou)), FUNCAO(c_long, P, DWORD, c_int64, EFEITO)(seguro(segue)),
               FUNCAO(c_long, P)(seguro(saiu)), FUNCAO(c_long, P, P, DWORD, c_int64, EFEITO)(seguro(largou))]
    tabela = (P * 7)(*(ctypes.cast(f, P) for f in funcoes))
    alvo = (P * 1)(ctypes.addressof(tabela))
    janela.update_idletasks()
    ole32.OleInitialize(None)
    if ole32.RegisterDragDrop(int(janela.wm_frame(), 16), ctypes.addressof(alvo)):
        return False
    _vivos.append((funcoes, tabela, alvo))
    return True
