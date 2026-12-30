"""Testes do que o programa diz de uma comparação: quanto tem português, o que falta, e a anotação dos capítulos."""
import unittest
from pathlib import Path

import preparo
import resumo
from montagem import ORIGINAL, Montagem, Pedaco
from sync_engine import Problem, Report


def problema(tipo, a0, a1, b0=0.0, b1=0.0, desc="x"):
    return Problem(tipo, a0, a1, b0, b1, desc, (max(0, a0 - 1), max(0, b0 - 1)), (a0, b0))


def comparacao(dura, segs, pts=1, dura_pt=100.0, problemas=(), nomes=None, original="/x/O.mkv", **mais):
    """segs: [(começo, fim, qual vídeo, segundo dele)]. Devolve o relatório e a montagem dela, a 25 quadros por segundo."""
    nomes = nomes or [f"PT {k + 1}.mkv" for k in range(pts)]
    parts = [dict(path=f"/x/{n}", start=k * (dura_pt + 100), dur=dura_pt, name=n) for k, n in enumerate(nomes)]
    r = Report(original, parts[0]["path"], dura, dura_pt, problems=list(problemas), parts=parts if len(parts) > 1 else [],
               segments=[dict(a0=a, a1=z, v=1.0, c=parts[k]["start"] + t - a) for a, z, k, t in segs], **mais)
    m = Montagem(original, [p["path"] for p in parts], 25, round(dura * 25),
                 [Pedaco(round(a * 25), round(z * 25), k, t) for a, z, k, t in segs], tem={k: dura_pt for k in range(len(parts))})
    return r, m


class Resultado(unittest.TestCase):
    def diz(self, *a, **k):
        r, m = comparacao(*a, **k)
        return resumo.resultado(r, m)

    def test_bate_tudo(self):
        x = self.diz(100, [(0, 100, 0, 0)])
        self.assertEqual((x["numero"], x["nivel"], x["texto"], x["notas"]), ("100%", "bom", "As imagens batem do início ao fim.", []))

    def test_o_que_falta_e_a_mesma_conta_do_editor(self):
        x = self.diz(100, [(5, 60, 0, 0), (62, 100, 0, 57)])
        self.assertEqual((x["numero"], x["nivel"]), ("93%", "bom"))
        self.assertIn("2 lugares ficam sem som em português, 7,0 s ao todo.", x["texto"])

    def test_quase_tudo_nao_vira_cem(self):
        self.assertEqual(self.diz(1000, [(0, 999, 0, 0)], dura_pt=1000)["numero"], "99%")

    def test_a_tela_preta_nao_conta_contra(self):
        x = self.diz(100, [(10, 100, 0, 0)], black_spans=[(0, 10)])
        self.assertEqual(x["numero"], "100%")
        self.assertIn("Um lugar fica sem som em português, 10 s.", x["texto"])

    def test_pouca_coisa_manda_conferir_os_videos(self):
        x = self.diz(100, [(0, 40, 0, 0)])
        self.assertEqual((x["numero"], x["nivel"]), ("40%", "ruim"))
        self.assertIn("faltando algum vídeo em português", x["texto"])

    def test_nada_bate(self):
        r = Report("/x/O.mkv", "/x/P.mkv", 100, 100)
        v = resumo.olhar(r)
        self.assertEqual((v.m, v.placar["numero"], v.pontos, v.capitulos), (None, "0%", [], []))
        self.assertIn("Nada bate", v.placar["texto"])

    def test_um_video_que_nao_serviu(self):
        x = self.diz(100, [(0, 100, 0, 0)], pts=2)
        self.assertEqual(x["notas"], ["PT 2 não tem nada deste vídeo: confira se é o arquivo certo."])
        x = self.diz(100, [(0, 50, 0, 0), (50, 100, 2, 0)], pts=6)              # com muitos, o normal é vários não servirem
        self.assertEqual(x["notas"], [])
        self.assertIn("Usei 2 dos 6 vídeos em português.", x["texto"])

    def test_outra_velocidade(self):
        x = self.diz(100, [(0, 100, 0, 0)], speed=.9590)
        self.assertEqual(x["notas"], ["O português passa 4,28% mais rápido. Isso já está descontado."])


class Pontos(unittest.TestCase):
    def test_cada_tipo(self):
        r, m = comparacao(100, [(5, 50, 0, 0), (52, 90, 0, 60)], problemas=[
            problema("Início ausente no português", 0, 5, desc="Faltam 5.0 s."), problema("Cena cortada", 50, 52, 45, 45),
            problema("Trecho extra no português", 60, 60, 68, 72.5), problema("Pequeno salto de sincronia", 70, 70, 80, 80.3)],
            black_spans=[(89.9, 100)])
        ps = resumo.pontos(r, m)
        self.assertEqual([(p.tipo, p.nome, round(p.dura, 1)) for p in ps], [
            ("falta", "Falta o começo", 5.0), ("falta", "Falta uma cena", 2.0), ("sobra", "Um pedaço a mais", 4.5),
            ("muda", "A sincronia muda um pouco", .3), ("preta", "Tela preta", 10.0)])
        self.assertEqual(ps[0].detalhe, "Faltam 5,0 s.", "vírgula, como se escreve aqui")
        self.assertEqual((ps[1].antes, ps[1].depois), ((49, 44), (50, 45)), "as imagens de logo antes, e as do ponto")
        self.assertEqual(ps[4].depois[1], None, "na tela preta não há português para mostrar")
        faixas, marcas = resumo.trechos(r, m, ps)
        self.assertEqual([f[5] for f in faixas if f[2] in ("falta", "preta")], [0, 1, 4], "um clique na barra leva ao ponto certo")
        self.assertEqual([x[3] for x in marcas], [2, 3])

    def test_onde_cada_um_fica(self):
        r, m = comparacao(100, [(5, 50, 0, 0), (52, 90, 0, 60)], problemas=[
            problema("Início ausente no português", 0, 5), problema("Trecho extra no português", 60, 60, 68, 72.5),
            problema("Fora de ordem", 70, 70, 80, 20)], black_spans=[(89.9, 100)])
        self.assertEqual([resumo.lugar(r, p) for p in resumo.pontos(r, m)], [
            "No original, de 00:00:00.000 a 00:00:05.000; no português, em 00:00:00.000.",
            "No original, de 00:00:50.000 a 00:00:52.000.",
            "No original, em 00:01:00.000; no português, de 00:01:08.000 a 00:01:12.500.",
            "No original, em 00:01:10.000; no português, pula de 00:01:20.000 para 00:00:20.000.",
            "No original, de 00:01:30.000 a 00:01:40.000."])

    def test_com_varios_videos_diz_em_qual(self):
        r, m = comparacao(200, [(0, 100, 0, 0), (100, 200, 1, 0)], nomes=["Cap 039.mkv", "Cap 040.mkv"], problemas=[
            problema("Trecho extra no português", 150, 150, 250, 253), problema("Montagem em outra ordem", 100, 100, 99, 201)])
        self.assertEqual([resumo.lugar(r, p) for p in resumo.pontos(r, m)], [
            "No original, em 00:01:40.000; no português, pula de 00:01:39.000 (Cap 039) para 00:00:01.000 (Cap 040).",
            "No original, em 00:02:30.000; em Cap 040, de 00:00:50.000 a 00:00:53.000."])

    def test_edicao_internacional_nao_enche_a_lista(self):
        r, m = comparacao(100, [(0, 98, 0, 0)], problemas=[problema("Montagem em outra ordem", k, k) for k in range(1, 41)])
        v = resumo.olhar(r, m)
        self.assertEqual((v.cortes, [p.tipo for p in v.pontos]), (40, ["falta"]))
        r.problems = r.problems[:3]
        v = resumo.olhar(r, m)
        self.assertEqual((v.cortes, len(v.pontos)), (0, 4))


class Capitulos(unittest.TestCase):
    """Um episódio de 45 min de uma novela em edição internacional: resumo, abertura, a história, o cartão e as cenas do próximo."""
    NOMES = [f"Cap {n:03d} - Capítulo de {d} 05 2012.mkv" for n, d in ((38, 8), (39, 9), (40, 10), (41, 11), (42, 12))]

    def feito(self, segs=None, nomes=None):
        segs = segs or [(0, 4, 0, 10), (4, 60, 1, 0), (123, 1300, 1, 60), (1300, 2600, 2, 0), (2605, 2620, 3, 0), (2620, 2640, 4, 0)]
        return resumo.capitulos(comparacao(2700, segs, nomes=nomes or self.NOMES, dura_pt=2700)[1])

    def test_os_do_episodio_os_do_proximo_e_os_de_passagem(self):
        caps = self.feito()
        self.assertEqual([(c.nome, c.proximo, c.vale) for c in caps], [
            ("38", False, False), ("39", False, True), ("40", False, True), ("41", True, True), ("42", True, True)])
        self.assertAlmostEqual(caps[1].dura, 56 + 1177)

    def test_a_anotacao(self):
        caps = self.feito()
        self.assertEqual(resumo.anotacao("Jardim Azulado - Episódio 11", caps),
                         "Jardim Azulado - Episódio 11\n───────────────\nCapítulos: 39 + 40\nCenas do próximo episódio: 41 + 42")
        self.assertEqual(resumo.anotacao("Jardim Azulado - Episódio 11", caps, 1),
                         "📺 Jardim Azulado - Episódio 11\n🎬 Capítulos: 39 + 40\n🔜 Cenas do próximo episódio: 41 + 42")
        self.assertEqual(resumo.anotacao("Jardim Azulado - Episódio 11", caps, 2),
                         "Jardim Azulado - Episódio 11 = 39 + 40 + cenas do próximo episódio (41 + 42)")
        for formato in range(resumo.FORMATOS):
            self.assertEqual(resumo.titulo_escrito(resumo.anotacao("Do jeito dela 07", caps, formato)), "Do jeito dela 07")

    def test_o_cartao_separa_ate_um_capitulo_que_tambem_esta_na_historia(self):
        """Depois do cartão de 5 s, tudo é do próximo episódio; sem ele, só o que aparece pela primeira vez no fim."""
        segs = [(0, 1300, 1, 0), (1300, 2600, 2, 0), (2605, 2620, 2, 1500), (2620, 2640, 3, 0)]
        diz = lambda s: resumo.anotacao("X", self.feito(s)).split("\n")[2:]                  # noqa: E731
        self.assertEqual(diz(segs), ["Capítulos: 39 + 40", "Cenas do próximo episódio: 40 + 41"])
        self.assertEqual(diz([(0, 1300, 1, 0), (1300, 2620, 2, 0), (2620, 2640, 3, 0)]), ["Capítulos: 39 + 40", "Cenas do próximo episódio: 41"])

    def test_sem_cenas_do_proximo(self):
        caps = self.feito([(0, 1300, 1, 0), (1300, 2700, 2, 0)])
        self.assertEqual(resumo.anotacao("X", caps).split("\n")[2:], ["Capítulos: 39 + 40"])

    def test_um_pedaco_do_original_nao_e_capitulo(self):
        m = comparacao(2700, [(0, 1300, 1, 0), (1310, 2700, 2, 0)], nomes=self.NOMES, dura_pt=2700)[1]
        m.completar_tudo()
        self.assertIn(ORIGINAL, {p.fonte for p in m.pedacos})
        self.assertEqual([c.nome for c in resumo.capitulos(m)], ["39", "40"])

    def test_o_numero_que_vale_no_nome(self):
        numeros = lambda *ns: [n for n, _ in resumo._numeros(ns)]                # noqa: E731
        self.assertEqual(numeros("Cap 012 - Capítulo de 07 04 2012", "Cap 014 - Capítulo de 10 04 2012"), ["12", "14"])
        self.assertEqual(numeros("Novela 1080p [168571] 01 h264", "Novela 1080p [168999] 02 h264"), ["01", "02"])
        self.assertEqual(resumo._numeros(["Silver Harbor (S1E07)", "Cap 031"]), [("E07", False), ("31", True)])
        self.assertEqual(numeros("abertura", "final"), ["abertura", "final"])

    def test_onde_fica(self):
        self.assertEqual(resumo.onde_fica([(0, 60), (61, 90)]), "de 00:00 a 01:30")
        self.assertEqual(resumo.onde_fica([(k * 100, k * 100 + 9) for k in range(6)], ate=2),
                         "de 00:00 a 00:09, de 01:40 a 01:49 e mais 4 lugares")


class Titulo(unittest.TestCase):
    def test_pelo_nome_do_arquivo(self):
        for nome, certo in (("S01E11 Silver Harbor - Episode 11", "Silver Harbor - Episódio 11"),
                            ("Cópia de Red.Valley.S01E03.The.Birthday.1080p.AMZN.WEB-DL.DDP5.1.H.264-LAZY", "Red Valley - Episódio 3"),
                            ("Silver Harbor (S1E12)", "Silver Harbor - Episódio 12"), ("Jardim Azulado - Capítulo 7", "Jardim Azulado - Episódio 7"),
                            ("055", "Episódio 55"), ("Um filme (2012)", "Um filme (2012)"), ("Sem número", "Sem número")):
            self.assertEqual(resumo.titulo(nome), certo)

    def test_o_titulo_que_a_pessoa_escreveu_vale_para_os_proximos(self):
        modelos = resumo.aprender("S01E11 Silver Harbor - Episode 11", "Jardim Azulado int. 11", {})
        self.assertEqual(resumo.titulo("S01E12 Silver Harbor - Episode 12", modelos), "Jardim Azulado int. 12")
        modelos = resumo.aprender("S01E09 Silver Harbor - Episode 9", "AB 09", modelos)
        self.assertEqual(resumo.titulo("S01E12 Silver Harbor - Episode 12", modelos), "AB 12")
        self.assertEqual(resumo.titulo("Red.Valley.S01E03.1080p", modelos), "Red Valley - Episódio 3", "outra novela não muda")
        self.assertEqual(resumo.aprender("S01E12 Silver Harbor - Episode 12", "Silver Harbor - Episódio 12", modelos), {},
                         "voltar ao título de sempre esquece o outro")


class EmTexto(unittest.TestCase):
    def test_relatorio(self):
        r, m = comparacao(2700, [(0, 1300, 0, 0), (1310, 2700, 1, 0)], nomes=Capitulos.NOMES[1:3], dura_pt=2700,
                          original="/x/S01E11 Silver Harbor - Episode 11.mkv", problemas=[problema("Cena cortada", 1300, 1310)])
        with preparo.Pasta() as d:
            arq = Path(d) / "r.txt"
            resumo.gravar(r, resumo.olhar(r, m), arq)
            txt = arq.read_text(encoding="utf-8")
            self.assertTrue(arq.with_suffix(".json").is_file())
        self.assertIn("99% do vídeo tem português.", txt)
        self.assertIn("Silver Harbor - Episódio 11\n───────────────\nCapítulos: 39 + 40\n", txt)
        self.assertIn("não existe no português   (Cena cortada)", txt)


if __name__ == "__main__":
    unittest.main()
