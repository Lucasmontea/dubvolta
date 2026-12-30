"""Testes do tocador do Editor: cada som no lugar exato, a imagem do frame certo, e o arquivo que ele gera. Nada se ouve: o
volume fica em zero."""
import itertools
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import numpy as np

import preparo
import nucleo
import sistema
from montagem import FAIXA, ORIGINAL, SR, Montagem, Pedaco, curva
from sistema import subprocess

try:
    import tocador
except ImportError:
    tocador = None                                       # (o PyAV só é preciso para o Editor)
SEM_AV = "o Editor precisa do PyAV: python -m pip install av"
W, H = 160, 90


def videos(d):
    """Um original de 20 s e dois vídeos em português de 30 s. O som é um chiado, diferente em cada um: num tom puro não dá
    para medir o lugar, porque um ciclo é igual ao outro."""
    def um(nome, seg, semente):
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", f"testsrc2=s={W}x{H}:r=30000/1001:d={seg}",
                        "-f", "lavfi", "-i", f"anoisesrc=d={seg}:c=pink:r={SR}:seed={semente}:a=0.4", "-c:v", "libx264", "-preset",
                        "ultrafast", "-g", "60", "-c:a", "aac", "-b:a", "192k", "-ac", "2", str(Path(d) / nome)], check=True)
    with ThreadPoolExecutor(3) as ex:
        list(ex.map(um, ("Original.mp4", "PT 1.mkv", "PT 2.mkv"), (20, 30, 30), (7, 11, 23)))


def montagem(d, buraco=False):
    d = Path(d)
    ps = [Pedaco(0, 200, 0, 5.0), Pedaco(200, 260, ORIGINAL, 200 * 1001 / 30000), Pedaco(260, 599, 1, 12.0)]
    return Montagem(d / "Original.mp4", [d / "PT 1.mkv", d / "PT 2.mkv"], "30000/1001", 599, [p for p in ps if not buraco or p.fonte != ORIGINAL],
                    tem={ORIGINAL: 20.0, 0: 30.0, 1: 30.0})


def som(arq):
    """O som inteiro, lido pelo ffmpeg, com o silêncio que há antes dele no relógio do arquivo."""
    comeca = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=start_time", "-of", "csv=p=0", str(arq)],
                            capture_output=True, text=True).stdout.strip().strip(",")
    x = subprocess.run(["ffmpeg", "-v", "error", "-i", str(arq), "-map", "0:a:0", "-ar", str(SR), "-ac", "2", "-f", "f32le", "-"],
                       capture_output=True).stdout
    return np.pad(np.frombuffer(x, np.float32).reshape(-1, 2).T, ((0, 0), (round(float(comeca) * SR), 0)))


def esperar(ate, s=8):
    fim = time.monotonic() + s
    while time.monotonic() < fim:
        if r := ate():
            return r
        time.sleep(.01)
    raise AssertionError(f"não aconteceu em {s} s")


@unittest.skipUnless(tocador, SEM_AV)
class ComVideos(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pasta = preparo.Pasta()
        cls.addClassCleanup(pasta.cleanup)
        cls.d = Path(pasta.name)
        videos(cls.d)
        cls.sons = {ORIGINAL: som(cls.d / "Original.mp4"), 0: som(cls.d / "PT 1.mkv"), 1: som(cls.d / "PT 2.mkv")}

    def setUp(self):
        cache = preparo.Pasta()                      # (o desenho do som vai para o cache: não o da pessoa)
        self.addCleanup(cache.cleanup)
        self.enterContext(patch.object(nucleo, "CACHE", Path(cache.name)))

    def parecido(self, a, b, tol=2e-3):
        self.assertLess(np.abs(a - b).max(), tol)


class Biblioteca(ComVideos):
    def test_o_registro_dela_fica_desligado(self):
        """Com o registro do PyAV ligado, em qualquer nível, um vídeo fechado na hora errada congelava a janela para sempre."""
        self.assertIsNone(tocador.av.logging.get_level())


class Mistura(ComVideos):
    def test_cada_pedaco_na_amostra_certa(self):
        m = montagem(self.d)
        mesa = tocador.Mesa(m)
        self.addCleanup(mesa.fechar)
        tudo = np.concatenate([mesa.proximo(SR // 3) for _ in range(59)], 1)
        for p in m.pedacos:
            a, z = m.amostra(p.ini) + 500, min(m.amostra(p.fim) - 500, tudo.shape[1])
            e = round(p.entra * SR) + 500
            self.parecido(tudo[:, a:z], self.sons[p.fonte][:, e:e + z - a])

    def test_comecar_do_meio_da_no_mesmo(self):
        m = montagem(self.d)
        m.por_fades()
        inteira, meio = tocador.Mesa(m), tocador.Mesa(m, 6 * SR)
        self.addCleanup(inteira.fechar)
        self.addCleanup(meio.fechar)
        inteira.proximo(6 * SR)
        self.parecido(inteira.proximo(4 * SR), meio.proximo(4 * SR))

    def test_o_fade_tem_a_curva_de_3_db(self):
        m = montagem(self.d)
        m.por_fades(30, [260])
        a, z = m.amostra(245), m.amostra(275)
        mesa = tocador.Mesa(m, a)
        self.addCleanup(mesa.fechar)
        x = (np.arange(z - a) + .5) / (z - a)
        some = self.sons[ORIGINAL][:, a:z] * curva(1 - x)                               # (o original está no lugar dele)
        e = round(12.0 * SR) - (m.amostra(260) - a)
        self.parecido(mesa.proximo(z - a), some + self.sons[1][:, e:e + z - a] * curva(x))

    def test_buraco_e_silencio_e_volume(self):
        m = montagem(self.d, buraco=True)
        m.volume(0, -6)
        mesa = tocador.Mesa(m, m.amostra(100))
        self.addCleanup(mesa.fechar)
        x = mesa.proximo(m.amostra(262) - m.amostra(100))
        e = round(5.0 * SR) + m.amostra(100)
        self.parecido(x[:, :SR], self.sons[0][:, e:e + SR] * 10 ** (-6 / 20))
        a = m.amostra(100)
        self.assertFalse(x[:, m.amostra(200) - a + 300:m.amostra(260) - a - 300].any())

    def test_as_duas_faixas_juntas(self):
        m = montagem(self.d)
        mesa = tocador.Mesa(m, SR, ("original", "portugues"))
        self.addCleanup(mesa.fechar)
        e = round(5.0 * SR) + SR
        self.parecido(mesa.proximo(SR), self.sons[ORIGINAL][:, SR:2 * SR] + self.sons[0][:, e:e + SR])

    def test_video_que_sumiu(self):
        m = montagem(self.d)
        m.pts[0] = str(self.d / "não existe.mkv")
        with self.assertRaisesRegex(tocador.SemVideo, "não existe.mkv"):              # gravando, isso é um erro
            mesa = tocador.Mesa(m)
            self.addCleanup(mesa.fechar)
            mesa.proximo(SR)
        faltou = []                                                                    # tocando, ele só fica mudo
        mesa = tocador.Mesa(m, falta=faltou.append)
        self.addCleanup(mesa.fechar)
        self.assertFalse(mesa.proximo(SR).any())
        self.assertEqual(faltou, [m.pts[0]])


class Figura(ComVideos):
    def quadro(self, arq, n):
        """O frame n deste arquivo, lido pelo ffmpeg."""
        x = subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.d / arq), "-vf", f"select=eq(n\\,{n}),scale={W}:{H}", "-frames:v", "1",
                            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
        return np.frombuffer(x, np.uint8).reshape(H, W, 3).astype(int)

    def certo(self, im, arq, n):
        """A imagem é a do frame n, e não a do vizinho."""
        im = np.asarray(im)[..., :3].astype(int)
        d = {k: np.abs(im - self.quadro(arq, k)).mean() for k in (n - 1, n, n + 1)}
        self.assertEqual(min(d, key=d.get), n, d)
        self.assertLess(d[n], 4)

    def test_o_frame_certo_de_cada_faixa(self):
        m = montagem(self.d)
        t = tocador.Tocador(m, (W, H), ver=("original", "portugues"))
        self.addCleanup(t.fechar)
        for f, arq, n in ((100, "PT 1.mkv", 250), (300, "PT 2.mkv", 400), (101, "PT 1.mkv", 251)):
            t.ir(f)
            for nome, a, k in (("original", "Original.mp4", f), ("portugues", arq, n)):
                q = esperar(lambda: t.imagens[nome].pegar(f))
                self.assertEqual(q[0], f)
                self.certo(q[1], a, k)

    def test_onde_nao_ha_portugues(self):
        """Com duas telas, a do português fica preta; com uma, aparece o original que está embaixo."""
        t = tocador.Tocador(montagem(self.d), (W, H), ver=("portugues",))
        self.addCleanup(t.fechar)
        t.ir(230)
        self.assertEqual(esperar(lambda: t.imagens["portugues"].pegar(230)), (230, None))
        t.ver(("portugues",), fundo=True)
        self.certo(esperar(lambda: (q := t.imagens["portugues"].pegar(230)) and q[1] is not None and q)[1], "Original.mp4", 230)

    def test_a_faixa_escondida_nao_e_lida(self):
        t = tocador.Tocador(montagem(self.d), (W, H), ver=("original",))
        self.addCleanup(t.fechar)
        with patch.object(t.imagens["portugues"], "_procurar", side_effect=AssertionError("leu a imagem escondida")):
            t.ir(100)
            esperar(lambda: t.imagens["original"].pegar(100))
        self.assertIsNone(t.imagens["portugues"].video)

    def test_tocar_sem_som_no_alto_falante(self):
        t = tocador.Tocador(montagem(self.d), (W, H), avisar=lambda e: erros.append(e), ver=("original", "portugues"))
        self.addCleanup(t.fechar)
        erros, vistos = [], {"original": [], "portugues": []}
        t.volume(0.0)
        t.ir(180)                                                                      # (passa pela troca de 200 e pela de 260)
        t.tocar()
        fim = time.monotonic() + 4
        while time.monotonic() < fim and t.onde() < 280 and not erros:
            for nome, im in t.imagens.items():
                if q := im.pegar(t.onde()):
                    vistos[nome].append(q[0])
            time.sleep(.004)
        if erros and isinstance(erros[0], tocador.SemSaida):
            self.skipTest("este computador está sem saída de som")
        self.assertEqual(erros, [])
        t.parar()
        self.assertGreaterEqual(t.onde(), 280)
        self.assertFalse(t.tocando)
        for nome, v in vistos.items():                                                 # (de 200 a 260 não há português)
            self.assertEqual(v, sorted(v), nome)
            self.assertGreater(len(v), dict(original=60, portugues=25)[nome], f"{nome}: a imagem ficou para trás do som")

    def test_miniaturas(self):
        m, chegou = montagem(self.d), threading.Event()
        minis = tocador.Miniaturas(m, chegou.set, (48, 27))
        self.addCleanup(minis.fechar)
        self.assertEqual(minis.pegar(0, 6.0, 6.5), (None, False))
        minis.esperar(True)                                                            # enquanto toca, ela espera
        minis.pedir([(0, 6.0, 6.5)])
        self.assertFalse(chegou.wait(.3))
        minis.esperar(False)
        self.assertTrue(chegou.wait(5))
        im, certa = minis.pegar(0, 6.0, 6.5)
        self.assertEqual((im.shape, certa), ((27, 48, 3), True))

    def test_desenho_do_som(self):
        m = montagem(self.d)
        ondas = tocador.Ondas(m)
        self.addCleanup(ondas.fechar)
        ondas.pedir([(0, 5.0, 9.0)])
        x = esperar(lambda: (q := ondas.pegar(0, 5.0, 9.0, 100)).min() >= 0 and list(q))
        self.assertEqual(len(x), 100)
        self.assertGreater(min(x), 0)                                                  # (-1 é o que ainda não foi lido)
        ondas.guardar()
        self.assertTrue(esperar(lambda: [f.suffix for f in nucleo.CACHE.iterdir()] == [".onda"]))   # (quem leu também grava)
        self.assertEqual(nucleo.clear_cache()[0], 1, "o Apagar cache deixou o desenho do som para trás")

    def test_o_que_uma_timeline_leu_serve_para_a_outra(self):
        """A outra tem os mesmos vídeos em outra ordem, e um deles a outra velocidade."""
        m, chegou = montagem(self.d), threading.Event()
        outra = Montagem(m.original, [m.pts[1], m.pts[0]], m.rate, m.dur, tem={ORIGINAL: 20.0, 0: 30.0, 1: 30.0}, velocs={0: 0.96})
        ondas, minis = tocador.Ondas(m), tocador.Miniaturas(m, chegou.set, (48, 27))
        self.addCleanup(ondas.fechar)
        self.addCleanup(minis.fechar)
        ondas.pedir([(0, 5.0, 9.0), (1, 5.0, 9.0)])
        x = esperar(lambda: (q := ondas.pegar(0, 5.0, 9.0, 100)).min() >= 0 and list(q))
        minis.pedir([(0, 6.0, 6.5)])
        self.assertTrue(chegou.wait(5))
        for y in (ondas, minis):
            y.trocar(outra)
        self.assertEqual(list(ondas.pegar(1, 5.0, 9.0, 100)), x)
        self.assertTrue((ondas.pegar(0, 5.0, 9.0, 100) == -1).all(), "a outra velocidade é outro desenho")
        self.assertTrue(minis.pegar(1, 6.0, 6.5)[1])
        self.assertEqual(minis.pegar(0, 6.0, 6.5), (None, False))

    def test_trocar_no_meio_da_leitura_nao_perde_nada(self):
        """O que ainda não tinha sido lido para a de antes é pedido de novo quando ela volta."""
        m = montagem(self.d)
        ondas = tocador.Ondas(m)
        self.addCleanup(ondas.fechar)
        tudo = [(k, 0, 30.0) for k in (0, 1)] + [(ORIGINAL, 0, 20.0)]
        ondas.pedir(tudo)
        ondas.trocar(m.copia())
        ondas.pedir(tudo)
        esperar(lambda: all(ondas.pegar(k, 0, z, 300).min() >= 0 for k, _, z in tudo))
        self.assertEqual(esperar(lambda: not ondas.falta and 1), 1)

    def test_o_tocador_passa_de_uma_para_outra(self):
        m, outra = montagem(self.d), montagem(self.d, buraco=True)
        outra.pts.reverse()
        erros = []
        t = tocador.Tocador(m, (W, H), avisar=erros.append, ver=("original", "portugues"))
        self.addCleanup(t.fechar)
        t.volume(0.0)
        t.ir(100)
        a = esperar(lambda: (q := t.imagens["portugues"].pegar(100)) and q[0] == 100 and q[1])
        t.tocar()
        esperar(lambda: t.onde() > 110 or erros)
        if erros and isinstance(erros[0], tocador.SemSaida):
            self.skipTest("este computador está sem saída de som")
        t.trocar(outra)
        self.assertEqual((t.tocando, t.onde()), (False, 0))
        t.ir(100)
        b = esperar(lambda: (q := t.imagens["portugues"].pegar(100)) and q[0] == 100 and q[1])
        self.assertEqual(a.tobytes(), b.tobytes(), "(os dois vídeos de teste têm a mesma imagem: o que muda é o som)")
        t.ir(230)
        self.assertTrue(esperar(lambda: (q := t.imagens["portugues"].pegar(230)) and q[0] == 230 and q[1] is None and "vazio"))
        t.tocar()
        esperar(lambda: t.onde() > 240)

    def test_cada_video_na_sua_velocidade(self):
        """Um trecho trazido de uma timeline em que o português corre a 96%: o som e a imagem são os de lá."""
        m, de = montagem(self.d), montagem(self.d)
        de.veloc = 0.96
        m.trazer(de, 300, 500)
        sons = {}
        for nome, x in (("m", m), ("de", de)):
            mesa = tocador.Mesa(x, x.amostra(350))
            sons[nome] = mesa.proximo(SR)
            mesa.fechar()
        np.testing.assert_array_equal(sons["m"], sons["de"])
        trechos = []
        for x in (m, de):
            t = tocador.Tocador(x, (W, H))
            self.addCleanup(t.fechar)
            trechos.append(next(q for q in t._trechos() if q[0] <= 350 < q[1]))
        self.assertEqual([(q[2], q[4], round(q[3] - q[0] * 1001 / 30000, 6)) for q in trechos[:1]],
                         [(q[2], q[4], round(q[3] - q[0] * 1001 / 30000, 6)) for q in trechos[1:]])

    def test_a_capa_da_lista(self):
        im = tocador.capa(self.d / "Original.mp4", (64, 36))
        self.assertEqual((im.size, im.mode), ((64, 36), "RGB"))
        self.assertGreater(np.asarray(im).std(), 10)


class Gerar(ComVideos):
    def setUp(self):
        super().setUp()
        pasta = preparo.Pasta()
        self.addCleanup(pasta.cleanup)
        self.saida = Path(pasta.name) / "Original (áudio sincronizado).mka"

    def test_formato_nome_idioma_e_lugar(self):
        """AAC de 48 kHz em 320 kbps, com o nome da faixa e em português, no lugar exato. Com e sem o MKVToolNix instalado."""
        m = montagem(self.d)
        m.por_fades()
        for mkvmerge, nome in ((sistema.mkvmerge(), ()), (None, ()), (sistema.mkvmerge(), ("TV: 1 = 2",)),
                               (None, ("TV: 1 = 2",))):
            with self.subTest(mkvmerge, nome=nome), patch.object(sistema, "mkvmerge", lambda: mkvmerge):
                andou = []
                fora = tocador.gerar(m, self.saida, andou.append, lambda: False, *nome)
                self.assertLess(abs(fora), 1)
                self.assertEqual((andou, andou[-1] > .99), (sorted(andou), True))
                q = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,sample_rate,channels:stream_tags=title,language",
                                    "-of", "default=nw=1", str(self.saida)], capture_output=True, text=True).stdout.lower()
                titulo = f"tag:title={(*nome, FAIXA)[0].lower()}\n"
                for x in ("codec_name=aac", "sample_rate=48000", "channels=2", titulo, "tag:language=por"):
                    self.assertIn(x, q)
                x = som(self.saida)
                self.assertLess(abs(x.shape[1] / SR - m.dur * 1001 / 30000), .05)
                for p in m.pedacos:                                                    # e uma leitura à parte, pedaço por pedaço
                    a, e, n = m.amostra(p.ini) + SR // 2, round(p.entra * SR) + SR // 2, SR
                    quer, tem = self.sons[p.fonte][0, e:e + n], x[0, a - 480:a + n + 480]
                    k = int(np.argmax([np.dot(quer, tem[j:j + n]) for j in range(961)]))
                    self.assertLessEqual(abs(k - 480), 48, f"o pedaço de {p.ini} saiu {(k - 480) / 48:+.1f} ms fora do lugar")
                self.assertEqual([x.name for x in self.saida.parent.iterdir()], [self.saida.name])

    def test_cancelar_nao_deixa_resto_nem_estraga_o_de_antes(self):
        self.saida.write_bytes(b"o de antes")
        voltas = []
        with self.assertRaises(tocador.Parou):
            tocador.gerar(montagem(self.d), self.saida, cancelar=lambda: voltas.append(1) or len(voltas) > 3)
        self.assertEqual([x.name for x in self.saida.parent.iterdir()], [self.saida.name])
        self.assertEqual(self.saida.read_bytes(), b"o de antes")

    def test_percebe_o_som_fora_do_lugar(self):
        """A conferência do fim mede de verdade: 20 ms a mais no arquivo são descontados; se nem assim ele fica no lugar, ela diz."""
        embalar = tocador._embalar
        for cresce, sobra in ((0, 0), (20, 20)):
            erro = itertools.count(20, cresce)                                         # o mesmo erro sempre, ou um que aumenta
            with self.subTest(sobra), patch.object(tocador, "_embalar", lambda a, b, atraso, **k: embalar(a, b, atraso - next(erro), **k)):
                self.assertAlmostEqual(tocador.gerar(montagem(self.d), self.saida), sobra, delta=1)

    def test_video_sumido_nao_gera_arquivo_mudo(self):
        m = montagem(self.d)
        m.pts[1] = str(self.d / "sumiu.mkv")
        with self.assertRaises(tocador.SemVideo):
            tocador.gerar(m, self.saida)
        self.assertEqual(list(self.saida.parent.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
