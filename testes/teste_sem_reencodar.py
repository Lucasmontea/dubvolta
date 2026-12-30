"""Testes da exportação sem reencodar: os pacotes do vídeo chegam iguais ao arquivo final, cada pedaço cai no lugar, a emenda
com o que foi refeito não estala, e o que não dá para copiar é dito com o motivo."""
import json
import unittest
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

import numpy as np

import preparo
import sistema
from montagem import FAIXA, ORIGINAL, SR, Montagem, Pedaco
from teste_tocador import SEM_AV, som, tocador
from sistema import subprocess

if tocador:
    import av
    import sem_reencodar as sr
FPS = Fraction(24)


def musica(seg, semente, hz=SR):
    """Um som que nunca se repete, com graves, agudos e pausas: dois canais parecidos, mas não iguais."""
    rng = np.random.default_rng(semente)
    t, x = np.arange(int(seg * hz)) / hz, np.zeros((2, int(seg * hz)))
    for _ in range(14):
        f, g, fase = rng.uniform(90, 5000), rng.uniform(.2, 1), rng.uniform(0, 6, 2)
        passeio = np.interp(t, np.linspace(0, seg, int(seg * 3)), rng.uniform(.8, 1.25, int(seg * 3)))
        forte = np.interp(t, np.linspace(0, seg, int(seg * 5)), rng.uniform(0, 1, int(seg * 5)) ** 2)
        volta = 2 * np.pi * np.cumsum(f * passeio) / hz
        x += g * forte * np.sin(volta + fase[:, None])
    x += .02 * rng.standard_normal(x.shape)
    return (x / np.abs(x).max() * .7).astype(np.float32)


def gravar(arq, x, *opcoes, hz=SR, codec="aac"):
    p = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "f32le", "-ar", str(hz), "-ac", str(len(x)), "-i", "pipe:0",
                        "-c:a", codec, *opcoes, str(arq)], input=x.T.astype(np.float32).tobytes(), capture_output=True)
    return p.returncode == 0


def pacotes(arq):
    with av.open(str(arq)) as a:
        s = a.streams.audio[0]
        return [(float(p.pts * p.time_base), bytes(p)) for p in a.demux(s) if p.size]


def atraso(x, y, folga=2400):
    """Quantas amostras y está atrasado em relação a x."""
    n = 2 ** int(np.ceil(np.log2(x.shape[1] + 2 * folga)))
    c = np.fft.irfft(np.fft.rfft(y.mean(0), n) * np.conj(np.fft.rfft(x.mean(0), n)))
    return int(np.argmax(np.concatenate([c[-folga:], c[:folga]]))) - folga


@unittest.skipUnless(tocador, SEM_AV)
class SemReencodar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pasta = preparo.Pasta()
        cls.addClassCleanup(pasta.cleanup)
        cls.d = Path(pasta.name)
        cls.pt, cls.orig = musica(24, 1), musica(20, 2)
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "testsrc2=s=64x36:r=24:d=20", "-f", "f32le", "-ar",
                        str(SR), "-ac", "2", "-i", "pipe:0", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "flac",
                        str(cls.d / "Original.mkv")], input=cls.orig.T.tobytes(), check=True)
        gravar(cls.d / "PT.m4a", cls.pt, "-b:a", "192k")

    def setUp(self):
        self.saida = self.d / "saida.mka"
        self.addCleanup(self.saida.unlink, missing_ok=True)

    def montar(self, *fontes, pedacos=None, veloc=1.0, fades=()):
        """0 a 4 s do original, e daí em diante o português, com um corte em 11 s em que ele pula 2 s."""
        fr = lambda s: round(s * FPS)                                          # noqa: E731
        ps = pedacos or [(0, 4, ORIGINAL, 0), (4, 11, 0, 1.0), (11, 20, 0, 3.0)]
        return Montagem(self.d / "Original.mkv", [self.d / f for f in fontes or ("PT.m4a",)], FPS, 480,
                        [Pedaco(fr(a), fr(z), f, float(a + mais), *resto) for a, z, f, mais, *resto in ps],
                        {fr(c): (12, 12) for c in fades}, {k: 24.0 for k in range(-1, len(fontes or "1"))}, veloc=veloc)

    def gerar(self, m, **k):
        return sr.gerar(m, self.saida, **k)

    def emendas(self, m):
        """(erro, som) de cada bloco do arquivo final contra a mistura perfeita, em dB, só onde há som."""
        plano, x = sr.Plano(m), None
        mi = sr._Mistura(plano)
        x = np.clip(mi.ler(0, plano.k * plano.n), -1, 1)
        mi.fechar()
        d = subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.saida), "-f", "f32le", "-"], capture_output=True).stdout
        y = np.frombuffer(d, np.float32).reshape(-1, len(x)).T[:, :x.shape[1]]
        e, s = (((v ** 2).mean(0).reshape(-1, plano.n).mean(1)) for v in (y - x, x))
        ouve = s > 1e-6
        ouve[0] = False                                      # (nenhum AAC faz inteiro o primeiro bloco de um arquivo)
        return 10 * np.log10(np.maximum(e[ouve], 1e-20) / s[ouve])


class Copia(SemReencodar):
    def test_os_pacotes_chegam_iguais_e_em_fila(self):
        f = self.gerar(self.montar(fades=(4,)))
        eram, sao = {d for _, d in pacotes(self.d / "PT.m4a")}, pacotes(self.saida)
        iguais = np.mean([d in eram for _, d in sao])
        self.assertAlmostEqual(iguais, 15.5 / 20, delta=.02)
        self.assertAlmostEqual(f.parte, iguais, delta=.01)
        t = np.array([t for t, _ in sao])
        self.assertLess(np.abs(np.diff(t) - 1024 / SR).max(), 5e-5 if sistema.mkvmerge() else 1.1e-3, "um atrás do outro, sem folga nem salto")
        self.assertTrue(0 <= t[0] < 1024 / SR + .001)
        self.assertAlmostEqual(t[-1] + 1024 / SR, 20, delta=1024 / SR)
        with av.open(str(self.saida)) as a:
            s = a.streams.audio[0]
            self.assertEqual((s.metadata.get("title"), s.codec_context.name, s.codec_context.sample_rate), (FAIXA, "aac", SR))
        self.assertLess(abs(f.fora), .1)

    def test_cada_pedaco_no_lugar(self):
        for mais in (0, .004, .0093, .0171):
            m = self.montar(pedacos=[(0, 4, ORIGINAL, 0), (4, 11, 0, 1 + mais), (11, 20, 0, 3.0)])
            f = self.gerar(m)
            y = som(self.saida)
            self.assertEqual(atraso(self.orig[:, SR:3 * SR], y[:, SR:3 * SR]), 0, "o que é refeito fica no lugar exato")
            for a, de in ((5, 6 + mais), (12, 15)):
                fora = atraso(self.pt[:, round(de * SR):][:, :5 * SR], y[:, a * SR:(a + 5) * SR])
                self.assertLessEqual(abs(fora), 1024 * .5 + 50, "o copiado, a menos de meio pacote")
                self.assertLessEqual(abs(fora) / SR, f.erro + .0005)

    def test_a_emenda_nao_estala(self):
        for codec in ("aac", "aac_at"):                      # um de cada tipo de janela
            nome = f"emenda_{codec}.m4a"
            if not gravar(self.d / nome, self.pt, "-b:a", "192k", codec=codec):
                continue
            with self.subTest(codec):
                m = self.montar(nome, fades=(4,))
                f = self.gerar(m)
                self.assertGreater(f.parte, .74)
                self.assertLess(self.emendas(m).max(), -20)

    def test_corte_no_mesmo_lugar_nao_se_refaz(self):
        m = self.montar(pedacos=[(0, 8, 0, 1.0), (8, 14, 0, 1.0007), (14, 20, 0, 1.0)])
        self.assertEqual(len(m.sons()), 3)
        plano = sr.Plano(m)
        self.assertEqual(len(plano.pecas), 1, "a grade já arredonda: é o mesmo som sem parar")
        self.assertGreater(self.gerar(m).parte, .99)

    def test_so_se_refaz_o_que_precisa(self):
        m = self.montar(pedacos=[(0, 3, ORIGINAL, 0), (3, 8, 0, 1.0), (9, 14, 0, 1.0, 4.0), (14, 20, 0, 1.0)], fades=(3,))
        f = self.gerar(m)
        self.assertAlmostEqual(f.refeito["original"], 2.5, delta=.1)
        self.assertAlmostEqual(f.refeito["volume"], 5, delta=.1)
        self.assertLess(f.refeito["corte"], 1.4)
        self.assertAlmostEqual(f.mudo, 1, delta=.1)
        self.assertAlmostEqual(f.copiado + sum(f.refeito.values()) + f.mudo, 20, delta=.05)
        y = som(self.saida)
        self.assertLess(np.abs(y[:, round(8.1 * SR):round(8.9 * SR)]).max(), 1e-3)

    def test_o_relogio_que_pula(self):
        """Nos vídeos baixados em partes, o relógio dá um salto em cada emenda. O pedaço continua no lugar depois dele."""
        pulo, de = 1088, self.d / "PT.m4a"
        with av.open(str(de)) as a, av.open(str(self.d / "pulo.mkv"), "w") as b:
            s = a.streams.audio[0]
            o = b.add_stream_from_template(s)
            for p in a.demux(s):
                if p.size:
                    if p.pts * p.time_base >= 9:
                        p.pts += pulo
                        p.dts = p.pts
                    p.stream = o
                    b.mux(p)
        m = self.montar("pulo.mkv", pedacos=[(0, 4, ORIGINAL, 0), (4, 20, 0, 1.0)])
        f = self.gerar(m)
        self.assertGreater(f.parte, .98 * 16 / 20)
        y = som(self.saida)
        for a, fora in ((5, 0), (12, pulo)):
            d = atraso(self.pt[:, (a + 1) * SR - fora:][:, :3 * SR], y[:, a * SR:(a + 3) * SR])
            self.assertLessEqual(abs(d), 1024 * .62 + 60, a)

    def test_o_ts(self):
        """Num .ts, cada pacote de AAC traz um cabeçalho, que não vai para o arquivo final."""
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(self.d / "PT.m4a"), "-c", "copy", str(self.d / "PT.ts")], check=True)
        self.assertGreater(self.gerar(self.montar("PT.ts")).parte, .79)
        eram = {d for _, d in pacotes(self.d / "PT.m4a")}
        self.assertGreater(np.mean([d in eram for _, d in pacotes(self.saida)]), .79)

    def test_taxa_baixa_continua_aac_comum(self):
        gravar(self.d / "mono22.m4a", musica(24, 1, 22050).mean(0, keepdims=True), "-b:a", "64k", hz=22050)
        f = self.gerar(self.montar("mono22.m4a"))
        with av.open(str(self.saida)) as a:
            cc = a.streams.audio[0].codec_context
            self.assertEqual((cc.sample_rate, cc.channels, f.formato), (22050, 1, "AAC mono de 22,05 kHz"))
        self.assertGreater(f.parte, .75)

    def test_dolby(self):
        x = np.repeat(self.pt, 3, 0) * np.array([1, 1, .8, .1, .5, .5], np.float32)[:, None]
        gravar(self.d / "dolby.mkv", x, "-b:a", "448k", "-dialnorm", "-24", codec="ac3")
        f = self.gerar(self.montar("dolby.mkv"))
        ps = [d for _, d in pacotes(self.saida)]
        self.assertEqual({len(d) for d in ps}, {1792}, "o que é refeito tem o mesmo tamanho dos outros")
        self.assertEqual({sr._volume_da_fala("ac3", d) for d in ps}, {-24}, "e o mesmo aviso de volume, que as TVs seguem")
        self.assertEqual(f.formato, "Dolby Digital 5.1 de 48 kHz")
        self.assertGreater(f.parte, .75)
        gravar(self.d / "mais.mkv", x, "-b:a", "448k", "-dialnorm", "-22", codec="eac3")
        self.assertEqual(sr._volume_da_fala("eac3", pacotes(self.d / "mais.mkv")[3][1]), -22)

    def test_os_dois_cabecalhos_do_aac(self):
        asc = bytes.fromhex("1190")
        self.assertEqual(sr._do_asc(asc), (2, 3, 2))
        quadro = sr._com_adts(b"x" * 300, sr._do_asc(asc))
        self.assertEqual((len(quadro), sr._do_adts(quadro)), (307, asc))
        self.assertEqual(sr._do_adts(b"\0" * 9), b"")

    def test_o_nome_da_faixa_e_o_idioma_sao_os_do_outro_jeito_de_gerar(self):
        """Com e sem o MKVToolNix instalado, com o nome de sempre e com outro."""
        for mkvmerge in {sistema.mkvmerge(), None}:
            for k in ({}, dict(nome="TV: 1 = 2")):
                with self.subTest(mkvmerge, **k), patch.object(sistema, "mkvmerge", lambda: mkvmerge):
                    f, diz = self.gerar(self.montar(), **k), []
                    self.assertLess(abs(f.fora), 1)
                    tocador.gerar(self.montar(), self.d / "outro.mka", **k)
                    for arq in (self.saida, self.d / "outro.mka"):
                        with av.open(str(arq)) as a:
                            s = a.streams.audio[0]
                            diz.append((s.metadata.get("title"), s.metadata.get("language"), bool(s.disposition & s.disposition.default)))
                        if mkvmerge:
                            q = json.loads(subprocess.run([mkvmerge, "-J", arq], capture_output=True).stdout)
                            diz[-1] += tuple(q["tracks"][0]["properties"][x] for x in ("track_name", "language_ietf"))
                    self.assertEqual(diz[0], diz[1])
                    self.assertEqual(diz[0][:3], (k.get("nome", FAIXA), "por", True))
                    self.assertEqual(diz[0][3:], (k.get("nome", FAIXA), "pt-BR") if diz[0][3:] else ())


class NaoDa(SemReencodar):
    def nao(self, m, *diz):
        with self.assertRaises(sr.NaoDa) as c:
            self.gerar(m)
        for x in diz:
            self.assertIn(x, str(c.exception))
        self.assertFalse(self.saida.exists())

    def test_sem_portugues(self):
        self.nao(self.montar(pedacos=[(0, 20, ORIGINAL, 0)]), "nenhum pedaço em português")

    def test_outra_velocidade(self):
        self.nao(self.montar(veloc=1.0427), "outra velocidade")

    def test_volume_mudado_em_tudo(self):
        m = self.montar()
        m.pedacos = [replace(p, ganho=2.0) if p.fonte >= 0 else p for p in m.pedacos]
        self.nao(m, "volume mudado")

    def test_outros_formatos(self):
        feitos = 0
        for nome, codec, opcoes, diz in (("mp3.mkv", "libmp3lame", (), "MP3"), ("opus.mkv", "libopus", (), "Opus"),
                                         ("som.mkv", "flac", (), "FLAC"),
                                         ("he.m4a", "aac_at", ("-profile:a", "4", "-b:a", "64k"), "HE-AAC")):
            if gravar(self.d / nome, self.pt, *opcoes, codec=codec):
                with self.subTest(nome):
                    feitos += 1
                    self.nao(self.montar(nome), nome, f"está em {diz}")
        self.assertTrue(feitos)

    def test_um_dos_videos_em_outro_formato(self):
        """O que manda é o formato de quem toca mais; o resto é refeito nele."""
        gravar(self.d / "outro.mkv", self.pt, codec="flac")
        f = self.gerar(self.montar("PT.m4a", "outro.mkv", pedacos=[(0, 12, 0, 1.0), (12, 20, 1, 1.0)]))
        self.assertAlmostEqual(f.refeito["formato"], 8, delta=.1)
        self.assertAlmostEqual(f.parte, .6, delta=.02)


class NadaPelaMetade(SemReencodar):
    def restos(self):
        return [x.name for x in self.d.iterdir() if x.name.startswith(".")]

    def test_cancelar(self):
        self.saida.write_bytes(b"o de antes")
        for quantas in (0, 2, 5):
            vezes = iter(range(quantas))
            with self.assertRaises(tocador.Parou):
                sr.gerar(self.montar(), self.saida, cancelar=lambda: next(vezes, None) is None)
            self.assertEqual((self.saida.read_bytes(), self.restos()), (b"o de antes", []))

    def test_video_que_sumiu(self):
        with self.assertRaisesRegex(tocador.SemVideo, "sumiu.mp4"):
            self.gerar(self.montar("sumiu.mp4"))
        self.assertEqual((self.saida.exists(), self.restos()), (False, []))

    def test_confere_antes_de_entregar(self):
        certo = tocador._embalar

        def estraga(cru, mka, *a, **k):
            dados = bytearray(Path(cru).read_bytes())
            dados[len(dados) // 2] ^= 0x10
            Path(cru).write_bytes(dados)
            certo(cru, mka, *a, **k)
        with patch.object(tocador, "_embalar", estraga), self.assertRaisesRegex(RuntimeError, "não ficou igual"):
            self.gerar(self.montar())
        self.assertEqual((self.saida.exists(), self.restos()), (False, []))


if __name__ == "__main__":
    unittest.main()
