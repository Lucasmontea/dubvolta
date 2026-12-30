"""Testes da sincronia fina (encaixe.py): a música é a mesma nos dois sons, as vozes não, e o lugar tem que sair com erro de menos
de um milésimo de segundo. Os sons são chiados feitos na hora, com o atraso conhecido."""
import tempfile
import time
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import numpy as np

import preparo
import nucleo
from montagem import NIVEL, ORIGINAL, SR, Montagem, Pedaco
from sistema import subprocess

try:
    import encaixe
except ImportError:
    encaixe = None                                       # (o PyAV só é preciso para o Editor)
SEM_AV = "a sincronia fina precisa do PyAV: python3 -m pip install av"


def chiado(segundos, semente):
    """Um som com começo e fim em toda parte, como música: chiado que sobe e desce de volume."""
    r = np.random.default_rng(semente)
    n = round(segundos * SR)
    x = r.standard_normal(n).astype(np.float32)
    x = np.convolve(x, np.ones(6, np.float32) / 6, "same")                           # (menos agudo)
    pontos = np.arange(0, n + 4800, 4800)
    altura = np.interp(np.arange(n), pontos, r.uniform(.2, 1, len(pontos))).astype(np.float32)
    return x * altura * .2


def atrasado(x, segundos):
    """x a partir de `segundos` antes do começo dele (ou depois, se for menos que zero)."""
    k = round(segundos * SR)
    return np.concatenate([np.zeros(k, np.float32), x]) if k >= 0 else x[-k:]


def gravar(arq, x, direito=None):
    """direito: o outro canal, se não for igual ao primeiro."""
    with wave.open(str(arq), "wb") as w:
        w.setnchannels(2), w.setsampwidth(2), w.setframerate(SR)
        w.writeframes((np.clip(np.stack([x, x if direito is None else direito], 1), -1, 1) * 32000).astype("<i2").tobytes())
    return str(arq)


@unittest.skipUnless(encaixe, SEM_AV)
class NaPasta(unittest.TestCase):
    def setUp(self):
        pasta = preparo.Pasta()
        self.addCleanup(pasta.cleanup)
        self.d = Path(pasta.name)
        self.enterContext(patch.object(nucleo, "CACHE", self.d / "cache"))


class Musica(NaPasta):
    DUR = 60

    @classmethod
    def setUpClass(cls):
        cls.musica, cls.vozes = chiado(cls.DUR + 5, 1), [chiado(cls.DUR + 5, k) for k in (2, 3)]

    def original(self, ganho=1.0):
        return gravar(self.d / "original.wav", ((self.musica + self.vozes[0]) * ganho)[:self.DUR * SR])

    def portugues(self, musica, nome="pt.wav", entra=0.0):
        n = min(len(musica), len(self.vozes[1]))
        return gravar(self.d / nome, atrasado(musica[:n] + self.vozes[1][:n], entra))

    def medir(self, original, *pecas, dur=None, **k):
        return encaixe.analisar(original, 0, dur or self.DUR, [encaixe.Peca(*p) for p in pecas], **k)

    def test_acha_o_lugar(self):
        """Com vozes diferentes tão altas quanto a música, e o vídeo em português começando 10 s antes."""
        org = self.original()
        for atraso in (-.122, .0033, .145):
            pt = self.portugues(atrasado(self.musica, atraso), f"{atraso}.wav", entra=10)
            r = self.medir(org, (5.0, 55.0, pt, 0, 15.0))
            (a, z, d, como), = r["pecas"][0]
            self.assertEqual((a, z, como), (5, 55, "musica"))
            self.assertAlmostEqual(d, atraso, delta=.0005)

    def test_com_as_falas_bem_mais_altas_que_a_musica(self):
        """As falas ficam no meio do estéreo, e a música dos lados: é por eles que se acha o lugar."""
        outra, n = chiado(self.DUR + 5, 4), self.DUR * SR
        for atraso in (.037, -.1204):
            sons = [(falas[:n] * 4, m[:n] * .5, o[:n] * .5) for falas, m, o in (
                (self.vozes[0], self.musica, outra), (self.vozes[1], atrasado(self.musica, atraso), atrasado(outra, atraso)))]
            org, pt = (gravar(self.d / f"{k}{atraso}.wav", (f + e) * .3, (f + d) * .3) for k, (f, e, d) in enumerate(sons))
            (_, _, d, como), = self.medir(org, (5.0, 55.0, pt, 0, 5.0))["pecas"][0]
            self.assertEqual(como, "musica")
            self.assertAlmostEqual(d, atraso, delta=.0005)

    def test_o_som_muda_de_lugar_no_meio(self):
        k = 30 * SR
        pt = self.portugues(np.concatenate([atrasado(self.musica, .02)[:k], atrasado(self.musica, -.052)[k:]]))
        r = self.medir(self.original(), (2.0, 58.0, pt, 0, 2.0))
        antes, depois = r["pecas"][0]
        self.assertAlmostEqual(antes[2], .02, delta=.0005)
        self.assertAlmostEqual(depois[2], -.052, delta=.0005)
        self.assertAlmostEqual(antes[1], 30, delta=.4)
        self.assertEqual((antes[0], antes[1], depois[1]), (2, depois[0], 58))

    def test_uma_musica_fora_do_lugar_nao_leva_as_falas_com_ela(self):
        """Uma trilha que a dublagem pôs 124 ms depois, por 8 s, e volta: as falas não saíram do lugar."""
        m, a, z = self.musica.copy(), 25 * SR, 33 * SR
        m[a:z] = atrasado(self.musica, .124)[a:z]
        r = self.medir(self.original(), (0.0, 60.0, self.portugues(atrasado(m, .03)), 0, 0.0))
        self.assertEqual(len(r["pecas"][0]), 1)
        self.assertAlmostEqual(r["pecas"][0][0][2], .03, delta=.0005)

    def test_sem_musica_igual_vale_o_que_o_resto_do_video_diz(self):
        org, outra = self.original(), self.portugues(chiado(65, 9), "outra.wav")
        pt = self.portugues(np.concatenate([atrasado(self.musica, .08)[:40 * SR], chiado(25, 8)]))
        r = self.medir(org, (0.0, 38.0, pt, 0, 0.0), (42.0, 50.0, pt, 0, 42.0), (50.0, 58.0, outra, 0, 50.0))
        self.assertEqual([x[0][3] for x in r["pecas"]], ["musica", "video", "nada"])
        self.assertAlmostEqual(r["pecas"][1][0][2], .08, delta=.0005)
        self.assertEqual(r["pecas"][2][0][2], 0, "sem nada em que se apoiar, o som fica junto com a imagem")

    def test_um_episodio_pronto_se_mede_por_dentro(self):
        """Uma cena de 3 s que não bate com nada aqui, tirada de um arquivo com as duas faixas de som."""
        a, b = self.portugues(atrasado(self.musica, .09)), self.original()
        mkv = str(self.d / "pronto.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", a, "-i", b, "-map", "0:a", "-map", "1:a", "-c:a", "flac", mkv], check=True)
        outro = gravar(self.d / "episodio.wav", chiado(20, 7))
        r = self.medir(outro, (4.0, 7.0, mkv, 0, 30.0), dur=20)
        (_, _, d, como), = r["pecas"][0]
        self.assertEqual(como, "dentro")
        self.assertAlmostEqual(d, .09, delta=.0005)

    def test_os_niveis_dos_dois(self):
        """O original 6 dB mais baixo, e um lugar sem português: o volume dele também fica guardado."""
        r = self.medir(self.original(.5), (0.0, 30.0, self.portugues(self.musica), 0, 0.0))
        og, pt = (np.array(x) / 10 for x in r["niveis"])
        k = round(28 / NIVEL)
        self.assertAlmostEqual(np.median(pt[1:k] - og[1:k]), 6, delta=.6)
        self.assertTrue((og[1:-3] > -60).all())
        self.assertTrue((pt[round(33 / NIVEL):] < -90).all())

    def test_o_cache(self):
        org, pt = self.original(), self.portugues(atrasado(self.musica, .05))
        r = self.medir(org, (5.0, 55.0, pt, 0, 5.0))
        with patch.object(encaixe, "_analisar", side_effect=AssertionError("leu de novo")):
            self.assertEqual(self.medir(org, (5.0, 55.0, pt, 0, 5.0)), r)
            with self.assertRaises(AssertionError):
                self.medir(org, (5.0, 54.0, pt, 0, 5.0))

    def test_cancelar(self):
        with self.assertRaises(encaixe.Parou):
            self.medir(self.original(), (0.0, 60.0, self.portugues(self.musica), 0, 0.0), parar=lambda: True)
        self.assertEqual(list(self.d.glob("cache/*")), [], "nada pela metade fica guardado")

    def test_dois_pedidos_iguais_medem_uma_vez_so(self):
        org, pt, vezes, de_verdade = self.original(), self.portugues(self.musica), [], encaixe._analisar

        def devagar(*a):
            vezes.append(1)
            time.sleep(.3)
            return de_verdade(*a)
        with patch.object(encaixe, "_analisar", devagar), ThreadPoolExecutor(2) as ex:
            a, b = ex.map(lambda _: self.medir(org, (5.0, 55.0, pt, 0, 5.0)), range(2))
        self.assertEqual((len(vezes), a), (1, b))

    def test_le_so_o_que_a_timeline_usa(self):
        """O disco pode ser lento: de cada vídeo, só o pedaço que entrou, com uma folga."""
        org, pt, lidas = self.original(), self.portugues(self.musica), {}

        class Conta(encaixe.Fluxo):
            def __init__(s, path, faixa, amostra, *a, **k):
                super().__init__(path, faixa, amostra, *a, **k)
                s.nome = Path(path).name

            def ler(s, n):
                lidas[s.nome] = lidas.get(s.nome, 0) + n / SR
                return super().ler(n)
        with patch.object(encaixe, "Fluxo", Conta):
            self.medir(org, (20.0, 32.0, pt, 0, 20.0), dur=33)
        self.assertLess(lidas["pt.wav"], 16)
        self.assertLess(lidas["original.wav"], 36, "o original inteiro (33 s): o volume dele conta também onde não há português")

    def test_da_montagem_ate_o_som_final(self):
        """Tudo junto: o som que a montagem toca bate com o do original, com a sincronia fina, e sem ela não."""
        import tocador
        m = Montagem(self.original(), [self.portugues(atrasado(self.musica, .1))], 25, self.DUR * 25,
                     [Pedaco(0, 700, 0, 0.0), Pedaco(700, 800, ORIGINAL, 28.0), Pedaco(800, 1500, 0, 32.0)],
                     tem={ORIGINAL: self.DUR, 0: self.DUR + 5})
        self.assertTrue(m.falta_medir())
        m.saber(*m.medir())
        self.assertFalse(m.falta_medir())
        for liga, certo in ((True, 0), (False, .1)):
            m.ligar(encaixa=liga)
            mesa = tocador.Mesa(m, 10 * SR)
            x = mesa.proximo(6 * SR).mean(0)[::3]
            mesa.fechar()
            z = encaixe._curva((self.musica + self.vozes[0])[11 * SR:15 * SR:3], x[:5 * encaixe.HZ + 8000])
            self.assertAlmostEqual(encaixe._pico(z)[0] / encaixe.HZ - 1, certo, delta=.001)


class Passagens(NaPasta):
    """Aos 20 s uma música morre e outra começa. No português faltam os últimos 150 ms da primeira: de um lado do corte a segunda
    começa cedo demais, e do outro ela começaria de novo."""
    FALTA, FPS = .15, 25

    @classmethod
    def setUpClass(cls):
        cls.a, cls.b, cls.falas = chiado(20, 1), chiado(25, 2), [chiado(46, k) * .4 for k in (3, 4)]
        k = round(.4 * SR)
        cls.a[-k:] *= np.linspace(1, 0, k, dtype=np.float32) ** 2
        for f in cls.falas:
            f[19 * SR:21 * SR] = 0                       # (e ninguém fala bem ali)

    def dois(self, *partes, original=None):
        """(original, português), cada um com as falas dele. partes: o som do português."""
        x, y = np.concatenate(original or [self.a, self.b]), np.concatenate(partes)
        return [gravar(self.d / f"{nome}.wav", s + f[:len(s)]) for nome, s, f in zip(("original", "pt"), (x, y), self.falas)]

    def montar(self, *pedacos, arquivos=None):
        org, pt = arquivos or self.dois(self.a[:round((20 - self.FALTA) * SR)], self.b)
        return Montagem(org, [pt], self.FPS, 40 * self.FPS, [Pedaco(*x) for x in pedacos], tem={ORIGINAL: 45.0, 0: 44.8})

    def no_silencio(self, m):
        """O que se ouve: a primeira música até onde o português tem ela, e a segunda desde o começo, uma vez só."""
        (cala, volta), = m.silencios()
        self.assertAlmostEqual(cala, 20 - self.FALTA, delta=.025)
        self.assertAlmostEqual(volta, 20, delta=.025)
        antes, depois = m.sons()
        meio = lambda x: (x[0] + x[1]) / 2 / SR                                        # noqa: E731
        self.assertAlmostEqual(meio(antes.desce), cala, places=3)
        self.assertAlmostEqual(meio(depois.sobe), volta, places=3)
        for s, base in ((antes, 0), (depois, -self.FALTA)):
            self.assertAlmostEqual((s.entra - s.a) / SR, base, delta=.0005)

    def test_o_corte_vai_para_o_silencio(self):
        m = self.montar((0, 505, 0, 0.0), (505, 985, 0, 505 / 25 - self.FALTA))
        self.assertEqual(m.saber(*m.medir()), (1, 0))
        self.assertTrue(496 <= m.pedacos[0].fim == m.pedacos[1].ini <= 500, m.pedacos)
        self.no_silencio(m)
        self.assertFalse(m.mexida or m._voltar or m.melhores())

    def test_no_meio_de_um_pedaco(self):
        m = self.montar((0, 985, 0, 0.0))
        self.assertEqual(m.saber(*m.medir()), (0, 0))
        self.no_silencio(m)

    def test_numa_que_a_pessoa_editou_o_corte_fica(self):
        m = self.montar((0, 505, 0, 0.0), (505, 985, 0, 505 / 25 - self.FALTA))
        m.mexida = True
        self.assertEqual((m.saber(*m.medir()), m.pedacos[0].fim), ((0, 0), 505))
        (corte, novo), = m.melhores().items()
        self.assertEqual((corte, m.ao_silencio(505), m.pedacos[0].fim), (505, novo, novo))
        self.no_silencio(m)
        self.assertTrue(m.desfazer())
        self.assertEqual((m.pedacos[0].fim, m.melhores()), (505, {505: novo}))

    def test_mexer_antes_da_medida_nao_prende_os_cortes(self):
        """No episódio 6 de Red Valley a pessoa completou o começo antes de o som acabar de ser medido, e os cortes em que ela não
        tinha tocado ficaram fora do lugar, com a música repetida."""
        import tempfile
        pedacos = (25, 505, 0, 1.0), (505, 985, 0, 505 / 25 - self.FALTA)
        inteira = self.montar(*pedacos)
        inteira.saber(*inteira.medir())
        certo = inteira.pedacos[0].fim
        self.assertNotEqual(certo, 505)
        for nome, fazer in (("completar", lambda m: m.completar_tudo()), ("nome", lambda m: m.dela())):
            with self.subTest(nome):
                m = self.montar(*pedacos)
                deu = m.medir()
                fazer(m)
                arq = Path(tempfile.mkdtemp(dir=self.d)) / "m.json"
                m.guardar(arq)
                self.assertEqual((m.crus, Montagem.ler(arq).crus, m.copia().crus), (m.crus,) * 3)
                self.assertEqual(m.saber(*deu), (1, 0))
                self.assertEqual((next(p.fim for p in m.pedacos if p.fonte == 0), m.melhores(), m.crus), (certo, {}, set()))
                if m.desfazer():
                    self.assertEqual([(p.ini, p.fim) for p in m.pedacos], [(25, certo), (certo, 985)])
                    self.assertTrue(m.refazer())
                    self.assertEqual(m.pedacos[1].fim, certo)
                self.assertEqual(m.saber(*deu), (0, 0), "medida outra vez, o que é da pessoa fica")

    def test_o_corte_que_a_pessoa_moveu_antes_da_medida_fica(self):
        m = self.montar((0, 505, 0, 0.0), (505, 985, 0, 505 / 25 - self.FALTA))
        deu = m.medir()
        m._mudar(lambda: m._levar(1, 510))
        self.assertEqual((m.saber(*deu), m.pedacos[0].fim), ((0, 0), 510))

    def test_o_fade_posto_antes_da_medida_vai_com_o_corte(self):
        m = self.montar((0, 505, 0, 0.0), (505, 985, 0, 505 / 25 - self.FALTA))
        deu = m.medir()
        m._mudar(lambda: m.fades.update({505: (5, 5)}))
        self.assertEqual(m.saber(*deu), (1, 0))
        self.assertEqual(m.fades, {m.pedacos[0].fim: (5, 5)})
        m.desfazer()
        self.assertEqual((m.fades, m.pedacos[0].fim < 505), ({}, True))

    def test_um_trecho_repetido_nao_toca_duas_vezes(self):
        """O vídeo repete 120 ms no meio de uma música, e a imagem cortou 8 frames depois disso. Em volta da repetição os dois lados
        tocam o mesmo: o corte vai para lá, e a música não para."""
        x = chiado(45, 1)
        arquivos = self.dois(x[:20 * SR], x[round(19.88 * SR):], original=[x])
        m = self.montar((0, 508, 0, 0.0), (508, 985, 0, 508 / 25 + .12), arquivos=arquivos)
        self.assertEqual(m.saber(*m.medir()), (1, 0))
        self.assertTrue(19.88 * 25 - .5 <= m.pedacos[0].fim <= 500.5, m.pedacos)
        self.assertEqual(m.silencios(), [])

    def test_um_buraco_em_que_o_portugues_continua(self):
        """A imagem não bateu por 1 s. Se o som é o mesmo, ele não para; se é outro, o buraco fica para a pessoa."""
        pedacos = (0, 400, 0, 0.0), (425, 985, 0, 17.0)
        m = self.montar(*pedacos, arquivos=self.dois(self.a, self.b))
        self.assertEqual((m.saber(*m.medir()), m.buracos()), ((0, 1), [(985, 1000)]))
        m = self.montar(*pedacos, arquivos=self.dois(self.a[:16 * SR], chiado(1, 9), self.a[17 * SR:], self.b))
        self.assertEqual((m.saber(*m.medir()), m.buracos()), ((0, 0), [(400, 425), (985, 1000)]))

    def test_a_musica_que_nao_para_no_corte(self):
        """Nos créditos a imagem fica parada, e a comparação pode cair segundos adiante. A música que vem da cena diz o lugar, mesmo
        que uma vinheta cubra o começo dela."""
        x, y = np.concatenate([self.a, self.b]), np.concatenate([self.a, self.b])
        y[20 * SR:23 * SR] += chiado(3, 9)               # (sem falas por cima)
        org, pt = (gravar(self.d / f"{k}.wav", s) for k, s in enumerate((x, atrasado(y, .03))))
        m = self.montar((0, 500, 0, 0.0), (500, 985, 0, 23.9), arquivos=(org, pt))
        m.saber(*m.medir())
        self.assertAlmostEqual(m.atrasos(m.pedacos[1])[0][1], .03 - 3.9, delta=.001)
        self.assertAlmostEqual((m.sons()[-1].entra - m.sons()[-1].a) / SR, .03, delta=.001)

    def abertura(self, corte, imagem=lambda t: .08 * ((t >= 15) + (t >= 26))):
        """Uma abertura de 15 a 26 s que entra 2 quadros fora, e o que vem depois dela mais 2. A comparação pôs um corte só, no meio.
        imagem(segundo): quanto a do português está adiante ali."""
        x = chiado(45, 1)
        arquivos = self.dois(x[:15 * SR], x[round(14.92 * SR):26 * SR], x[round(25.92 * SR):], original=[x])
        m = self.montar((0, corte, 0, 0.0), (corte, 985, 0, corte / 25 + .16), arquivos=arquivos)
        m.mapa = [(0, t + .5, imagem(t + .5)) for t in range(39)] if imagem else []
        return m

    def test_um_corte_no_meio_da_musica_vai_para_onde_o_som_muda(self):
        """No episódio 1 de Red Valley o corte caiu 6 s depois do começo da abertura, em cima da música, e a pessoa levou ele para lá."""
        for corte, certo in ((500, 375), (610, 650)):                 # (dos dois lados da abertura, o mais perto)
            with self.subTest(corte):
                m = self.abertura(corte)
                self.assertEqual(m.saber(*m.medir()), (1, 0))
                a, b = m.pedacos
                self.assertTrue(a.fim == b.ini and abs(a.fim - certo) <= 3, m.pedacos)
                sons = [(m.seg(certo) if k else 0.0, base) for i in range(2) for k, (_, base) in enumerate(m.toca(i)[0])]
                self.assertEqual(len(sons), 3)                        # o som muda nos dois lados da abertura, e só ali
                for t, base in ((7, 0), (20, .08), (32, .16)):
                    i = int(m.seg(b.ini) <= t)
                    self.assertAlmostEqual([x for s, x in m.toca(i)[0] if s <= t][-1], base, delta=.0005)
                self.assertFalse(m.mexida or m._voltar or m.melhores())

    def test_quando_o_corte_a_toa_fica(self):
        """Fica se a imagem do português pioraria, se não se sabe dela, e se a pessoa já mexeu na timeline."""
        for nome, m in (("imagem", self.abertura(500, lambda t: .16 * (t >= 20))), ("sem mapa", self.abertura(500, None)),
                        ("dela", self.abertura(500))):
            with self.subTest(nome):
                m.mexida = nome == "dela"
                self.assertEqual((m.saber(*m.medir()), m.pedacos[0].fim, m.melhores()), ((0, 0), 500, {}))
                self.assertAlmostEqual(m.toca(1)[0][0][1], .08, delta=.0005)             # (e o som está certo do mesmo jeito)

    def test_o_mesmo_som_uma_fracao_de_amostra_adiante(self):
        """Lido com meia amostra de erro, o mesmo som continua o mesmo: no episódio 9 de Red Valley, sem isto, a música dos créditos
        parecia outra."""
        x, outro = np.random.default_rng(1).standard_normal((2, 5 * encaixe.HZ))
        f = np.fft.rfft(x)
        for d in (0, .3, .5, -.5, 1.5):
            y = np.fft.irfft(f * np.exp(-2j * np.pi / len(x) * np.arange(len(f)) * d))
            with self.subTest(d):
                self.assertGreater(encaixe._identicos(x, y).min(), .98)
        self.assertLess(encaixe._identicos(x, outro).max(), .1)


@unittest.skipUnless(encaixe, SEM_AV)
class Emendas(NaPasta):
    """Um capítulo feito de partes, como os desses serviços: 5 s pretos, quadros-chave num ritmo só, e em cada emenda ele quebra e entra
    um pacote de som a mais."""
    PARTES, HZ = (63.3, 41.1, 52.3), 44100

    def capitulo(self, mudo=5.0):
        with ThreadPoolExecutor(3) as ex:
            list(ex.map(lambda k: subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=64x36:r=30:d={self.PARTES[k]}", "-c:v", "libx264",
                 "-preset", "ultrafast", "-g", "15", "-keyint_min", "15", "-sc_threshold", "0", "-bf", "0", str(self.d / f"{k}.mp4")],
                check=True), range(3)))
        (self.d / "lista.txt").write_text("".join(f"file '{k}.mp4'\n" for k in range(3)))
        total, onde, t = sum(self.PARTES), [], 0
        x = np.random.default_rng(5).standard_normal(round(total * self.HZ)).astype(np.float32) * .1
        x[:round((mudo + .058) * self.HZ)] = 0
        for n, p in enumerate(self.PARTES[:-1], 1):
            t += p
            onde.append(t)
            i = round((t + .057 + n * 1024 / self.HZ) * self.HZ)
            x[i - round(.045 * self.HZ):i] = 0                       # (o silêncio entre uma parte e outra)
        with wave.open(str(self.d / "som.wav"), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(self.HZ)
            w.writeframes((x * 32000).astype("<i2").tobytes())
        cap = self.d / f"capitulo {mudo}.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-i", str(self.d / "lista.txt"), "-i", str(self.d / "som.wav"),
                        "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", str(cap)], check=True)
        return cap, onde

    def test_le_o_atraso_de_cada_parte(self):
        cap, onde = self.capitulo()
        d = encaixe.degraus(cap)
        self.assertEqual(len(d), 3)
        for (t, atraso), certo, n in zip(d, [0, *onde], range(3)):
            self.assertAlmostEqual(t, certo, delta=.04)
            self.assertAlmostEqual(atraso, .057 + n * 1024 / self.HZ, places=4)
        copia = cap.with_name(f"{cap.stem}_fps23.976_0123456789ab.mkv")          # com outro fps, os quadros-chave são outros: vale a fonte
        copia.touch()
        with patch.object(encaixe, "_degraus", side_effect=AssertionError("leu de novo")):
            self.assertEqual(encaixe.degraus(cap), d)
            self.assertEqual(encaixe.degraus(copia), d)

    def test_um_video_qualquer_nao_e_um_capitulo(self):
        """O ritmo dos quadros-chave também pode quebrar noutros vídeos: sem os 5 s mudos do começo, não é um capítulo."""
        cap, _ = self.capitulo(mudo=0.0)
        self.assertEqual(encaixe.degraus(cap), [])

    def test_as_emendas_valem_mais_que_a_musica(self):
        """As peças de um capítulo levam o atraso da parte delas, e a sobra é do som do original."""
        P = lambda a, z, entra: encaixe.Peca(a, z, "cap", 0, entra)                    # noqa: E731
        T = lambda p, onde: [encaixe.Trecho(p.t0, p.t1, onde, 50, 20, 1)]             # noqa: E731
        pecas = [P(0, 40, 100), P(40, 80, 900), P(80, 120, 1500)]
        escada = {("cap", 0): [(0.0, .057), (800, .08), (1400, .103)]}
        r = encaixe.decidir(pecas, {k: T(p, d + .035) for k, (p, d) in enumerate(zip(pecas, (.057, .08, .103)))}, escada, {},
                            np.zeros((0, 3)), 120)
        self.assertEqual([x[0][2:] for x in r["pecas"]], [[.057, "emenda"], [.08, "emenda"], [.103, "emenda"]])
        self.assertEqual(r["original"], [[0, .035]])


if __name__ == "__main__":
    unittest.main()
