"""
quadros — os frames de um vídeo em miniatura (cinza, 160x90), pelo NÚMERO do frame.

Abrir o vídeo de novo a cada conferência era o que mais demorava na comparação.
Aqui cada frame é lido no máximo uma vez e fica guardado no cache; a comparação
inteira olha só para esse arquivo. O que falta é lido na hora, e só o que falta:
o vídeo é formado por GOPs (de um quadro-chave até o próximo), que se decodificam
sozinhos. O índice diz em que byte do arquivo está cada pacote; os que interessam
são lidos direto do lugar e entregues ao ffmpeg como um MKV só deles, em vez de
percorrer gigabytes a cada leitura. Num formato em que isso não dá (cada vídeo é
testado), o ffmpeg percorre o arquivo e descarta os outros pacotes sem decodificar.

Montar esse índice também percorre o arquivo inteiro, uma vez: num disco USB, quase um
minuto por episódio. O MKV gravado pelo MKVToolNix dispensa isso: ele traz no fim uma lista
dos quadros-chave (Cues), e os outros pacotes de um GOP só são procurados quando alguém
pede um frame dele (_pelo_mkv, _mapear).

O frame k é o que está no ar no instante k/fps do arquivo, igual ao
novela_sync.grab e ao que um editor de vídeo mostra na timeline.
"""
from __future__ import annotations

import hashlib
import math
import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

import novela_sync
import sistema
from sistema import pread, subprocess

W, H = 160, 90
TAM = W * H
VERSAO = "q4"
VF = f"scale={W}:{H}:flags=area,format=gray"
BASE = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]
MAX_PROC = 6                          # leituras ao mesmo tempo, no máximo
_vagas = threading.BoundedSemaphore(MAX_PROC)
_discos: dict[int, threading.Lock] = {}                # cada disco atende um vídeo por vez (ver _pacotes)
_sem_atalho: set[str] = set()                          # vídeos em que a lista do MKV não bate com o conteúdo
SEGMENTO, BUSCA, INFO, FAIXAS, CLUSTER, CUES, TAGS = (bytes.fromhex(x) for x in (       # partes de um MKV
    "18538067", "114d9b74", "1549a966", "1654ae6b", "1f43b675", "1c53bb6b", "1254c367"))


def _nada():
    """Cancelamento que nunca cancela."""


class LeituraIncompleta(RuntimeError):
    """O ffmpeg entregou um número de frames diferente do pedido."""


class IndiceErrado(RuntimeError):
    """A lista de quadros-chave do MKV não bate com o conteúdo. O vídeo já ficou marcado: aberto de novo, ele é
    percorrido inteiro."""


def _corridas(x):
    """[(primeiro, último), ...] dos trechos seguidos de um vetor crescente de inteiros."""
    x = np.asarray(x)
    if not len(x):
        return []
    q = np.flatnonzero(np.diff(x) != 1)
    return list(zip(x[np.r_[0, q + 1]].tolist(), x[np.r_[q, len(x) - 1]].tolist()))


def _arvore(faixas, var):
    """Expressão do ffmpeg: a variável var está numa das faixas? (busca binária:
    serve para milhares de faixas sem pesar)."""
    if len(faixas) == 1:
        a, b = faixas[0]
        return f"between({var},{a},{b})" if b > a else f"eq({var},{a})"
    m = len(faixas) // 2
    return f"if(lt({var},{faixas[m][0]}),{_arvore(faixas[:m], var)},{_arvore(faixas[m:], var)})"


def _vint(n):
    """Tamanho de um elemento MKV, em 8 bytes."""
    return (n | 1 << 56).to_bytes(8, "big")


def _cabeca(b, i, fim):
    """(id, começo do conteúdo, tamanho ou None se ele não diz) do elemento MKV em b[i:fim]; None se não há um."""
    n = 9 - b[i].bit_length() if i < fim and b[i] else 9
    k = i + n
    if k >= fim or n > 4:
        return None
    t = 9 - b[k].bit_length() if b[k] else 9
    if t > 8:
        return None
    tam = int.from_bytes(b[k:k + t], "big") & (1 << 7 * t) - 1
    return b[i:k], k + t, None if tam == (1 << 7 * t) - 1 else tam       # todos os bits em 1: tamanho desconhecido


def _elementos(b, i, fim):
    """Elementos MKV de b[i:fim]: [(id, começo do elemento, começo do conteúdo, fim), ...]."""
    out = []
    while i < fim and (c := _cabeca(b, i, fim)):
        ate = fim if c[2] is None else min(fim, c[1] + c[2])
        out.append((c[0], i, c[1], ate))
        i = ate
    return out


def _dentro(b, e, id_):
    """Os elementos id_ que estão dentro do elemento e."""
    return [x for x in _elementos(b, e[2], e[3]) if x[0] == id_]


def _valor(b, e, id_, falta=None):
    """O número guardado no elemento id_ de dentro do elemento e."""
    x = _dentro(b, e, id_)
    return int.from_bytes(b[x[0][2]:x[0][3]], "big") if x else falta


def _trazer(fd, pos):
    """(bytes, elemento) do elemento MKV que começa em pos."""
    _, ini, tam = _cabeca(pread(fd, 12, pos), 0, 12)
    b = pread(fd, ini + min(tam, 1 << 26), pos)
    return b, _elementos(b, 0, len(b))[0]


def _lista_do_mkv(fd):
    """O que o MKV diz de si, lendo só as pontas dele: (nº da faixa de vídeo, quantos frames ela tem, onde acabam os
    frames, [(tempo em ms, posição do cluster, posição do bloco dentro dele) de cada quadro-chave]).
    None se não é um MKV ou se falta alguma coisa (o MKVToolNix grava tudo)."""
    b = pread(fd, 1 << 16, 0)
    seg = next((e for e in _elementos(b, 0, len(b)) if e[0] == SEGMENTO), None)
    onde = {}
    for busca in _dentro(b, seg, BUSCA) if seg else ():
        for s in _dentro(b, busca, b"\x4d\xbb"):
            quem = _dentro(b, s, b"\x53\xab")[0]
            onde[b[quem[2]:quem[3]]] = seg[2] + _valor(b, s, b"\x53\xac")
    if not {INFO, FAIXAS, CUES, TAGS} <= onde.keys():
        return None
    b, e = _trazer(fd, onde[INFO])
    if _valor(b, e, b"\x2a\xd7\xb1", 1000000) != 1000000:       # os tempos não estão em milissegundos
        return None
    b, e = _trazer(fd, onde[FAIXAS])
    video = next((f for f in _dentro(b, e, b"\xae") if _valor(b, f, b"\x83") == 1), None)
    if not video or _dentro(b, video, b"\x6d\x80") or not 0 < _valor(b, video, b"\xd7") < 127:
        return None                                            # (6d80: os pacotes estão guardados comprimidos)
    faixa, uid = _valor(b, video, b"\xd7"), _valor(b, video, b"\x73\xc5")
    b, e = _trazer(fd, onde[TAGS])
    total = None
    for tag in _dentro(b, e, b"\x73\x73"):
        if any(_valor(b, alvo, b"\x63\xc5") == uid for alvo in _dentro(b, tag, b"\x63\xc0")):
            for s in _dentro(b, tag, b"\x67\xc8"):
                nome, texto = (b"".join(b[x[2]:x[3]] for x in _dentro(b, s, i)) for i in (b"\x45\xa3", b"\x44\x87"))
                if nome == b"NUMBER_OF_FRAMES":
                    total = int(texto)
    b, e = _trazer(fd, onde[CUES])
    pontos = [(_valor(b, p, b"\xb3"), seg[2] + _valor(b, c, b"\xf1"), _valor(b, c, b"\xf0"))
              for p in _dentro(b, e, b"\xbb") for c in _dentro(b, p, b"\xb7") if _valor(b, c, b"\xf7") == faixa]
    if not total or len(pontos) < 2 or any(p[2] is None for p in pontos):
        return None
    ultimo = max(p[1] for p in pontos)
    return faixa, total, min([x for x in onde.values() if x > ultimo] + [os.fstat(fd).st_size]), sorted(pontos)


def _cabecalho(path):
    """Cabeçalho MKV da faixa de vídeo (com os parâmetros do codec) e os primeiros pacotes."""
    b = subprocess.run(BASE + ["-i", path, "-map", "0:v:0", "-c", "copy", "-map_metadata", "-1", "-map_chapters", "-1",
                               "-frames:v", "12", "-f", "matroska", "pipe:1"], capture_output=True).stdout
    seg = next((e for e in _elementos(b, 0, len(b)) if e[0] == b"\x18\x53\x80\x67"), None)
    if not seg:
        return None, []
    partes = _elementos(b, seg[2], seg[3])
    cl = [e for e in partes if e[0] == b"\x1f\x43\xb6\x75"]
    if not cl:
        return None, []
    pac = []
    for _, _, a, z in cl:
        for tipo, _, x, y in _elementos(b, a, z):
            if tipo == b"\xa0":                                 # BlockGroup: o Block está dentro dele
                x, y = next(((c, d) for t, _, c, d in _elementos(b, x, y) if t == b"\xa1"), (0, 0))
            if tipo in (b"\xa0", b"\xa3"):
                pac.append(b[x + 4:y])
    return b[:seg[2] - 8] + b"\x01" + b"\xff" * 7 + b[seg[2]:cl[0][1]], pac


def _alimentar(saida, blocos):
    """Escreve os blocos na entrada do ffmpeg."""
    try:
        for x in blocos:
            saida.write(x)
    except (OSError, ValueError):
        pass                                                   # o ffmpeg parou: quem lê a saída percebe a falta
    finally:
        try:
            saida.close()
        except OSError:
            pass


def _rodar(cmd, recebe, cancel=_nada, entrada=None):
    """Roda o ffmpeg e entrega a saída a recebe(nº do 1º frame, bloco de frames
    inteiros). entrada: blocos de bytes para a entrada dele. Retorna quantos frames vieram."""
    n, resto = 0, b""
    with tempfile.TemporaryFile() as err:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE if entrada is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=err, bufsize=0)
        if entrada is not None:
            linha = threading.Thread(target=_alimentar, args=(p.stdin, entrada), daemon=True)
            linha.start()
        try:
            while True:
                cancel()
                bloco = p.stdout.read(1 << 20)
                if not bloco:
                    break
                bloco = resto + bloco if resto else bloco
                q = len(bloco) // TAM
                resto = bloco[q * TAM:]
                if q:
                    recebe(n, memoryview(bloco)[:q * TAM])
                    n += q
            p.wait()
        except BaseException:
            p.kill()
            p.wait()
            raise
        finally:
            p.stdout.close()
            if entrada is not None:
                linha.join()
        if p.returncode and not n:
            err.seek(0)
            raise LeituraIncompleta(err.read().decode(errors="replace")[-2000:] or "o ffmpeg não leu o vídeo")
    return n


class Quadros:
    """n = quantidade de frames; chaves = frames que são quadro-chave."""

    def __init__(self, path, info):
        self.path, self.fps = str(path), float(info["fps"])
        self.fps_expr = info.get("fps_expr") or f"{self.fps:.9f}"
        self.comeco = float(info.get("start") or 0.0)          # os tempos do ffprobe incluem o início do arquivo
        st = Path(path).stat()
        chave = hashlib.sha1(f"{sistema.identidade(path)}|{st.st_size}|{st.st_mtime}|{W}x{H}|{VERSAO}".encode())
        base = novela_sync.CACHE / chave.hexdigest()[:16]
        base.parent.mkdir(parents=True, exist_ok=True)
        self._arq, self._ind = base.with_suffix(".quadros"), base.with_suffix(".indice")
        self._cond = threading.Condition()
        self._mudou = False
        self._tmp = None
        self._fd = os.open(self._arq, os.O_RDWR | os.O_CREAT | os.O_BINARY, 0o644)
        try:
            sistema.trancar(self._fd)
            self._meu = True
        except OSError:                                        # outra janela está usando este cache:
            os.close(self._fd)                                 # trabalha num arquivo só desta comparação
            self._tmp = tempfile.TemporaryFile(dir=novela_sync.CACHE)
            self._fd, self._meu = self._tmp.fileno(), False
        sistema.esparso(self._fd)
        novela_sync.cache_em_uso.update((str(self._arq), str(self._ind)))
        self._vez = _discos.setdefault(st.st_dev, threading.Lock())
        self._trava, self._errado = threading.Lock(), None
        self._mapeado = None                                   # por GOP: já se sabe onde estão os pacotes dele?
        lugar = self._carregar()                               # (None = de todos, o índice está completo)
        if lugar is not None:
            self._organizar(lugar)
        elif not self._pelo_mkv():
            self._indexar(info["duration"])
            self._organizar(None)
            self._testar_direto()

    # ------------------------------------------------------------- índice
    def _carregar(self):
        """Lê do cache os pacotes e onde está cada frame já lido (None = começar do zero)."""
        try:
            with np.load(self._ind) as z:
                parte = "mapeado" in z
                if parte and self.path in _sem_atalho:
                    return None
                self.tempo, self.chave, self.pos, lugar = z["tempo"], z["chave"], z["posicoes" if parte else "pos"], z["lugar"]
                self.tam, self._cab, self._salto = z["tam"], z["cab"].tobytes(), int(z["salto"])
                if parte:
                    self._mapeado, self._onde = z["mapeado"], z["onde"]
                    self._faixa, self._acaba = (int(x) for x in z["mkv"])
            os.utime(self._ind)                                # usado agora: é o último a sair do cache
        except (OSError, KeyError, ValueError, EOFError):
            return None
        if not self._meu or (len(lugar) and (int(lugar.max()) + 1) * TAM > os.fstat(self._fd).st_size):
            lugar[:] = -1                                      # os frames não estão neste arquivo
        return lugar

    def _indexar(self, duracao):
        """Lista os pacotes do vídeo (só os cabeçalhos): tempo de cada frame, posição
        no arquivo e quais são quadro-chave."""
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                              "packet=pts_time,size,pos,flags", "-of", "csv=p=0", self.path], capture_output=True, text=True).stdout
        tempo, tam, pos, ch = [], [], [], []
        for ln in out.splitlines():
            c = ln.split(",")
            try:
                t, b, k = float(c[0]), int(c[1]), "K" in c[3]
            except (ValueError, IndexError):
                continue
            tempo.append(t)
            tam.append(b)
            pos.append(int(c[2]) if c[2].isdigit() else -1)
            ch.append(k)
        self.tam, self._cab, self._salto = np.array(tam, np.int64), b"", 0
        self.tempo = np.rint((np.array(tempo, float) - self.comeco) * self.fps).astype(np.int64)
        self.chave, self.pos = np.array(ch, bool), np.array(pos, np.int64)
        if len(tempo) < 2 or not self.chave.any() or self.tempo.max() < 1:
            # sem tempos nos pacotes: conta os frames pela duração e finge um quadro-chave a cada 10 s
            n, passo = max(1, int(round(duracao * self.fps))), max(1, int(round(10 * self.fps)))
            self.tempo, self.chave, self.pos = -1 - np.arange(n), np.arange(n) % passo == 0, np.full(n, -1)
            self.tam = np.zeros(n, np.int64)
        self._mudou = True

    def _frame(self, ms):
        """Nº do frame de cada tempo (em ms) do MKV: a mesma conta do _indexar."""
        return np.rint((np.asarray(ms) / 1000 - self.comeco) * self.fps).astype(np.int64)

    def _pelo_mkv(self):
        """Monta o índice com a lista de quadros-chave que o próprio MKV traz. Só serve se nenhum frame falta: o total
        anotado tem que ser o que os tempos dizem, e os GOPs conferidos aqui (os das pontas e dois do meio) têm que ter
        exatamente os frames de um quadro-chave até o próximo. False = é preciso percorrer o arquivo."""
        if self.path in _sem_atalho:
            return False
        try:
            with open(self.path, "rb", 0) as f:
                lista = _lista_do_mkv(f.fileno())
            if not lista:
                return False
            self._faixa, total, self._acaba, pontos = lista
            pontos = np.array(pontos, np.int64)
            q = self._frame(pontos[:, 0])
            if (np.diff(q) < 1).any() or (np.diff(pontos[:, 1]) < 0).any() or q[-1] - q[0] >= total or q[-1] < 1:
                return False
            # até ser mapeado, um GOP vale como se os pacotes estivessem na ordem de exibição
            self.tempo, self.chave = q[0] + np.arange(total), np.zeros(total, bool)
            self.chave[q - q[0]] = True
            self.pos, self.tam = np.full(total, -1, np.int64), np.full(total, -1, np.int64)
            self._onde, self._mapeado = pontos[:, 1:], np.zeros(len(pontos), bool)
            self._cab, self._salto, self._mudou = b"", 0, True
            self._organizar(None)
            self._mapear(len(pontos) - 1)
            self._testar_direto()
            if self._cab:
                return True
        except (IndiceErrado, LeituraIncompleta, OSError, IndexError, TypeError, ValueError):
            pass
        self._mapeado = self._errado = None
        return False

    def _pacotes_do_gop(self, g):
        """[(posição, tamanho, tempo em ms, é quadro-chave?)] dos pacotes do vídeo desde o quadro-chave g até o próximo."""
        (ini, antes), fim = self._onde[g].tolist(), None
        prox = self._onde[g + 1].tolist() if g + 1 < len(self._onde) else None
        n = (prox[0] + 12 + prox[1] if prox else self._acaba) - ini      # 12: o maior cabeçalho que um cluster tem
        with self._vez, open(self.path, "rb", 0) as f:
            b = pread(f.fileno(), n, ini)
        out = []
        for tipo, i, a, z in _elementos(b, 0, len(b)):
            if tipo != CLUSTER:
                continue
            desde = a + antes if i == 0 else 0
            ate = a + prox[1] if prox and i == prox[0] - ini else len(b)
            zero = None
            for tipo, i, x, y in _elementos(b, a, z):
                if tipo == b"\xe7":
                    zero = int.from_bytes(b[x:y], "big")
                elif tipo in (b"\xa0", b"\xa3") and desde <= i < ate:
                    chave = None
                    if tipo == b"\xa0":                        # BlockGroup: o Block está dentro dele
                        filhos = _elementos(b, x, y)
                        chave = all(e[0] != b"\xfb" for e in filhos)
                        x, y = next(e[2:] for e in filhos if e[0] == b"\xa1")
                    if b[x] == 128 | self._faixa:
                        if b[x + 3] & 6:
                            raise IndiceErrado("vários frames no mesmo bloco")
                        out.append((ini + x, y - x - 4, zero + int.from_bytes(b[x + 1:x + 3], "big", signed=True),
                                    bool(b[x + 3] & 128) if chave is None else chave))
        return out

    def _mapear(self, g):
        """Descobre onde estão os pacotes do GOP g (até aqui, só se sabia do quadro-chave)."""
        with self._trava:
            if self._mapeado[g]:
                return
            a, z = int(self.kp[g]), int(self.fim[g])
            try:
                pos, tam, ms, chave = (np.array(x) for x in zip(*self._pacotes_do_gop(g)))
                tempo = self._frame(ms)
                certo = len(pos) == z - a and chave[0] and not chave[1:].any() and tempo[0] == self.tempo[a] and (
                    np.sort(tempo) == self.tempo[a] + np.arange(z - a)).all()
            except (IndiceErrado, IndexError, StopIteration, TypeError, ValueError):
                certo = False
            if not certo:
                self._desistir()
            self.pos[a:z], self.tam[a:z], self.tempo[a:z] = pos, tam, tempo
            self.ordem[a:z] = a + np.argsort(tempo, kind="stable")
            self.rank[self.ordem[a:z]] = np.arange(a, z)
            self._mapeado[g] = self._mudou = True

    def _desistir(self):
        """A lista do MKV não serve: na próxima vez, este vídeo é percorrido inteiro."""
        _sem_atalho.add(self.path)
        self._errado = IndiceErrado(f"a lista de quadros-chave de {Path(self.path).name} não bate com o conteúdo")
        raise self._errado

    def _achar_chave(self, fd, k):
        """Posição e tamanho do quadro-chave que é o pacote k, sem mapear o resto do GOP."""
        g = int(np.searchsorted(self.kp, k))
        ini, dentro = self._onde[g].tolist()
        b = pread(fd, 1 << 17, ini)                         # quase sempre já traz o frame inteiro para a memória
        try:
            a = _cabeca(b, 0, len(b))[1]
            zero = _valor(b, (CLUSTER, 0, a, min(len(b), a + dentro)), b"\xe7")
            if a + dentro + 32 > len(b):                       # muito som antes dele no mesmo cluster
                ini, a, dentro = ini + a + dentro, 0, 0
                b = pread(fd, 1 << 17, ini)
            c = _cabeca(b, a + dentro, len(b))
            if c[0] == b"\xa0":
                c = _cabeca(b, c[1], len(b))
            x = c[1]
            if ((c[0] == b"\xa1" or c[0] == b"\xa3" and b[x + 3] & 128) and b[x] == 128 | self._faixa and not b[x + 3] & 6
                    and self._frame(zero + int.from_bytes(b[x + 1:x + 3], "big", signed=True)) == self.tempo[k]):
                self.pos[k], self.tam[k] = ini + x, c[2] - 4
                return
        except (IndexError, TypeError):
            pass
        self._desistir()

    def _organizar(self, lugar):
        # sem tempos (gravados como negativos): nada de escolher pacotes, só a leitura por faixa
        self.pacotes_ok = bool(self.tempo.max() >= 1)
        if not self.pacotes_ok:
            self.tempo = np.arange(len(self.tempo))
        P = len(self.tempo)
        # a posição no arquivo identifica cada pacote mesmo quando a leitura começa no meio
        self.pos_ok = self._mapeado is not None or bool(self.pos[0] >= 0 and (np.diff(self.pos) > 0).all())
        self.ordem = np.argsort(self.tempo, kind="stable")     # ordem de exibição -> pacote
        self.rank = np.empty(P, np.int64)                      # pacote -> ordem de exibição
        self.rank[self.ordem] = np.arange(P)
        r = self.tempo[self.ordem]
        self.n = int(r[-1]) + 1
        # frame k -> imagem que está no ar em k/fps (num vídeo sem falhas, a própria k)
        self.origem = np.clip(np.searchsorted(r, np.arange(self.n), "right") - 1, 0, None)
        self.kp = np.flatnonzero(self.chave)
        self.kp = self.kp if len(self.kp) and self.kp[0] == 0 else np.r_[0, self.kp]
        self.fim = np.r_[self.kp[1:], P]                       # pacote onde acaba cada GOP
        # frames exibidos antes do quadro-chave, mas gravados depois dele (GOP aberto)
        self.adiantado = self.rank < self.rank[self.kp][np.searchsorted(self.kp, np.arange(P), "right") - 1]
        self.lugar = np.full(P, -1, np.int64) if lugar is None or len(lugar) != P else lugar.astype(np.int64)
        self._livre = int(self.lugar.max()) + 1
        self._lendo, self.visto = np.zeros(P, bool), np.zeros(P, bool)

    def _testar_direto(self):
        """Os pacotes podem ser lidos direto do arquivo? Confere o conteúdo dos primeiros e
        decodifica um pedaço do meio do vídeo dos dois jeitos."""
        if not (self.pacotes_ok and self.pos_ok):
            return
        cab, pac = _cabecalho(self.path)
        meio = np.arange(len(self.kp))[(k := len(self.kp) // 2) - min(k, 10):k + 11]
        g = int(meio[(self.fim - self.kp)[meio].argmax()])     # um GOP comprido do meio do vídeo, e o seguinte
        m = np.zeros(len(self.tempo), bool)
        for x in {g, min(g + 1, len(self.kp) - 1)}:
            a = int(self.kp[x])
            m[a:min(int(self.fim[x]), a + 20)] = True
        if self._mapeado is not None:
            for x in np.unique(np.searchsorted(self.kp, np.r_[np.arange(len(pac)), np.flatnonzero(m)], "right") - 1):
                self._mapear(int(x))
        if not cab or len(pac) < 2 or [len(x) for x in pac] != self.tam[:len(pac)].tolist():
            return
        with open(self.path, "rb", 0) as f:
            # no MKV, a posição é a do bloco, que tem 4 bytes antes dos dados
            salto = next((d for d in (0, 4) if all(pread(f.fileno(), len(x), int(p) + d) == x
                                                   for x, p in zip(pac, self.pos))), None)
        if salto is None:
            return
        m &= ~self.adiantado

        def ver(modo):
            self._cab, self._salto = modo
            partes = []
            try:
                self._saida(m, 0, _nada, lambda n, b: partes.append(bytes(b)))
            except LeituraIncompleta:
                return str(modo).encode()
            finally:
                self._cab, self._salto = b"", 0
            return b"".join(partes)
        direto = ver((cab, salto))
        # primeiro contra o ffmpeg lendo sozinho a partir daquele quadro-chave, que é rápido. Se ele começou de outro
        # lugar ou se algo é diferente, vale a comparação pacote por pacote, que percorre o resto do arquivo
        ords = np.sort(self.rank[np.flatnonzero(m)])
        ords -= ords[0]
        sozinho = []
        try:
            _rodar(BASE + ["-skip_loop_filter", "all", "-noaccurate_seek", "-ss",
                           f"{(self.tempo[self.kp[g]] + 0.4 * (self.fim[g] - self.kp[g])) / self.fps:.6f}", "-i", self.path,
                           "-an", "-sn", "-dn", "-vf", VF, "-fps_mode", "passthrough", "-frames:v", str(ords[-1] + 1),
                           "-f", "rawvideo", "pipe:1"], lambda n, b: sozinho.append(bytes(b)))
        except LeituraIncompleta:
            pass
        sozinho = b"".join(sozinho)
        if direto == b"".join(sozinho[k * TAM:(k + 1) * TAM] for k in ords.tolist()) or (
                self._mapeado is None and direto == ver((b"", 0))):
            self._cab, self._salto = cab, salto

    def _pacotes(self, p):
        """MKV só com os pacotes p (em ordem): um cluster por GOP. Cada disco atende um vídeo por vez, 4 MB de cada:
        num disco rígido, ir e voltar entre os arquivos a cada quadro-chave custa mais que ler."""
        yield self._cab
        leitura, acabou = self._ler_pacotes(p), False
        while not acabou:
            lote, junto = [], 0
            with self._vez:
                while junto < 4 << 20 and not acabou:
                    bloco = next(leitura, None)
                    acabou = bloco is None
                    if not acabou:
                        lote.append(bloco)
                        junto += len(bloco)
            yield from lote

    def _ler_pacotes(self, p):
        ms = np.rint(self.tempo[p] * 1000 / self.fps).astype(np.int64)
        g = np.searchsorted(self.kp, p, "right") - 1
        x = np.r_[0, np.flatnonzero((np.diff(g) != 0) | (np.diff((ms - ms[0]) // 20000) != 0)) + 1, len(p)]
        fd = os.open(self.path, os.O_RDONLY | os.O_BINARY)
        try:
            for a, b in zip(x[:-1].tolist(), x[1:].tolist()):
                if self.tam[p[a]] < 0:                         # um quadro-chave sozinho de um GOP que não foi mapeado
                    try:
                        self._achar_chave(fd, int(p[a]))
                    except IndiceErrado:                       # (quem espera os frames vê self._errado)
                        return
                t0 = max(0, int(ms[a:b].min()))
                partes = [b"\x1f\x43\xb6\x75", _vint(10 + int(self.tam[p[a:b]].sum()) + 13 * (b - a)),
                          b"\xe7\x88", t0.to_bytes(8, "big")]
                junto = 0
                for k, t in zip(p[a:b].tolist(), (ms[a:b] - t0).tolist()):
                    n = int(self.tam[k])
                    dados = pread(fd, n, int(self.pos[k]) + self._salto)
                    if len(dados) != n:
                        return
                    partes += [b"\xa3", _vint(n + 4), b"\x81", int(t).to_bytes(2, "big", signed=True),
                               b"\x80" if self.chave[k] else b"\x00", dados]
                    junto += n
                    if junto > 1 << 20:
                        yield b"".join(partes)
                        partes, junto = [], 0
                yield b"".join(partes)
        finally:
            os.close(fd)

    @property
    def chaves(self):
        """Frames que são quadro-chave (num vídeo só de quadros-chave, um por segundo)."""
        k = np.unique(np.clip(self.tempo[self.kp], 0, None))
        if len(k) > 2 and np.median(np.diff(k)) < 0.3 * self.fps:
            fica = [int(k[0])]
            for x in k[1:].tolist():
                if x - fica[-1] >= 0.95 * self.fps:
                    fica.append(x)
            k = np.array(fica, np.int64)
        return k

    def salvar(self):
        """Guarda no disco quais frames já foram lidos (depois dos frames em si)."""
        with self._cond:
            if not self._mudou or not self._meu:
                return
            self._mudou = False
            lugar = self.lugar.astype(np.int32)
            if self._mapeado is None:
                pos = dict(pos=self.pos)
            elif self._errado:
                return
            else:                                              # com outro nome: incompleto, não serve às versões antigas
                pos = dict(posicoes=self.pos, mapeado=self._mapeado, onde=self._onde, mkv=[self._faixa, self._acaba])
        try:
            os.fsync(self._fd)
            tmp = self._ind.with_suffix(f".{os.getpid()}.{threading.get_ident()}.part")
            with open(tmp, "wb") as f:
                np.savez(f, tempo=self.tempo if self.pacotes_ok else -1 - self.tempo, chave=self.chave, **pos,
                         tam=self.tam, cab=np.frombuffer(self._cab, np.uint8), salto=self._salto, lugar=lugar)
            sistema.trocar(tmp, self._ind)
        except OSError:
            pass                                               # sem o cache, a próxima vez só demora mais

    def fechar(self):
        if self._fd is None:
            return
        self.salvar()
        fd, self._fd = self._fd, None
        if self._tmp is not None:
            self._tmp.close()
        else:
            os.close(fd)
        novela_sync.cache_em_uso.difference_update((str(self._arq), str(self._ind)))

    # ------------------------------------------------------------- frames guardados
    def presentes(self, i0, i1):
        """(i1-i0,) bool: quais frames já estão guardados."""
        return self.lugar[self.origem[i0:i1]] >= 0

    def tem(self, idx):
        """Quais frames esta comparação já leu. Os que outra deixou no cache só contam depois de pedidos: o
        resultado é o mesmo na primeira vez e nas seguintes."""
        idx = np.asarray(idx, np.int64)
        ok = (idx >= 0) & (idx < self.n)
        out = np.zeros(len(idx), bool)
        out[ok] = self.visto[self.origem[idx[ok]]]
        return out

    def _ver(self, ords):
        """Anota as imagens ords como lidas, e também as que saem junto (o caminho desde o quadro-chave)."""
        ords = np.unique(ords)
        ords = ords[~self.visto[ords]]
        if len(ords) and self.pacotes_ok:
            ords = self.rank[np.flatnonzero(self._mascara(ords))]
        self.visto[ords[self.lugar[ords] >= 0]] = True

    def pegar(self, idx):
        """Frames idx (índices): (n, 90, 160) uint8. O normal é já estarem guardados; o que ninguém
        pediu antes é lido agora (demora mais, mas não derruba a comparação)."""
        lug = self.lugar[self.origem[np.asarray(idx, np.int64)]]
        if (lug < 0).any():
            ler([(self, idx)])
            lug = self.lugar[self.origem[np.asarray(idx, np.int64)]]
        out = np.empty((len(lug), H, W), np.uint8)
        if not len(lug):
            return out
        mv = memoryview(out).cast("B")
        q = np.r_[0, np.flatnonzero(np.diff(lug) != 1) + 1, len(lug)]
        for a, b in zip(q[:-1].tolist(), q[1:].tolist()):
            pos, fim, ini = a * TAM, b * TAM, (int(lug[a]) - a) * TAM
            while pos < fim:
                r = sistema.preadv(self._fd, [mv[pos:fim]], ini + pos)
                if r <= 0:
                    raise RuntimeError("O cache de frames foi alterado durante a comparação. Rode de novo.")
                pos += r
        return out

    def frames(self, i0, n, cancel=_nada):
        """Frames i0..i0+n-1, lendo do vídeo o que faltar (menos, se o vídeo acabar antes)."""
        i0 = max(0, int(i0))
        i1 = min(self.n, i0 + int(n))
        if i1 <= i0:
            return np.zeros((0, H, W), np.uint8)
        if not self.presentes(i0, i1).all():
            ler([(self, i0, i1)], cancel)
        return self.pegar(np.arange(i0, i1))

    # ------------------------------------------------------------- leitura
    def _mascara(self, ords):
        """Pacotes que precisam ser decodificados para ter as imagens `ords`."""
        if self._mapeado is not None and len(ords):            # um quadro-chave sozinho não precisa do resto do GOP
            g = np.searchsorted(self.kp, ords, "right") - 1
            for x in np.unique(g[(ords != self.kp[g]) & ~self._mapeado[g]]).tolist():
                self._mapear(x)
        p = self.ordem[ords]
        g = np.searchsorted(self.kp, p, "right") - 1
        ate = np.zeros(len(self.kp), np.int64)
        np.maximum.at(ate, g, p + 1)
        m = np.zeros(len(self.tempo), bool)
        ad = self.adiantado[p]
        for x in np.unique(g[ad]).tolist():                    # GOP aberto: precisa do GOP anterior inteiro
            if x > 0:
                ate[x - 1] = self.fim[x - 1]
                m[p[ad & (g == x)]] = True
        for x in np.flatnonzero(ate).tolist():
            a, b = int(self.kp[x]), int(ate[x])
            m[a:b] |= ~self.adiantado[a:b]
        return m

    def _guardar(self, lugar, bloco):
        pos, total = 0, len(bloco)
        while pos < total:
            pos += sistema.pwrite(self._fd, bloco[pos:], lugar * TAM + pos)

    def _saida(self, m, threads, cancel, recebe):
        """Decodifica os pacotes marcados em m; recebe(nº, bloco) na ordem de exibição."""
        p = np.flatnonzero(m)
        cmd = BASE + (["-threads", str(threads)] if threads else []) + ["-skip_loop_filter", "all"]
        fim = ["-an", "-sn", "-dn", "-vf", VF, "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1"]
        if self._cab:
            # strict: a ordem de exibição vem do vídeo, sem adivinhar pelos primeiros pacotes
            return _rodar(cmd + ["-strict", "1", "-f", "matroska", "-i", "pipe:0"] + fim, recebe, cancel, self._pacotes(p))
        if len(p) < len(m):
            var, x = ("pos", self.pos) if self.pos_ok else ("n", np.arange(len(m)))
            filtro = f"noise=drop='not({_arvore([(x[a], x[b]) for a, b in _corridas(p)], var)})'"
            if len(filtro) > 8000:                             # o Windows só aceita 32 mil letras num comando: vai num arquivo
                return self._com_lista(filtro, cmd, p, fim, recebe, cancel)
            cmd += ["-bsf:v", filtro]
        return self._percorrer(cmd, p, fim, recebe, cancel)

    def _com_lista(self, filtro, cmd, p, fim, recebe, cancel):
        lista = novela_sync.CACHE / f"{os.getpid()}.{threading.get_ident()}.lista.part"
        try:
            lista.write_text(filtro, encoding="utf-8")
            return self._percorrer(cmd + ["-/bsf:v", str(lista)], p, fim, recebe, cancel)
        finally:
            lista.unlink(missing_ok=True)

    def _percorrer(self, cmd, p, fim, recebe, cancel):
        if p[0] > 300 and self.pos_ok:                         # começa a ler perto do 1º GOP pedido
            try:
                n = _rodar(cmd + ["-noaccurate_seek", "-ss", f"{(self.tempo[p[0]] + 0.3) / self.fps:.6f}", "-i", self.path]
                           + fim, recebe, cancel)
                if n == len(p):
                    return n
            except LeituraIncompleta:
                pass
        return _rodar(cmd + ["-i", self.path] + fim, recebe, cancel)

    def _decodificar(self, m, threads, cancel, feito):
        """Decodifica os pacotes marcados em m e guarda as imagens. Lança
        LeituraIncompleta se o número de frames não for o esperado."""
        ords = np.sort(self.rank[np.flatnonzero(m)])           # na ordem em que saem
        with self._cond:
            base = self._livre
            self._livre += len(ords)

        def recebe(q, bloco):
            if q < len(ords):
                self._guardar(base + q, bloco[:(len(ords) - q) * TAM])
                feito(min(len(bloco) // TAM, len(ords) - q))
        for _ in range(2):
            with _vagas:
                try:
                    n = self._saida(m, threads, cancel, recebe)
                except LeituraIncompleta:
                    n = -1
            if n == len(ords):
                with self._cond:
                    self.lugar[ords] = base + np.arange(len(ords))
                    self._mudou = True
                return
            if self._errado:
                raise self._errado
            if not self._cab or self._mapeado is not None:
                break
            self._cab = b""                                    # a leitura direta falhou: do outro jeito
        raise LeituraIncompleta(f"{self.path}: vieram {n} frames, eram {len(ords)}")

    def _por_faixa(self, ords, cancel, feito):
        """Leitura que não depende dos pacotes: pedaço por pedaço, pelo tempo."""
        juntos = []
        for a, b in _corridas(np.flatnonzero(np.isin(self.origem, ords))):
            if juntos and a - juntos[-1][1] <= 2 * self.fps:   # pedaços quase colados: uma leitura só
                juntos[-1][1] = b
            else:
                juntos.append([a, b])
        for a, b in juntos:
            n = b - a + 1
            with self._cond:
                base = self._livre
                self._livre += n
            t = a / self.fps
            cmd = BASE + ["-skip_loop_filter", "all", "-copyts", "-start_at_zero"]
            cmd += (["-ss", f"{t - 0.5 / self.fps:.6f}"] if a else []) + [
                "-i", self.path, "-an", "-sn", "-dn", "-vf",
                f"fps={self.fps_expr}:start_time={t:.7f}:round=near,{VF}", "-frames:v", str(n),
                "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1"]

            def recebe(q, bloco):
                self._guardar(base + q, bloco)
                feito(len(bloco) // TAM)
            with _vagas:
                try:
                    vieram = _rodar(cmd, recebe, cancel)
                except LeituraIncompleta:
                    vieram = 0
            if not vieram:                                     # nada legível ali: tela preta
                self._guardar(base, bytes(TAM))
                vieram = 1
            q = np.minimum(np.arange(n), vieram - 1)           # frames estragados: repete o último bom
            with self._cond:
                self.lugar[self.origem[a:b + 1]] = base + q
                self._mudou = True

    def _ler_ords(self, ords, cancel, feito, threads=0):
        try:
            if self.pacotes_ok:
                try:
                    self._decodificar(self._mascara(ords), threads, cancel, feito)
                    return
                except LeituraIncompleta:
                    pass                                       # pacotes estragados ou descartados pelo ffmpeg
            self._por_faixa(ords, cancel, feito)
        finally:
            with self._cond:
                self._lendo[ords] = False
                self._cond.notify_all()

    def _faltam(self, ords):
        """(o que ler aqui, o que outra leitura já está trazendo) — e marca o primeiro como em leitura."""
        ords = np.unique(ords)
        with self._cond:
            ords = ords[self.lugar[ords] < 0]
            outra = self._lendo[ords]
            meus, espera = ords[~outra], ords[outra]
            self._lendo[meus] = True
        return meus, espera

    # ------------------------------------------------------------- pedidos prontos
    def ords(self, i0, i1):
        """Imagens dos frames [i0, i1) (o que passa do vídeo é ignorado)."""
        i0, i1 = max(0, int(i0)), min(self.n, int(i1))
        return self.origem[i0:i1] if i1 > i0 else np.zeros(0, np.int64)

    def gop_de(self, i):
        """Índice do GOP que tem o frame i."""
        return int(np.searchsorted(self.kp, self.ordem[self.origem[min(max(int(i), 0), self.n - 1)]], "right")) - 1


def ler(pedidos, cancel=_nada, progress=None):
    """Garante que os frames pedidos estão guardados, lendo o que falta (cada vídeo
    numa passada, os vídeos em paralelo). pedidos: [(Quadros, i0, i1) ou
    (Quadros, índices), ...]. progress(fração do que faltava)."""
    por = {}
    for ped in pedidos:
        q = ped[0]
        if len(ped) == 3:
            o = q.ords(ped[1], ped[2])
        else:
            i = np.asarray(ped[1], np.int64)
            o = q.origem[i[(i >= 0) & (i < q.n)]]
        if len(o):
            por.setdefault(id(q), (q, []))[1].append(o)
    tarefas, espera = [], []
    for q, partes in por.values():
        meus, outros = q._faltam(np.concatenate(partes))
        if len(meus):
            tarefas.append((q, meus))
        if len(outros):
            espera.append((q, outros))
    if tarefas:
        total = max(1, sum(int(q._mascara(o).sum()) if q.pacotes_ok else len(o) for q, o in tarefas))
        if len(tarefas) == 1 and len(tarefas[0][1]) > 3000:    # um vídeo só: duas leituras rendem um pouco mais
            q, o = tarefas[0]
            m = q.kp[np.searchsorted(q.kp, q.ordem[o[len(o) // 2]], "right") - 1]
            tarefas = [(q, x) for x in (o[q.ordem[o] < m], o[q.ordem[o] >= m]) if len(x)]
        lidos, trava = [0], threading.Lock()

        def feito(n):
            with trava:
                lidos[0] += n
                if progress:
                    progress(min(1.0, lidos[0] / total))
        comecou = [False] * len(tarefas)

        def uma(k):
            comecou[k] = True
            tarefas[k][0]._ler_ords(tarefas[k][1], cancel, feito)
        try:
            if len(tarefas) == 1:
                uma(0)
            else:
                with ThreadPoolExecutor(min(MAX_PROC, len(tarefas))) as ex:
                    list(ex.map(uma, range(len(tarefas))))
        finally:                                               # cancelado: libera quem espera pelo que não começou
            for ok, (q, o) in zip(comecou, tarefas):
                if not ok:
                    with q._cond:
                        q._lendo[o] = False
                        q._cond.notify_all()
    for q, o in espera:
        with q._cond:
            while q._lendo[o].any():
                q._cond.wait(0.2)
                cancel()
    if any((q.lugar[o] < 0).any() for q, o in espera):         # a outra leitura foi cancelada
        return ler(pedidos, cancel, progress)
    for q, partes in por.values():
        q._ver(np.concatenate(partes))


class Fila:
    """Os vídeos em português na linha do tempo virtual (sequencia.py): mesmos
    métodos de leitura do Quadros. O vazio entre os arquivos é preto."""

    def __init__(self, quadros, frame0):
        self.q, self.f0 = list(quadros), [int(f) for f in frame0]
        self.fps = self.q[0].fps
        self.n = self.f0[-1] + self.q[-1].n

    def pedir(self, i0, i1):
        """[(Quadros, k0, k1)] dos frames virtuais [i0, i1), para ler()."""
        out = []
        for k, (q, f) in enumerate(zip(self.q, self.f0)):
            a = max(int(i0), f)
            b = min(int(i1), f + q.n, self.f0[k + 1] if k + 1 < len(self.f0) else self.n)
            if b > a:
                out.append((q, a - f, b - f))
        return out

    def arquivo(self, i):
        """Índice do arquivo em que está o frame virtual i (-1 = vazio)."""
        k = int(np.searchsorted(self.f0, int(i), "right")) - 1
        return k if k >= 0 and i < self.f0[k] + self.q[k].n else -1

    def _separar(self, idx):
        idx = np.asarray(idx, np.int64)
        k = np.searchsorted(self.f0, idx, "right") - 1
        return idx, [(x, np.flatnonzero(k == x)) for x in range(len(self.q)) if (k == x).any()]

    def tem(self, idx):
        idx, grupos = self._separar(idx)
        out = np.zeros(len(idx), bool)
        for x, s in grupos:
            out[s] = self.q[x].tem(idx[s] - self.f0[x])
        return out

    def existe(self, idx):
        """Quais frames virtuais são de algum arquivo (fora do vazio e dentro dos vídeos)."""
        idx, grupos = self._separar(idx)
        out = np.zeros(len(idx), bool)
        for x, s in grupos:
            out[s] = (idx[s] >= 0) & (idx[s] - self.f0[x] < self.q[x].n)
        return out

    def pegar(self, idx):
        idx, grupos = self._separar(idx)
        out = np.zeros((len(idx), H, W), np.uint8)
        for x, s in grupos:
            loc = idx[s] - self.f0[x]
            ok = loc < self.q[x].n
            out[s[ok]] = self.q[x].pegar(loc[ok])
        return out

    def frames(self, i0, n, cancel=_nada):
        """Como Quadros.frames, na linha virtual."""
        i0 = max(0, int(i0))
        i1 = min(self.n, i0 + int(n))
        if i1 <= i0:
            return np.zeros((0, H, W), np.uint8)
        ler(self.pedir(i0, i1), cancel)
        return self.pegar(np.arange(i0, i1))

    @property
    def chaves(self):
        return np.concatenate([q.chaves + f for q, f in zip(self.q, self.f0)])

    def gop(self, i):
        """[primeiro, último) frame virtual do GOP em volta do frame virtual i (None no vazio)."""
        k = self.arquivo(i)
        if k < 0:
            return None
        q, f = self.q[k], self.f0[k]
        g = q.gop_de(int(i) - f)
        a, b = int(q.tempo[q.kp[g]]), int(q.tempo[q.kp[g + 1]]) if g + 1 < len(q.kp) else q.n
        return f + max(0, a), f + b


class FilaFps:
    """A Fila quando o português tem outro fps: os frames são contados no fps do ORIGINAL, e o frame
    virtual i é a imagem que o português mostra em i/fps. Assim a comparação rápida trabalha como
    se os dois tivessem o mesmo fps, com até meio frame de diferença.
    Índices inteiros: o instante cai entre dois frames do português, e servem os dois (dois()).
    Índices quebrados: a posição de um clipe já preso à grade do português. Ali o programa de edição
    mostra o frame mais próximo ou o que está no ar, conforme a versão: os dois têm que servir."""

    def __init__(self, quadros, frame0, fps):
        self.pt = Fila(quadros, frame0)                        # os frames de verdade, no fps do português
        self.q, self.fps = self.pt.q, fps
        self.passo = self.pt.fps / fps                         # frames do português por frame do original
        self.n = math.ceil((self.pt.n - 0.5) / self.passo - 1e-9)
        self._ch = self.pt.chaves
        self._gops = np.concatenate([np.clip(q.tempo[q.kp], 0, None) + f for q, f in zip(self.q, self.pt.f0)])

    def dois(self, idx):
        """(frame do português, o outro frame que também vale ou -1) de cada frame virtual."""
        idx = np.asarray(idx)
        x = idx * self.passo
        r = np.floor(x + 0.5).astype(np.int64)
        if idx.dtype.kind == "f":
            v = np.floor(x + 1e-3).astype(np.int64)            # (um milésimo: ver _entrada, na exportação)
            return r, np.where(v == r, -1, v)
        if self.passo > 1:                                     # um quadro-chave vale para o frame virtual mais
            k = np.searchsorted(self._ch, x)                   # perto dele, mesmo que outro esteja uma fração mais perto
            for c in (self._ch[np.maximum(k - 1, 0)], self._ch[np.minimum(k, len(self._ch) - 1)]):
                r = np.where(np.abs(c - x) <= self.passo / 2 + 1e-9, c, r)
        v = np.where(x > r, r + 1, r - 1)                      # (de outro GOP não: ler custa caro)
        longe = np.searchsorted(self._gops, v, "right") != np.searchsorted(self._gops, r, "right")
        return r, np.where((np.abs(x - r) < 1e-6) | longe | ~self.pt.existe(v), -1, v)

    def pedir(self, i0, i1):
        if i1 <= i0:
            return []
        r, v = self.dois(np.array([i0, i1 - 1]))
        f = np.r_[r, v[v >= 0]]
        return self.pt.pedir(int(f.min()), int(f.max()) + 1)

    def arquivo(self, i):
        return self.pt.arquivo(int(self.dois([i])[0][0]))

    def tem(self, idx):
        r, v = self.dois(idx)
        return self.pt.tem(r) & ((v < 0) | self.pt.tem(np.maximum(v, 0)))

    def existe(self, idx):
        r, v = self.dois(idx)
        return self.pt.existe(r) & ((v < 0) | self.pt.existe(np.maximum(v, 0)))

    def pegar(self, idx):
        return self.pt.pegar(self.dois(idx)[0])

    @property
    def chaves(self):
        return np.rint(self._ch / self.passo).astype(np.int64)

    def gop(self, i):
        g = self.pt.gop(int(self.dois([i])[0][0]))
        if g is None:
            return None
        a, b = (max(0, int(f / self.passo) - 2) for f in g)    # o 1º frame virtual que cai em cada ponta
        ra, rb = self.dois(np.arange(a, a + 5))[0], self.dois(np.arange(b, b + 5))[0]
        return a + int(np.argmax(ra >= g[0])), b + int(np.argmax(rb >= g[1]))

    def prender(self, i, o):
        """A posição do clipe que começa no frame i do original, no português em i + o: ele entra num
        frame inteiro do português."""
        return math.floor((i + o) * self.passo + 0.5 + 1e-7) / self.passo - i


def primeiro_frame(t, fps):
    """Frame que o grab entrega primeiro quando se pede o instante t."""
    return max(0, math.ceil(max(0.0, t) * fps - 1e-6))
