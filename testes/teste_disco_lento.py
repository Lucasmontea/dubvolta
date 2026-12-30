"""Testes das leituras que não percorrem o arquivo, para vídeos num disco USB: o índice que sai da lista de quadros-chave
do próprio MKV (quadros.py). (O som, que também se lê aos pedaços, está em teste_encaixe.py.)"""
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import preparo

from teste_chaves import FPS, CasoComCache, gravar
import nucleo
import quadros
import sistema
from sync_engine import Engine
from sistema import subprocess

SOM = ("-f", "lavfi", "-t", "24", "-i", "sine=440", "-c:a", "aac")
MKVMERGE = sistema.mkvmerge() or shutil.which("mkvmerge")
DURAM = [40, 47, 47, 47, 47, 88, 88, 47, 47, 47, 47, 47, 47, 34]        # frames de cada cena: cada corte é um quadro-chave
CENAS = [(cena, k) for cena, n in enumerate(DURAM) for k in range(n)]


def juntar(origem, destino):
    """O MKVToolNix grava o vídeo num MKV, como o usuário faz com cada episódio pronto."""
    subprocess.run([MKVMERGE, "-q", "-o", str(destino), str(origem)], check=True)
    return destino


def na_ordem(v):
    """Todos os frames, lidos pelo ffmpeg do começo ao fim."""
    cru = subprocess.run(quadros.BASE + ["-skip_loop_filter", "all", "-i", str(v), "-an", "-vf", quadros.VF, "-fps_mode", "passthrough",
                                         "-f", "rawvideo", "pipe:1"], capture_output=True).stdout
    return np.frombuffer(cru, np.uint8).reshape(-1, 90, 160)


@unittest.skipUnless(MKVMERGE, "precisa do MKVToolNix instalado")
class IndiceTests(CasoComCache):
    @classmethod
    def setUpClass(cls):
        tmp = preparo.Pasta()
        cls.addClassCleanup(tmp.cleanup)
        cls.fonte = Path(tmp.name) / "fonte.mp4"
        gravar(cls.fonte, CENAS, som=SOM)
        cls.v = juntar(cls.fonte, Path(tmp.name) / "pronto.mkv")
        cls.imagens = na_ordem(cls.v)

    def certo(self, q, idx):
        """Os frames idx de q, contados pelo relógio: neste MKV, como nos episódios prontos, a imagem não começa no zero."""
        self.assertEqual((len(self.imagens), q.n - q.tempo[0]), (720, 720))
        self.assertGreater(q.tempo[0], 0)
        return self.imagens[np.clip(np.asarray(idx) - q.tempo[0], 0, None)]

    def setUp(self):
        super().setUp()
        self.addCleanup(quadros._sem_atalho.clear)

    def abrir(self, v=None, inteiro=False):
        """Quadros do vídeo. inteiro: do jeito antigo, percorrendo o arquivo, num cache só dele."""
        v = v or self.v
        info = nucleo.probe(str(v))
        if not inteiro:
            q = quadros.Quadros(v, info)
        else:
            with patch.object(nucleo, "CACHE", self.pasta / "outro"), patch.object(quadros, "_lista_do_mkv", return_value=None):
                q = quadros.Quadros(v, info)
        self.addCleanup(q.fechar)
        return q

    def test_mesmos_frames_sem_percorrer_o_arquivo(self):
        with patch.object(quadros.Quadros, "_indexar", side_effect=AssertionError("percorreu o arquivo")):
            q = self.abrir()
        velho = self.abrir(inteiro=True)
        self.assertIsNone(velho._mapeado)
        self.assertLess(q._mapeado.sum(), len(q.kp) / 2)      # a maioria dos GOPs ainda não foi procurada
        for nome in ("kp", "fim", "origem", "chave", "adiantado"):
            np.testing.assert_array_equal(getattr(q, nome), getattr(velho, nome), nome)
        np.testing.assert_array_equal(q.chaves, velho.chaves)
        mapeados = q._mapeado.sum()
        for x in (q, velho):
            quadros.ler([(x, x.chaves)])
        self.assertEqual(q._mapeado.sum(), mapeados)          # os quadros-chave não precisam do resto do GOP
        np.testing.assert_array_equal(q.pegar(q.chaves), self.certo(q, q.chaves))
        np.testing.assert_array_equal(q.pos[q.kp], velho.pos[q.kp])
        np.testing.assert_array_equal(q.tam[q.kp], velho.tam[q.kp])
        rng = np.random.default_rng(3)
        for _ in range(12):
            idx, a = np.sort(rng.choice(720, 7, replace=False)), int(rng.integers(0, 690))
            for x in (q, velho):
                quadros.ler([(x, idx), (x, a, a + 25)])
            np.testing.assert_array_equal(q.tem(np.arange(q.n)), velho.tem(np.arange(q.n)))
            np.testing.assert_array_equal(q.pegar(idx), self.certo(q, idx))
            np.testing.assert_array_equal(q.frames(a, 25), self.certo(q, np.arange(a, a + 25)))
        quadros.ler([(q, 0, q.n)])
        self.assertTrue(q._mapeado.all())
        for nome in ("tempo", "pos", "tam", "ordem", "rank"):
            np.testing.assert_array_equal(getattr(q, nome), getattr(velho, nome), nome)

    def test_o_que_ja_se_sabe_do_arquivo_fica_no_cache(self):
        q = self.abrir()
        quadros.ler([(q, q.chaves), (q, 300, 330)])
        lidos, mapeados = q.tem(np.arange(720)), q._mapeado.copy()
        q.fechar()
        with np.load(q._ind) as z:                             # a versão antiga do programa não entende um índice
            self.assertNotIn("pos", z)                         # incompleto: sem este nome, ela percorre o arquivo
        with patch.object(quadros, "_lista_do_mkv", side_effect=AssertionError("abriu o vídeo de novo")), \
                patch.object(quadros.Quadros, "_indexar", side_effect=AssertionError("percorreu o arquivo")):
            q = self.abrir()
        np.testing.assert_array_equal(q._mapeado, mapeados)
        with patch.object(quadros.Quadros, "_saida", side_effect=AssertionError("leu os frames de novo")):
            quadros.ler([(q, q.chaves), (q, 300, 330)])
        np.testing.assert_array_equal(q.tem(np.arange(720)), lidos)
        np.testing.assert_array_equal(q.frames(500, 40), self.certo(q, np.arange(500, 540)))

    def test_arquivo_com_falhas_e_percorrido_inteiro(self):
        buraco, aberto, outro = (self.pasta / x for x in ("buraco.mp4", "aberto.mp4", "outro.mkv"))
        base = ["ffmpeg", "-loglevel", "error", "-y", "-i", str(self.fonte)]
        x264 = ["-c:v", "libx264", "-preset", "veryfast", "-bf", "3"]
        subprocess.run(base + ["-vf", "select='not(between(n,150,152))'", "-fps_mode", "passthrough", *x264, str(buraco)], check=True)
        subprocess.run(base + [*x264, "-x264-params", "open-gop=1:b-adapt=0:keyint=60:min-keyint=60:scenecut=0", str(aberto)], check=True)
        subprocess.run(base + ["-c", "copy", str(outro)], check=True)       # um MKV gravado pelo ffmpeg
        # (o buraco está num GOP que a abertura não olha: quem o denuncia é o total de frames)
        for v in (juntar(buraco, self.pasta / "buraco.mkv"), juntar(aberto, self.pasta / "aberto.mkv"), outro):
            with self.subTest(v.name):
                q, velho = self.abrir(v), self.abrir(v, inteiro=True)
                self.assertIsNone(q._mapeado)
                for nome in ("tempo", "pos", "tam", "chave", "origem"):
                    np.testing.assert_array_equal(getattr(q, nome), getattr(velho, nome), nome)
                np.testing.assert_array_equal(q.frames(130, 60), velho.frames(130, 60))

    def trocado(self):
        """Um MKV em que um pacote está com o tempo do vizinho, num GOP que a abertura não confere: o total continua certo."""
        v, velho = self.pasta / "trocado.mkv", self.abrir(inteiro=True)
        shutil.copy(self.v, v)
        onde = int(velho.pos[velho.kp[3] + 5]) + 1             # depois do nº da faixa vem o tempo, em 2 bytes
        with open(v, "r+b") as f:
            f.seek(onde)
            ms = int.from_bytes(f.read(2), "big", signed=True)
            f.seek(onde)
            f.write((ms + 33).to_bytes(2, "big", signed=True))
        return v

    def mentiroso(self):
        """Um MKV em que a lista de quadros-chave aponta para o lugar errado num ponto que a abertura não confere."""
        v = self.pasta / "mentiroso.mkv"
        shutil.copy(self.v, v)
        with open(v, "r+b") as f:
            faixa, _, _, pontos = quadros._lista_do_mkv(f.fileno())
            f.seek(0)
            b = bytearray(f.read())
            ms, _, dentro = pontos[3]
            t = ms.to_bytes(max(1, (ms.bit_length() + 7) // 8), "big")
            i = b.rindex(b"\xb3" + bytes([128 | len(t)]) + t)  # CueTime desse quadro-chave: um frame depois
            t = (ms + 33).to_bytes(len(t), "big")
            b[i + 2:i + 2 + len(t)] = t
            f.seek(0)
            f.write(b)
        return v

    def test_lista_que_mente_e_descoberta(self):
        v = self.mentiroso()
        q = self.abrir(v)
        self.assertIsNotNone(q._mapeado)                       # na abertura parecia certa
        with self.assertRaises(quadros.IndiceErrado):
            quadros.ler([(q, q.chaves)])
        q.fechar()
        q = self.abrir(v)
        self.assertIsNone(q._mapeado)                          # agora, só percorrendo o arquivo
        quadros.ler([(q, q.chaves)])
        np.testing.assert_array_equal(q.pegar(q.chaves), self.certo(q, q.chaves))

    def test_pacote_fora_do_tempo_e_descoberto(self):
        v = self.trocado()
        q, velho = self.abrir(v), self.abrir(v, inteiro=True)
        self.assertIsNotNone(q._mapeado)
        quadros.ler([(q, q.chaves)])                           # os quadros-chave estão certos
        with self.assertRaises(quadros.IndiceErrado):
            q.frames(135, 45)
        q.fechar()
        q = self.abrir(v)
        self.assertIsNone(q._mapeado)
        np.testing.assert_array_equal(q.tempo, velho.tempo)
        np.testing.assert_array_equal(q.frames(135, 45), velho.frames(135, 45))

    def test_a_comparacao_recomeca_quando_a_lista_mente(self):
        def comparar(v):
            eng = Engine(str(self.fonte), str(v))
            r = eng.run()
            self.assertTrue(eng.rapida)
            return [(s["a0"], s["a1"], s["c"]) for s in r.segments]
        certo = comparar(self.v)
        self.assertGreater(sum(b - a for a, b, _ in certo), 0.98 * 720 / FPS)
        self.assertEqual(comparar(self.mentiroso()), certo)


if __name__ == "__main__":
    unittest.main()
