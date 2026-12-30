"""Testes da legenda em português: de onde ela vem, e cada fala no lugar certo da timeline."""
import random
import unittest
from pathlib import Path
from unittest.mock import patch

import preparo
import legenda as L
import clipes
from montagem import ORIGINAL, Montagem, Pedaco
from sistema import subprocess

FALAS_PT = ["Você não vem?", "Eu também não sei.", "Isso é meu.", "Ela foi embora com ele."]
FALAS_ES = ["¿Usted no viene?", "Yo tampoco lo sé, señor.", "Eso es mío, pero gracias.", "Ella se fue con el otro."]
FALAS_EN = ["What is that?", "I don't know the answer.", "This is mine and not your car.", "She was with the other man."]


def srt(textos, passo=2.0, dura=1.5):
    return "".join(f"{n + 1}\n{L._hms(n * passo)} --> {L._hms(n * passo + dura)}\n{t}\n\n" for n, t in enumerate(textos))


def tempos(falas):
    return [(round(a, 3), round(b, 3), t) for a, b, t in falas]


def na_timeline(falas, clipes):
    saem, ficaram = L.mapear(falas, clipes)
    return tempos(L.arrumar(saem)), ficaram


def ff(*a):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *map(str, a)], check=True)


def video(saida, *legendas, codec="srt", seg=8):
    """Um vídeo com estas legendas dentro: (arquivo, idioma, título, forçada)."""
    entradas = sum((["-i", str(x[0])] for x in legendas), [])
    mapa = sum((["-map", str(k + 2)] for k in range(len(legendas))), [])
    marcas = []
    for k, (_, lingua, titulo, forcada) in enumerate(legendas):
        marcas += [f"-metadata:s:s:{k}", f"language={lingua}", f"-metadata:s:s:{k}", f"title={titulo}", f"-disposition:s:{k}",
                   "forced" if forcada else "0"]
    ff("-f", "lavfi", "-i", f"testsrc2=s=160x120:r=25:d={seg}", "-f", "lavfi", "-i", f"sine=d={seg}", *entradas, "-map", "0:v", "-map",
       "1:a", *mapa, "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", *(["-c:s", codec] if legendas else []), *marcas, saida)
    return str(saida)


class ComPasta(unittest.TestCase):
    def setUp(self):
        t = preparo.Pasta()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)

    def grava(self, nome, texto, codificacao="utf-8"):
        p = self.d / nome
        p.write_bytes(texto.encode(codificacao))
        return str(p)


class Leitura(ComPasta):
    def test_codificacoes(self):
        for c in ("utf-8", "utf-8-sig", "cp1252", "utf-16"):
            with self.subTest(c):
                falas = L.ler_arquivo(self.grava("a.srt", srt(FALAS_PT), c))
                self.assertEqual([f[2] for f in falas], FALAS_PT)
                self.assertEqual(falas[1][:2], (2.0, 3.5))

    def test_numero_que_e_fala_e_linhas_do_windows(self):
        texto = "1\r\n00:00:01,000 --> 00:00:02,000\r\n1984\r\n\r\n2\r\n00:01:02,500 --> 01:00:00,000\r\n- Oi.\r\n- 2\r\n"
        self.assertEqual(L.ler_srt(texto), [(1.0, 2.0, "1984"), (62.5, 3600.0, "- Oi.\n- 2")])

    def test_ass_e_vtt(self):
        fonte = self.grava("a.srt", srt(FALAS_PT))
        for ext in ("ass", "vtt"):
            ff("-i", fonte, self.d / f"b.{ext}")
            self.assertEqual([(a, b) for a, b, _ in tempos(L.ler_arquivo(self.d / f"b.{ext}"))], [(2.0 * n, 2.0 * n + 1.5) for n in range(4)])

    def test_arquivo_que_nao_e_legenda(self):
        with self.assertRaisesRegex(RuntimeError, "não consegui ler a legenda x.srt"):
            L.ler_arquivo(self.grava("x.srt", "qualquer coisa"))

    def test_lingua(self):
        for falas, certo in ((FALAS_PT, "pt"), (FALAS_ES, "es"), (FALAS_EN, "en"), (["Ah!", "Hm…"], "")):
            self.assertEqual(L.lingua_do_texto([(0, 1, t) for t in falas]), certo)

    def test_grava_o_que_le(self):
        falas = [(1.0, 2.25, "Um\ndois"), (3661.001, 3662.0, "três")]
        self.assertEqual(L.ler_arquivo(L.gravar(falas, self.d / "a.srt")), falas)


class Sincronia(unittest.TestCase):
    def test_a_fala_anda_com_o_clipe(self):
        falas = [(10.0, 12.0, "a"), (20.0, 21.5, "b"), (30.0, 32.0, "cortada")]
        self.assertEqual(na_timeline(falas, [(0.0, 5.0, 18.0, 1.0), (5.0, 15.0, 5.0, 1.0)]),
                         ([(2.0, 3.5, "b"), (10.0, 12.0, "a")], 2))

    def test_cena_repetida_repete_a_fala(self):
        self.assertEqual(na_timeline([(10.0, 12.0, "a")], [(0.0, 5.0, 9.0, 1.0), (8.0, 12.0, 9.0, 1.0)]),
                         ([(1.0, 3.0, "a"), (9.0, 11.0, "a")], 1))

    def test_fala_que_atravessa_um_corte_continua_inteira(self):
        fala = [(10.0, 13.0, "a")]
        for nome, clipes in (("0,4 s tirados do meio", [(0.0, 5.0, 6.0, 1.0), (5.0, 10.0, 11.4, 1.0)]),
                             ("0,4 s a mais no original", [(0.0, 5.0, 6.0, 1.0), (5.4, 10.0, 11.0, 1.0)])):
            with self.subTest(nome):
                r, n = na_timeline(fala, clipes)
                self.assertEqual((len(r), r[0][0], n), (1, 4.0, 1))
                self.assertEqual(r[0][1], 6.6 if "tirados" in nome else 7.4)

    def test_fala_partida_por_outra_cena(self):
        """O original pôs outra cena no meio: a fala aparece com cada pedaço dela, e não por cima da outra cena."""
        r, _ = na_timeline([(10.0, 14.0, "a"), (50.0, 52.0, "b")], [(0.0, 5.0, 7.0, 1.0), (5.0, 9.0, 49.0, 1.0), (9.0, 15.0, 12.0, 1.0)])
        self.assertEqual(r, [(3.0, 5.0, "a"), (6.0, 8.0, "b"), (9.0, 11.0, "a")])

    def test_ponta_de_fala_sai(self):
        falas = [(10.0, 13.0, "a"), (20.0, 21.0, "b")]
        r, n = na_timeline(falas, [(0.0, 5.0, 12.8, 1.0), (5.0, 10.0, 15.4, 1.0)])       # 0,2 s de "a" e 0,4 s de "b"
        self.assertEqual((r, n), ([], 0))

    def test_fala_encurtada_dura_o_bastante_para_ler(self):
        clipes = [(0.0, 5.0, 9.6 - 4.0, 1.0)]                        # o corte deixou 0,6 s de uma fala de 1 s
        self.assertEqual(na_timeline([(10.0, 11.0, "a")], clipes)[0], [(4.4, 5.2, "a")])
        self.assertEqual(na_timeline([(10.0, 11.0, "a"), (30.0, 32.0, "b")], [*clipes, (5.0, 9.0, 30.0, 1.0)])[0],
                         [(4.4, 5.0, "a"), (5.0, 7.0, "b")])         # (sem passar por cima da seguinte)

    def test_velocidade(self):
        self.assertEqual(na_timeline([(10.0, 12.0, "a")], [(0.0, 10.0, 5.0, 1.25)])[0], [(4.0, 5.6, "a")])

    def test_contra_uma_conta_feita_frame_a_frame(self):
        sorte = random.Random(7)
        falas, t = [], 0.0
        for n in range(300):
            t += sorte.uniform(.1, 6)
            falas.append((t, t + sorte.uniform(.7, 5), f"fala {n}"))
            t = falas[-1][1]
        clipes, x = [], 0.0
        for _ in range(60):
            dura = sorte.uniform(.4, 40)
            clipes.append((x, x + dura, sorte.uniform(0, t - dura), 1.0))
            x += dura + sorte.choice([0, 0, .3, 4])
        saem = L.arrumar(L.mapear(falas, clipes)[0])
        self.assertTrue(all(a[1] <= b[0] for a, b in zip(saem, saem[1:])), "uma fala por cima da outra")
        certos = perdidos = 0
        for i in range(int(x * 24)):
            agora = i / 24 + .001
            clipe = next((c for c in clipes if c[0] <= agora < c[1]), None)
            no_pt = clipe[2] + agora - clipe[0] if clipe else -1
            devia = next((f[2] for f in falas if f[0] <= no_pt < f[1]), None)
            mostra = next((f[2] for f in saem if f[0] <= agora < f[1]), None)
            if devia and mostra:
                self.assertEqual(mostra, devia, f"em {agora:.2f} s")
            certos += devia is not None and mostra == devia
            perdidos += devia is not None and mostra is None
        self.assertLess(perdidos, .05 * certos)                      # (só as pontas de fala)


class ComALegendaDoOriginal(unittest.TestCase):
    def setUp(self):
        sorte = random.Random(3)
        self.base, t = [], 0.0
        for n in range(80):
            t += sorte.uniform(.3, 7)
            self.base.append((t, t + sorte.uniform(1, 4), f"es {n}"))
            t = self.base[-1][1]
        self.sorte = sorte

    def test_segue_os_momentos_do_original(self):
        """A mesma legenda, traduzida: 90 ms atrasada, com folga de até 50 ms e uma em cada cinco falas de outro jeito."""
        falas = []
        for n, (a, b, _) in enumerate(self.base):
            folga = self.sorte.uniform(-.05, .05) + (.6 if n % 5 == 0 else 0)
            falas.append((a + .09 + folga, b + .09 + folga, f"pt {n}"))
        novas, juntas, centro = L.afinar(L.arrumar([(*f, 0) for f in falas]), self.base)
        self.assertGreaterEqual(juntas, 60)
        self.assertAlmostEqual(centro, -.09, delta=.03)
        certo = {f"pt {n}": (a, b) for n, (a, b, _) in enumerate(self.base) if n % 5}
        for a, _b, texto in novas:
            if texto in certo:
                self.assertAlmostEqual(a, certo[texto][0], places=6)
        self.assertEqual([f[2] for f in novas], [f"pt {n}" for n in range(80)])
        self.assertTrue(all(x[1] <= y[0] for x, y in zip(novas, novas[1:])))

    def test_legenda_que_nao_combina_nao_mexe_em_nada(self):
        outra, t = [], 0.0
        for n in range(80):
            t += self.sorte.uniform(.3, 7)
            outra.append((t, t + 2, f"pt {n}"))
            t += 2
        self.assertEqual(L.afinar(outra, self.base), (outra, 0, 0.0))
        self.assertEqual(L.afinar(outra, []), (outra, 0, 0.0))
        longe = [(a + .8, b + .8, t) for a, b, t in self.base]       # tudo 0,8 s depois: a imagem é que manda
        self.assertEqual(L.afinar(longe, self.base), (longe, 0, 0.0))

    def test_legenda_de_outro_molde_nao_mexe_em_nada(self):
        """Como no Gremlins: 1 em cada 3 falas em inglês começa 4 frames antes da portuguesa, e as outras variam. As duas
        estão certas, e puxar a portuguesa para lá só a tiraria do lugar."""
        falas = [(a + (.167 if n % 3 == 0 else self.sorte.uniform(-.7, .7)), b + .2, f"pt {n}") for n, (a, b, _) in enumerate(self.base)]
        falas = L.arrumar([(*f, 0) for f in sorted(falas) if f[1] > f[0]])
        self.assertEqual(L.afinar(falas, self.base), (falas, 0, 0.0))


class DeOndeVem(ComPasta):
    def test_ao_lado_do_video(self):
        v = self.d / "Filme [1080p].mkv"
        for n in ("Filme [1080p].srt", "Filme [1080p].pt-BR.srt", "Filme [1080p] forçada.srt", "Filme [1080p].en.srt", "Filme.srt",
                  "Filme [1080p] 2.srt", "Filme [1080p] (legenda sincronizada).srt", "Filme [1080p].txt"):
            (self.d / n).touch()
        nomes = lambda ps: [Path(p).name for p in ps]                # noqa: E731
        self.assertEqual(nomes(L.ao_lado(v)), ["Filme [1080p].srt", "Filme [1080p].pt-BR.srt", "Filme [1080p] forçada.srt"])
        self.assertIn("Filme [1080p].en.srt", nomes(L.ao_lado(v, False)))

    def test_dentro_do_video(self):
        pt, es, placa = (self.grava(f"{n}.srt", srt(t)) for n, t in (("a", FALAS_PT), ("b", FALAS_ES), ("c", ["PERIGO"])))
        v = video(self.d / "v.mkv", (placa, "por", "Brazilian Portuguese (forced)", True), (es, "spa", "", False),
                  (pt, "por", "Brazilian Portuguese", False))
        falas, origem, aviso = L.do_video(v)
        self.assertEqual(([f[2] for f in falas["completa"]], [f[2] for f in falas["forcada"]], aviso), (FALAS_PT, ["PERIGO"], ""))
        self.assertEqual(origem, "a que vem dentro do vídeo")
        self.assertEqual([f[2] for f in L.do_original(v)], FALAS_ES)
        self.assertEqual([f[2] for f in L.do_video(v, [es])[0]["completa"]], FALAS_ES)      # o arquivo escolhido vale mais
        self.grava("v.pt.srt", srt(["Você também?"]))
        self.assertEqual([f[2] for f in L.do_video(v)[0]["completa"]], ["Você também?"])    # e o que está ao lado também

    def test_sem_legenda_e_com_legenda_de_outra_lingua(self):
        self.assertEqual(L.do_video(video(self.d / "a.mkv")), ({}, "", ""))
        es = self.grava("es.srt", srt(FALAS_ES))
        self.assertEqual(L.do_video(video(self.d / "b.mkv", (es, "spa", "", False))), ({}, "", ""))

    def test_legenda_de_imagens_avisa(self):
        v = video(self.d / "v.mkv", (self.grava("a.srt", srt(FALAS_PT)), "por", "", False))
        with patch.object(L, "EM_TEXTO", {"ass"}):
            falas, _, aviso = L.do_video(v)
        self.assertEqual(falas, {})
        self.assertIn("feita de imagens", aviso)

    def test_reparte_os_arquivos_escolhidos(self):
        pts = [str(self.d / f"cdu 0{n}.mp4") for n in (1, 2)]
        leg = [self.grava(f"{n}.srt", srt(FALAS_PT)) for n in ("ep 1", "ep 2")]
        es = [self.grava(f"{n}.srt", srt(FALAS_ES)) for n in ("orig 1", "orig 2")]
        orig = [str(self.d / f"{n}.mkv") for n in (1, 2)]
        self.assertEqual(L.repartir(orig, pts, [*leg, *es]), {pts[0]: leg[:1], pts[1]: leg[1:], orig[0]: es[:1], orig[1]: es[1:]})
        self.assertEqual(L.repartir(orig[:1], pts[:1], [*leg, es[0]]), {pts[0]: leg, orig[0]: es[:1]})
        sem_numero = [self.grava(f"{n}.srt", srt(FALAS_PT)) for n in ("aaa", "bbb", "ccc")]
        self.assertEqual(L.repartir(orig, pts, sem_numero), {pts[0]: [], pts[1]: [], orig[0]: [], orig[1]: []})
        do_nome = self.grava("cdu 02.pt.srt", srt(FALAS_PT))
        self.assertEqual(L.repartir(orig, pts, [do_nome])[pts[1]], [do_nome])


class DaMontagem(ComPasta):
    """A legenda que sai com o som: cada fala no lugar do pedaço de português que a diz."""
    FR = 30000 / 1001

    def gera(self, pedacos, *arquivos, pts=None, **k):
        a = str(self.d / "original.mkv")
        if not Path(a).exists():
            video(a)
        m = Montagem(a, pts or [str(self.d / "v.mkv")], "30000/1001", 210, pedacos, tem={ORIGINAL: 8.0, 0: 8.0, 1: 8.0}, **k)
        saiu, diz = clipes.legendas(m, list(arquivos), self.d / "som")
        return {Path(p).name: [(round(a, 1), round(b, 1), t) for a, b, t in L.ler_arquivo(p)] for p in saiu}, diz

    def test_segue_os_cortes(self):
        """De 0 a 90 frames toca o português desde 4 s; de 90 a 210, desde o começo dele."""
        video(self.d / "v.mkv", (self.grava("a.srt", srt(FALAS_PT)), "por", "", False))
        saiu, diz = self.gera([Pedaco(0, 90, 0, 4.0), Pedaco(90, 210, 0, 0.0)])
        self.assertEqual(saiu, {"som (legenda sincronizada).srt": [(0.0, 1.5, FALAS_PT[2]), (2.0, 3.0, FALAS_PT[3]), (3.0, 4.5, FALAS_PT[0]),
                                                                   (5.0, 6.5, FALAS_PT[1])]})
        self.assertEqual(diz, "legenda com 4 de 4 falas")

    def test_onde_toca_o_original_nao_ha_fala(self):
        video(self.d / "v.mkv", (self.grava("a.srt", srt(FALAS_PT)), "por", "", False))
        saiu, _ = self.gera([Pedaco(0, 90, ORIGINAL, 0.0), Pedaco(90, 210, 0, 0.0)])
        self.assertEqual([x[2] for x in saiu["som (legenda sincronizada).srt"]], FALAS_PT[:2])

    def test_completa_e_forcada(self):
        video(self.d / "v.mkv", (self.grava("a.srt", srt(FALAS_PT)), "por", "", False), (self.grava("b.srt", srt(["PERIGO"])), "por", "", True))
        saiu, _ = self.gera([Pedaco(90, 210, 0, 0.0)])
        self.assertEqual(saiu["som (legenda forçada sincronizada).srt"], [(3.0, 4.5, "PERIGO")])

    def test_sem_legenda_nao_cria_nada(self):
        video(self.d / "v.mkv")
        self.assertEqual(self.gera([Pedaco(0, 210, 0, 0.0)]), ({}, ""))
        self.assertFalse(list(self.d.glob("*.srt")))

    def test_legenda_com_defeito_avisa(self):
        video(self.d / "v.mkv")
        self.assertEqual(self.gera([Pedaco(0, 210, 0, 0.0)], self.grava("x.srt", "nada")), ({}, "não consegui ler a legenda x.srt"))


if __name__ == "__main__":
    unittest.main()
