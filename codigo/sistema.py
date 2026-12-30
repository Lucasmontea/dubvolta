"""
sistema — tudo o que é do Windows, num lugar só: o resto do programa não precisa saber onde está.

  subprocess          como o do Python, para o ffmpeg que vem na pasta do programa: sem abrir janela preta, e em UTF-8
  pread, preadv,      ler e gravar num ponto do arquivo, seja qual for a posição dele (várias leituras usam o mesmo arquivo)
  pwrite
  trancar, esparso,   o arquivo de frames do cache: de uma janela só, sem gastar disco com as partes vazias
  ocupa, trocar,
  apagar
  identidade, achar   um HD externo que voltou com outra letra continua sendo o mesmo
  sem_pressa          a thread das miniaturas trabalha com o que sobra do processador
  ESCALA, px          a janela na resolução da tela, com os tamanhos na escala do Windows (100%, 125%, 150%...)
  letra, rolar        as letras e a roda do mouse, do jeito do Windows (as telas são as mesmas da versão de Mac)
  mostrar             abre a pasta com o arquivo selecionado
  mkvmerge e outras   onde o MKVToolNix está, se está aberto, e como pôr os arquivos nele
  registrar           o que der errado fica escrito em registro.txt
  so_uma              o programa já aberto vem para a frente, em vez de abrir outra janela
"""
from __future__ import annotations

import ctypes
import faulthandler
import msvcrt
import os
import platform
import shutil
import subprocess as _sub
import sys
import threading
import time
from ctypes import wintypes as w
from pathlib import Path

NOME = "DubVolta"
VERSAO = "1.1 (Windows)"
PASTAS = "Explorador de Arquivos"                               # quem mostra as pastas
MENU = ("<Button-3>",)                                         # os cliques que abrem um menu
MAO = "hand2"                                                  # o ponteiro em cima do que se clica
VARIAS = 0x4                                                   # a tecla que escolhe mais de uma linha (Ctrl), no estado de um clique
TITULO = NOME                                                  # o da janela
PASTA = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))        # onde está o programa
DADOS = Path(os.environ.get("DUBVOLTA_DADOS") or
             Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / NOME)
CACHE, MONTAGENS, REGISTRO = DADOS / "cache", DADOS / "montagens", DADOS / "registro.txt"

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
u32 = ctypes.WinDLL("user32", use_last_error=True)
k32.SetErrorMode(1)                                            # (um disco vazio dá erro aqui, e não um aviso do Windows)


class _Lugar(ctypes.Structure):
    """OVERLAPPED: em que ponto do arquivo ler ou gravar."""
    _fields_ = [("a", ctypes.c_size_t), ("b", ctypes.c_size_t), ("baixo", w.DWORD), ("alto", w.DWORD), ("evento", w.HANDLE)]


for _nome, _volta, *_args in (
        ("ReadFile", w.BOOL, w.HANDLE, w.LPVOID, w.DWORD, w.LPDWORD, ctypes.POINTER(_Lugar)),
        ("WriteFile", w.BOOL, w.HANDLE, w.LPVOID, w.DWORD, w.LPDWORD, ctypes.POINTER(_Lugar)),
        ("LockFileEx", w.BOOL, w.HANDLE, w.DWORD, w.DWORD, w.DWORD, w.DWORD, ctypes.POINTER(_Lugar)),
        ("DeviceIoControl", w.BOOL, w.HANDLE, w.DWORD, w.LPVOID, w.DWORD, w.LPVOID, w.DWORD, w.LPDWORD, w.LPVOID),
        ("GetCompressedFileSizeW", w.DWORD, w.LPCWSTR, w.LPDWORD),
        ("GetCurrentThread", w.HANDLE), ("SetThreadPriority", w.BOOL, w.HANDLE, ctypes.c_int),
        ("OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD), ("CloseHandle", w.BOOL, w.HANDLE),
        ("CreateToolhelp32Snapshot", w.HANDLE, w.DWORD, w.DWORD),
        ("QueryFullProcessImageNameW", w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, w.LPDWORD),
        ("CreateMutexW", w.HANDLE, w.LPVOID, w.BOOL, w.LPCWSTR)):
    _f = getattr(k32, _nome)
    _f.restype, _f.argtypes = _volta, _args


# ------------------------------------------------------------ ffmpeg
def _programa(nome):
    """O que veio com o programa; senão o do PATH; senão só o nome."""
    f = PASTA / "ffmpeg" / f"{nome}.exe"
    return str(f) if f.is_file() else shutil.which(nome) or nome


FFMPEG = {n: _programa(n) for n in ("ffmpeg", "ffprobe")}


def falta_ffmpeg() -> list:
    """Os programas do ffmpeg que não estão nem na pasta do programa nem no PATH."""
    return [n for n, f in FFMPEG.items() if f == n]


class _Processos:
    """O módulo subprocess, como o programa o usa."""
    PIPE, DEVNULL = _sub.PIPE, _sub.DEVNULL
    CalledProcessError, TimeoutExpired = _sub.CalledProcessError, _sub.TimeoutExpired

    @staticmethod
    def _jeito(cmd, k):
        if not isinstance(cmd, str):
            cmd = [str(x) for x in cmd]
            cmd[0] = FFMPEG.get(cmd[0], cmd[0])
        k.setdefault("creationflags", _sub.CREATE_NO_WINDOW)
        if k.get("text"):
            k.setdefault("encoding", "utf-8")
            k.setdefault("errors", "replace")
        return cmd, k

    def run(self, cmd, **k):
        cmd, k = self._jeito(cmd, k)
        if "input" not in k:
            k.setdefault("stdin", _sub.DEVNULL)                # (um programa sem console não tem entrada para emprestar)
        return _sub.run(cmd, **k)

    def Popen(self, cmd, **k):
        cmd, k = self._jeito(cmd, k)
        k.setdefault("stdin", _sub.DEVNULL)
        return _sub.Popen(cmd, **k)


subprocess = _Processos()


# ------------------------------------------------------------ arquivos
def _erro():
    return ctypes.WinError(ctypes.get_last_error())


def _em(pos):
    return _Lugar(baixo=pos & 0xFFFFFFFF, alto=pos >> 32)


def preadv(fd, partes, pos):
    """Enche os pedaços de memória com o que há no arquivo a partir de pos. Retorna quantos bytes vieram."""
    h, total = msvcrt.get_osfhandle(fd), 0
    for mv in partes:
        mv = memoryview(mv).cast("B")
        veio, em = w.DWORD(), _em(pos + total)
        if not len(mv):
            continue
        n = min(len(mv), 1 << 30)
        if not k32.ReadFile(h, (ctypes.c_char * n).from_buffer(mv), n, ctypes.byref(veio), ctypes.byref(em)):
            if ctypes.get_last_error() != 38:                  # (38: o arquivo acaba antes dali)
                raise _erro()
            break
        total += veio.value
        if veio.value < len(mv):
            break
    return total


def pread(fd, n, pos):
    b = bytearray(max(0, n))
    veio = preadv(fd, [b], pos) if n > 0 else 0
    return bytes(b) if veio == n else bytes(memoryview(b)[:veio])


def pwrite(fd, dados, pos):
    dados = memoryview(dados).cast("B")
    if not len(dados):
        return 0
    n, foi, em = min(len(dados), 1 << 30), w.DWORD(), _em(pos)
    if dados.readonly:
        origem = ctypes.c_char_p(bytes(dados[:n]))
    else:
        origem = (ctypes.c_char * n).from_buffer(dados)
    if not k32.WriteFile(msvcrt.get_osfhandle(fd), origem, n, ctypes.byref(foi), ctypes.byref(em)):
        raise _erro()
    return foi.value


def trancar(fd):
    """Este arquivo é só desta janela até ela o fechar. OSError se outra já está com ele. (No Windows uma trava impede até a
    leitura do que ela cobre: por isso ela fica num ponto muito além do fim do arquivo.)"""
    em = _em(1 << 60)
    if not k32.LockFileEx(msvcrt.get_osfhandle(fd), 1 | 2, 0, 1, 0, ctypes.byref(em)):
        raise _erro()


def esparso(fd):
    """As partes do arquivo em que nada foi gravado não gastam disco nem tempo. Num disco sem isso (exFAT), nada muda."""
    veio = w.DWORD()
    k32.DeviceIoControl(msvcrt.get_osfhandle(fd), 0x900C4, None, 0, None, 0, ctypes.byref(veio), None)


def ocupa(path) -> int:
    """Quantos bytes do disco o arquivo ocupa de verdade."""
    alto = w.DWORD()
    ctypes.set_last_error(0)
    baixo = k32.GetCompressedFileSizeW(str(path), ctypes.byref(alto))
    if baixo == 0xFFFFFFFF and ctypes.get_last_error():
        return os.stat(path).st_size
    return alto.value << 32 | baixo


def identidade(path) -> str:
    """O caminho sem a letra do disco: um HD externo pode voltar com outra letra, e continua sendo o mesmo arquivo."""
    return os.path.splitdrive(str(Path(path).resolve()))[1].lower()


def achar(path) -> str:
    """O mesmo arquivo em outro disco, se ele não está mais neste; o próprio caminho, se não está em nenhum."""
    p = str(path)
    letra, resto = os.path.splitdrive(p)
    if len(letra) == 2 and not os.path.exists(p):              # (2 e 3: discos removíveis e fixos. Um da rede pode demorar muito)
        return next((q for d in os.listdrives() if k32.GetDriveTypeW(d) in (2, 3) and os.path.isfile(q := d[:2] + resto)), p)
    return p


def trocar(tmp, alvo):
    """os.replace que espera um pouco: o antivírus costuma segurar por um instante o arquivo que acabou de ser gravado."""
    for espera in (.05, .1, .2, .4, .8, 1.6, None):
        try:
            return os.replace(tmp, alvo)
        except PermissionError:
            if espera is None:
                raise
            time.sleep(espera)


def apagar(*arquivos):
    """Apaga os que existirem. (Um que o antivírus não solta fica para trás: não vale um erro.)"""
    for f in arquivos:
        for espera in (.05, .2, .8, 0):
            try:
                os.unlink(f)
            except FileNotFoundError:
                break
            except PermissionError:
                time.sleep(espera)
            else:
                break


def sem_pressa():
    """Esta thread só usa o processador que os outros deixam livre."""
    k32.SetThreadPriority(k32.GetCurrentThread(), -1)


# ------------------------------------------------------------ janela
def _escala() -> float:
    """A escala do Windows nesta tela: 1.0 = 100%, 1.5 = 150%. Antes, pede que a janela seja desenhada na resolução da tela, em
    vez de ampliada pelo Windows (e borrada); isso só vale antes da primeira janela."""
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(1)
    except (OSError, AttributeError):
        u32.SetProcessDPIAware()
    gdi32 = ctypes.WinDLL("gdi32")
    u32.GetDC.restype, u32.ReleaseDC.argtypes, gdi32.GetDeviceCaps.argtypes = w.HDC, [w.HWND, w.HDC], [w.HDC, ctypes.c_int]
    tela = u32.GetDC(None)
    try:
        return max(1.0, gdi32.GetDeviceCaps(tela, 88) / 96)    # LOGPIXELSX
    finally:
        u32.ReleaseDC(None, tela)


ESCALA = _escala()


def px(n) -> int:
    """n pixels de uma tela em 100%, na escala desta."""
    return round(n * ESCALA)


NUMEROS = "Consolas"                                           # a letra em que todos os números têm a mesma largura


def letra(n, *jeito, nome="Segoe UI"):
    """Uma letra na escala da tela. (Para o Tk, um tamanho negativo é em pixels; e a Segoe UI pede 1 a mais que a do Mac.)"""
    return nome, -px(n + 1), *jeito


def rolar(onde, fazer):
    """Liga a roda do mouse em cima deste widget: fazer(pixels), positivo para cima."""
    onde.bind("<MouseWheel>", lambda e: fazer(e.delta * ESCALA / 2))


def mostrar(path):
    """Abre a pasta com o arquivo selecionado; de uma pasta, ou de um arquivo que não existe mais, abre o que houver."""
    path = Path(path)
    if path.is_file():
        _sub.Popen(f'explorer /select,"{path}"')
    else:
        os.startfile(next(p for p in (path, *path.parents) if p.is_dir()))


def _janela_aberta():
    achada = []

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def ver(h, _):
        t = ctypes.create_unicode_buffer(64)
        u32.GetWindowTextW(w.HWND(h), t, 64)
        c = ctypes.create_unicode_buffer(64)
        u32.GetClassNameW(w.HWND(h), c, 64)
        if t.value == TITULO and c.value == "TkTopLevel" and u32.IsWindowVisible(w.HWND(h)):
            achada.append(h)
        return not achada
    u32.EnumWindows(ver, 0)
    return achada[0] if achada else None


_trava = None


def so_uma(espera=15.0) -> bool:
    """True = pode abrir a janela. Com o programa já aberto, a janela dele vem para a frente. (Aberto e sem janela por mais
    de `espera` segundos, ele travou ou está saindo: abre outra.)"""
    global _trava
    _trava = k32.CreateMutexW(None, False, "Local\\DubVolta")
    if ctypes.get_last_error() != 183:                         # ERROR_ALREADY_EXISTS
        return True
    fim = time.monotonic() + espera
    while time.monotonic() < fim:
        h = _janela_aberta()
        if h:
            u32.ShowWindow(w.HWND(h), 9 if u32.IsIconic(w.HWND(h)) else 5)
            u32.SetForegroundWindow(w.HWND(h))
            return False
        time.sleep(.25)
    return True


# ------------------------------------------------------------ MKVToolNix
class _Processo(ctypes.Structure):
    """PROCESSENTRY32W"""
    _fields_ = [("tam", w.DWORD), ("uso", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_size_t), ("modulo", w.DWORD),
                ("threads", w.DWORD), ("pai", w.DWORD), ("prioridade", w.LONG), ("sinais", w.DWORD), ("nome", w.WCHAR * 260)]


def _rodando(exe):
    """O caminho completo deste programa, se ele está aberto; None se não está."""
    foto = k32.CreateToolhelp32Snapshot(2, 0)
    if foto in (None, w.HANDLE(-1).value):
        return None
    try:
        p = _Processo(tam=ctypes.sizeof(_Processo))
        tem = k32.Process32FirstW(w.HANDLE(foto), ctypes.byref(p))
        while tem:
            if p.nome.lower() == exe:
                h = k32.OpenProcess(0x1000, False, p.pid)
                if not h:
                    return exe
                try:
                    texto, n = ctypes.create_unicode_buffer(1024), w.DWORD(1024)
                    return texto.value if k32.QueryFullProcessImageNameW(h, 0, texto, ctypes.byref(n)) else exe
                finally:
                    k32.CloseHandle(h)
            tem = k32.Process32NextW(w.HANDLE(foto), ctypes.byref(p))
    finally:
        k32.CloseHandle(foto)
    return None


def _mkvtoolnix():
    """A pasta dele, ou None."""
    aberto = _rodando("mkvtoolnix-gui.exe")
    lugares = [Path(aberto).parent] if aberto and Path(aberto).is_absolute() else []
    lugares += [Path(os.environ[x]) / "MKVToolNix" for x in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)") if x in os.environ]
    lugares += [Path(x).parent for x in (shutil.which("mkvtoolnix-gui"), shutil.which("mkvmerge")) if x]
    return next((p for p in lugares if (p / "mkvtoolnix-gui.exe").is_file()), None)


def mkvmerge():
    """O programa de linha de comando do MKVToolNix, se ele está instalado."""
    p = _mkvtoolnix()
    return str(p / "mkvmerge.exe") if p and (p / "mkvmerge.exe").is_file() else None


def mkvtoolnix_aberto() -> bool:
    return _rodando("mkvtoolnix-gui.exe") is not None


def abrir_no_mkvtoolnix(*arquivos):
    """Põe os arquivos no MKVToolNix, sem juntar nada: quem manda juntar é a pessoa. (Aberto de novo com arquivos, ele os
    entrega à janela que já existe.)"""
    p = _mkvtoolnix()
    if not p:
        raise RuntimeError("não achei a pasta do MKVToolNix")
    _sub.Popen([str(p / "mkvtoolnix-gui.exe"), *(str(a) for a in arquivos)], cwd=str(p))


# ------------------------------------------------------------ registro
def registrar():
    """Abre o registro.txt: o que o programa escreveria num terminal vai para ele, com os erros. Sem isso, quem abre pelo ícone
    não teria como dizer o que deu errado."""
    try:
        DADOS.mkdir(parents=True, exist_ok=True)
        if REGISTRO.is_file() and REGISTRO.stat().st_size > 1 << 20:
            trocar(REGISTRO, REGISTRO.with_name("registro anterior.txt"))
        f = open(REGISTRO, "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        return None
    f.write(f"\n===== {time.strftime('%d/%m/%Y %H:%M:%S')}  {NOME} {VERSAO}  {platform.platform()}  {os.cpu_count()} núcleos\n")
    if sys.stdout is None or getattr(sys, "frozen", False):
        sys.stdout = f
    if sys.stderr is None or getattr(sys, "frozen", False):
        sys.stderr = f
    try:
        faulthandler.enable(f)
    except (RuntimeError, OSError, ValueError):
        pass

    def numa_thread(a):
        import traceback
        if a.exc_type is not SystemExit:
            traceback.print_exception(a.exc_type, a.exc_value, a.exc_traceback, file=f)
    threading.excepthook = numa_thread
    return f


def avisar(texto, titulo=NOME, certo=False):
    """Um aviso mesmo sem a janela do programa. certo: não é de erro."""
    u32.MessageBoxW(None, texto, titulo, 0x40 if certo else 0x10)
