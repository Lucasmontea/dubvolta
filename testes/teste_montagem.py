"""Testes das contas do Editor (montagem.py): cortar, completar com o original, fades e desfazer, sem abrir vídeo nenhum."""
import random
import unittest
from pathlib import Path
from unittest.mock import patch

import preparo
import montagem as modulo
from montagem import ORIGINAL, SR, Montagem, Pedaco, curva


def montagem(**k):
    """1000 frames: um buraco no começo (0-30) e outro no meio (400-460); de 700 em diante, outro vídeo em português."""
    return Montagem("/x/Original.mp4", ["/x/PT 1.mkv", "/x/PT 2.mkv"], "30000/1001", 1000,
                    [Pedaco(30, 400, 0, 5.0), Pedaco(460, 700, 0, 30.0), Pedaco(700, 1000, 1, 12.0)],
                    tem={ORIGINAL: 60.0, 0: 60.0, 1: 60.0}, **k)


class Faixas(unittest.TestCase):
    def lista(self, m):
        return [(p.ini, p.fim, p.fonte) for p in m.pedacos]

    def test_buracos_e_cortes(self):
        m = montagem()
        self.assertEqual(m.buracos(), [(0, 30), (400, 460)])
        self.assertEqual((m.buraco_em(410), m.buraco_em(100)), ((400, 460), None))
        self.assertEqual(m.cortes(), {700: 2})
        self.assertEqual(m.do_original(), [(0, 1000)])

    def test_cortar_o_original_e_descer_o_pedaco(self):
        """O pedido: cortar do original o trechinho que falta, e completar o português com ele."""
        m = montagem()
        self.assertTrue(m.cortar(400) and m.cortar(460))
        self.assertEqual(m.do_original(), [(0, 400), (400, 460), (460, 1000)])
        self.assertTrue(m.completar(400, 460))
        self.assertEqual(self.lista(m), [(30, 400, 0), (400, 460, ORIGINAL), (460, 700, 0), (700, 1000, 1)])
        desceu = m.pedacos[1]
        self.assertAlmostEqual(desceu.entra, 400 * 1001 / 30000, msg="o som do original tem que ser o daquele lugar")
        self.assertEqual(m.do_original(), [(0, 400), (460, 1000)], "o que desceu não está mais na faixa do original")
        self.assertEqual(m.buracos(), [(0, 30)])
        self.assertTrue(m.apagar(1))                                   # arrastar de volta para cima
        self.assertEqual((m.buraco_em(400), m.original_em(410)), ((400, 460), (400, 460)))

    def test_cortar_so_uma_das_faixas(self):
        m = montagem()
        self.assertTrue(m.cortar(200, original=False))
        self.assertEqual((m.cortes_a, sorted(m.cortes())), (set(), [200, 700]))
        self.assertTrue(m.cortar(200, a2=False))
        self.assertEqual(m.cortes_a, {200})
        self.assertFalse(m.cortar(200), "já está cortado nas duas")

    def test_um_corte_no_mesmo_som_nao_muda_o_que_se_ouve(self):
        m = montagem()
        antes = m.sons()
        m.cortar(200)
        self.assertEqual(m.sons(), antes)
        self.assertEqual(m.emendas(), [700], "o fade em todos os cortes não entra no meio do mesmo som")
        self.assertTrue(m.juntar(200))
        self.assertEqual(self.lista(m), self.lista(montagem()))
        self.assertFalse(m.juntar(700), "ali o som muda: os dois pedaços não viram um")

    def test_completar_por_cima_do_portugues(self):
        m = montagem()
        m.completar(100, 160)
        self.assertEqual(self.lista(m)[:3], [(30, 100, 0), (100, 160, ORIGINAL), (160, 400, 0)])
        self.assertAlmostEqual(m.pedacos[2].entra, 5.0 + 130 * 1001 / 30000, msg="o português depois dele saiu do lugar")

    def test_completar_tudo(self):
        m = montagem()
        self.assertEqual(m.completar_tudo(), 2)
        self.assertEqual(m.buracos(), [])
        m.desfazer()
        self.assertEqual(len(m.buracos()), 2)

    def test_aparar_nao_tira_o_som_do_lugar(self):
        m = montagem()
        lugar = lambda p: p.entra - p.ini * 1001 / 30000               # noqa: E731
        certo = [lugar(p) for p in m.pedacos]
        m.aparar(2, 0, 650)                                            # o corte entre os dois vídeos anda 50 frames
        self.assertEqual(self.lista(m)[1:], [(460, 650, 0), (650, 1000, 1)])
        m.aparar(0, 1, 5000)                                           # e uma ponta só vai até o pedaço seguinte
        self.assertEqual(self.lista(m)[0], (30, 460, 0))
        for p, c in zip(m.pedacos, certo):
            self.assertAlmostEqual(lugar(p), c)

    def test_a_ponta_nao_passa_do_som_que_o_arquivo_tem(self):
        m = montagem()
        m.tem[0] = 5.0 + 380 * 1001 / 30000                            # o arquivo acaba 10 frames depois do pedaço
        self.assertEqual(m.limites(0, 1), (32, 410))

    def test_deslizar_e_volume(self):
        m = montagem()
        m.deslizar(1, 0.1)                                             # tocar mais tarde = entrar antes no arquivo
        self.assertAlmostEqual(m.pedacos[1].entra, 29.9)
        m.completar(400, 460)
        self.assertFalse(m.deslizar(1, 0.1), "o original já está no lugar dele")
        m.volume(1, -3)
        self.assertAlmostEqual(m.sons()[1].ganho, 10 ** (-3 / 20))

    def test_frestas_somem_ao_nascer(self):
        m = Montagem("/x/o", ["/x/p"], 25, 300, [Pedaco(2, 100, 0, 5.0), Pedaco(103, 200, 0, 20.0), Pedaco(204, 300, 0, 30.0)],
                     tem={0: 60.0})._tapar_frestas()
        self.assertEqual(self.lista(m), [(0, 103, 0), (103, 200, 0), (204, 300, 0)])
        self.assertAlmostEqual(m.pedacos[0].entra, 5.0 - 2 / 25)


class Fades(unittest.TestCase):
    def test_a_curva_e_de_3_db(self):
        """Fade Cruzado −3 dB: dois sons iguais somados dão −3 dB no meio."""
        self.assertAlmostEqual(20 * __import__("math").log10(2 * curva(.5)), -3.01, places=2)
        self.assertEqual((curva(0), curva(1)), (0, 1))

    def test_tirar_um_so(self):
        m = montagem()
        m.completar_tudo()
        self.assertEqual(m.por_fades(), (4, 0))
        self.assertEqual(set(m.fades), {30, 400, 460, 700})
        self.assertEqual(m.tirar_fades([460]), 1)
        self.assertEqual(set(m.fades), {30, 400, 700})
        m.desfazer()
        self.assertEqual(set(m.fades), {30, 400, 460, 700})
        self.assertEqual(m.tirar_fades(), 4)

    def test_fica_no_meio_do_corte(self):
        m = montagem()
        m.por_fades(30)
        self.assertEqual(m.fades, {700: (15, 15)})
        some, aparece = m.sons()[-2:]
        self.assertEqual(some.desce, aparece.sobe)
        self.assertEqual((some.z, aparece.a), (m.amostra(715), m.amostra(685)))
        self.assertEqual(aparece.entra, round(12.0 * SR) - (m.amostra(700) - m.amostra(685)), "o som saiu do lugar para caber o fade")

    def test_dois_fades_num_pedaco_curto_nao_se_encontram(self):
        m = Montagem("/x/o", ["/x/p"], 30, 300, [Pedaco(0, 100, 0, 5.0), Pedaco(100, 116, 0, 50.0), Pedaco(116, 300, 0, 80.0)], tem={0: 200.0})
        m.por_fades(30)
        self.assertEqual(m.fades, {100: (8, 8), 116: (8, 8)})

    def test_sem_som_sobrando_o_fade_fica_de_um_lado_so(self):
        m = Montagem("/x/o", ["/x/p", "/x/q"], 30, 300, [Pedaco(0, 100, 0, 5.0), Pedaco(100, 300, 1, 0.0)], tem={0: 100.0, 1: 100.0})
        m.por_fades(30)
        self.assertEqual(m.fades, {100: (0, 30)}, "o segundo vídeo começa ali: não há som dele antes do corte")
        m = Montagem("/x/o", ["/x/p", "/x/q"], 30, 300, [Pedaco(0, 100, 0, 0.0), Pedaco(100, 300, 1, 0.0)], tem={0: 100 / 30, 1: 100.0})
        self.assertEqual(m.por_fades(30), (0, 1))

    def test_o_fade_anda_com_o_corte_e_some_com_ele(self):
        m = montagem()
        m.por_fades()
        m.aparar(2, 0, 720)
        self.assertEqual(set(m.fades), {720})
        m.apagar(1)
        self.assertEqual(m.fades, {})


class DeUmaParaOutra(unittest.TestCase):
    """Copiar um trecho de uma timeline para outra do mesmo original."""

    def outra(self, **k):
        """A mesma cena com outros vídeos: o 2 está em outra posição da lista, e há um terceiro."""
        return Montagem("/x/Original.mp4", ["/x/PT 3.mkv", "/x/PT 2.mkv", "/x/PT 1.mkv"], "30000/1001", 1000,
                        [Pedaco(0, 300, 2, 3.0), Pedaco(300, 500, 0, 7.0), Pedaco(500, 1000, 1, 20.0, -3.0)],
                        tem={ORIGINAL: 60.0, 0: 60.0, 1: 60.0, 2: 60.0}, **k)

    def em(self, m, frame):
        """(vídeo, segundo dele, volume) do que toca neste frame."""
        i = m.em(frame)
        if i is None:
            return None
        p = m.pedacos[i]
        return m.caminho(p.fonte), round((p.entra + m.seg(frame - p.ini)) * m.ritmo(p.fonte), 4), p.ganho

    def test_vem_o_som_no_mesmo_lugar(self):
        m, de = montagem(), self.outra()
        antes = [self.em(m, f) for f in range(1000)]
        self.assertTrue(m.trazer(de, 350, 600))
        for f in range(1000):
            self.assertEqual(self.em(m, f), self.em(de, f) if 350 <= f < 600 else antes[f], f)
        self.assertEqual(m.pts, ["/x/PT 1.mkv", "/x/PT 2.mkv", "/x/PT 3.mkv"], "só o vídeo que faltava entra na lista")
        self.assertEqual(de.pedacos, self.outra().pedacos)
        self.assertTrue(m.desfazer())
        self.assertEqual([self.em(m, f) for f in range(1000)], antes)

    def test_onde_la_nao_ha_som_nada_muda(self):
        m, de = self.outra(), montagem()                               # (nesta há buracos em 0-30 e em 400-460)
        antes = [self.em(m, f) for f in range(1000)]
        m.trazer(de, 380, 480)
        self.assertEqual([self.em(m, f) for f in range(400, 460)], antes[400:460])
        self.assertEqual([self.em(m, f) for f in range(380, 400)], [self.em(de, f) for f in range(380, 400)])
        self.assertIsNone(m.trazer(de, 405, 455), "não veio som nenhum")

    def test_o_que_ja_esta_igual_nao_entra_no_desfazer(self):
        m = montagem()
        self.assertIs(m.trazer(montagem(), 100, 300), False)
        self.assertEqual((len(m._voltar), m.pedacos), (0, montagem().pedacos))

    def test_nas_pontas_iguais_nao_fica_corte(self):
        """O trecho copiado costuma ser maior que o pedaço que muda."""
        m, de = montagem(), montagem()
        de.completar(200, 240)
        m.trazer(de, 150, 300)
        self.assertEqual(m.pedacos, de.pedacos)
        m = montagem()
        m.cortar(150)                                                  # (o corte que a pessoa fez fica)
        m.trazer(de, 150, 300)
        self.assertEqual(sorted(m.cortes()), [150, 200, 240, 700])

    def test_os_fades_vem_junto(self):
        m, de = montagem(), self.outra()
        m.por_fades(30)
        de.por_fades(20)
        self.assertEqual((sorted(m.fades), sorted(de.fades)), ([700], [300, 500]))
        m.trazer(de, 280, 750)
        self.assertEqual({c: m.fades[c] for c in m.fades}, {300: (10, 10), 500: (10, 10)}, "o fade de 700 era de um corte que sumiu")
        m = montagem()
        de.tirar_fades()
        m.trazer(de, 280, 750)
        self.assertEqual(m.fades, {})

    def test_uma_velocidade_para_cada_video(self):
        """Uma comparação em que o português corre a 96% e outra em que ele corre a 100%."""
        m, de = montagem(), self.outra(veloc=0.96)
        m.trazer(de, 310, 480)
        k = m.pedacos[m.em(400)].fonte
        self.assertEqual((m.caminho(k), m.ritmo(k), m.ritmo(0), m.ritmo(ORIGINAL)), ("/x/PT 3.mkv", 0.96, 1.0, 1.0))
        self.assertEqual(self.em(m, 400), self.em(de, 400))
        m.trazer(de, 100, 200)                                         # o mesmo arquivo, a duas velocidades
        self.assertEqual((self.em(m, 150), self.em(m, 250)), (self.em(de, 150), self.em(montagem(), 250)))
        with preparo.Pasta() as d:
            lida = Montagem.ler(m.guardar(Path(d) / "m.json"))
        self.assertEqual([self.em(lida, f) for f in range(0, 1000, 7)], [self.em(m, f) for f in range(0, 1000, 7)])

    def test_ao_acaso(self):
        """Muitos trechos, entre montagens cortadas ao acaso: dentro toca o de lá, fora continua o daqui."""
        sorte = random.Random(5)

        def solta():
            m = sorte.choice((montagem, self.outra))(veloc=sorte.choice((1.0, 0.96, 1.0427)))
            for _ in range(sorte.randrange(6)):
                a = sorte.randrange(980)
                sorte.choice((lambda: m.cortar(a), lambda: m.completar(a, a + 40), lambda: m.limpar(a, a + 25), lambda: m.por_fades(12)))()
            return m
        for _ in range(150):
            m, de = solta(), solta()
            a = sorte.randrange(990)
            z = a + 1 + sorte.randrange(1000 - a)
            la, aqui = ([self.em(x, f) for f in range(1000)] for x in (de, m))
            m.trazer(de, a, z)
            for f in range(1000):
                certo = la[f] if a <= f < z and la[f] else aqui[f]
                self.assertEqual(self.em(m, f), certo, (a, z, f))
            for c, (ant, dep) in m.fades.items():
                self.assertIn(c, m.cortes())
                if a < c < z:
                    self.assertLessEqual((ant, dep), de.fades.get(c, (0, 0)))

    def test_a_copia_nao_muda_junto(self):
        m = montagem()
        c = m.copia()
        m.completar_tudo()
        m.pts.append("/x/PT 9.mkv")
        self.assertEqual((c.pedacos, c.pts), (montagem().pedacos, montagem().pts))

    def test_mesmo_original(self):
        m = montagem()
        self.assertTrue(modulo.mesmo_original(m, self.outra()))
        mudou = self.outra()
        mudou.original = "/outra pasta/Original.mp4"
        self.assertTrue(modulo.mesmo_original(m, mudou), "o arquivo pode ter mudado de pasta")
        mudou.original = "/x/Outro.mp4"
        self.assertFalse(modulo.mesmo_original(m, mudou))
        mudou.original, mudou.dur = m.original, 1100
        self.assertFalse(modulo.mesmo_original(m, mudou), "o mesmo nome com outra duração é outro vídeo")


class Lista(unittest.TestCase):
    """As timelines guardadas."""

    def setUp(self):
        pasta = preparo.Pasta()
        self.addCleanup(pasta.cleanup)
        self.enterContext(patch.object(modulo, "GUARDADAS", Path(pasta.name) / "montagens"))

    def nasce(self, **k):
        m = montagem(**k)
        arq, m.nome = modulo.vaga(m)
        return m, m.guardar(arq)

    def nomes(self):
        return sorted(g.nome for g in modulo.guardadas())

    def test_comparar_de_novo_so_troca_a_que_ninguem_mexeu(self):
        m, a = self.nasce()
        self.assertEqual(self.nasce()[1], a, "os mesmos vídeos, sem nada editado: é a mesma")
        self.assertEqual(self.nomes(), ["Original"])
        m.completar_tudo()
        m.guardar(a)
        _, b = self.nasce()
        self.assertNotEqual(a, b)
        self.assertEqual(self.nomes(), ["Original", "Original (2)"])
        self.assertEqual(self.nasce()[1], b)
        self.assertEqual({g.arq: (g.vazios, g.mexida) for g in modulo.guardadas()}, {a: (0, True), b: (2, False)})

    def test_outros_videos_em_portugues_sao_outra_timeline(self):
        _, a = self.nasce()
        m = montagem()
        m.pts[1] = "/x/PT 7.mkv"
        b, nome = modulo.vaga(m)
        self.assertTrue(b != a and nome == "Original (2)")

    def test_duplicar_e_renomear(self):
        _, a = self.nasce()
        b = modulo.duplicar(a)
        self.assertEqual(self.nomes(), ["Original", "Original (2)"])
        self.assertEqual(Montagem.ler(a).pedacos, Montagem.ler(b).pedacos)
        hora = b.stat().st_mtime_ns
        self.assertEqual(modulo.renomear(b, "Com os capítulos novos"), "Com os capítulos novos")
        self.assertEqual(b.stat().st_mtime_ns, hora, "trocar o nome não é mexer nela")
        self.assertEqual(modulo.renomear(b, "Original"), "Original (2)", "duas com o mesmo nome confundem")
        self.assertEqual(self.nomes(), ["Original", "Original (2)"])
        self.assertTrue(self.nasce()[1] == a != b, "a que tem nome próprio não é trocada por uma comparação")

    def test_um_arquivo_estranho_nao_derruba_a_lista(self):
        self.nasce()
        (modulo.GUARDADAS / "x.json").write_text("{", encoding="utf-8")
        (modulo.GUARDADAS / "y.json").write_text("[]", encoding="utf-8")
        self.assertEqual(self.nomes(), ["Original"])


class Guardar(unittest.TestCase):
    def test_desfazer_volta_tudo(self):
        m = montagem()
        inicio = m._estado()
        for faz in (lambda: m.cortar(200), lambda: m.completar(400, 460), lambda: m.por_fades(), lambda: m.deslizar(0, .2),
                    lambda: m.volume(0, 3), lambda: m.apagar(0)):
            self.assertTrue(faz())
        fim = m._estado()
        while m.desfazer():
            pass
        self.assertEqual(m._estado(), inicio)
        while m.refazer():
            pass
        self.assertEqual(m._estado(), fim)

    def test_o_que_nao_muda_nada_nao_entra_no_desfazer(self):
        m = montagem()
        self.assertFalse(m.tirar_fades() or m.apagar and m.aparar(0, 1, 400))
        self.assertFalse(m.mexida or m.desfazer())

    def test_guardar_e_ler(self):
        m = montagem(veloc=1.0427, faixas={0: 1})
        m.cortar(200)
        m.completar_tudo()
        m.por_fades()
        with preparo.Pasta() as d:
            n = Montagem.ler(m.guardar(Path(d) / "sub" / "a.json"))
            self.assertEqual([x.name for x in (Path(d) / "sub").iterdir()], ["a.json"])
        self.assertEqual(n._estado(), m._estado())
        for k in ("original", "pts", "rate", "dur", "tem", "faixas", "nome", "veloc", "mexida"):
            self.assertEqual(getattr(n, k), getattr(m, k), k)


if __name__ == "__main__":
    unittest.main()
