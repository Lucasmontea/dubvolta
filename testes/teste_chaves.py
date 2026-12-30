"""Testes da comparação rápida (chaves.py) e da leitura de frames por número (quadros.py)."""
import math
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

import preparo
import nucleo
import quadros
from chaves import Candidato, Comparacao, No, SemPar, Trecho
from sync_engine import Engine
from sistema import subprocess

FPS = 30000 / 1001
TAM = (320, 180)


def imagem(cena, k):
    """Frame k de uma cena: um fundo próprio dela e formas que andam (bem devagar, da cena 200 em diante)."""
    rng = np.random.default_rng(cena)
    k = k / 12 if cena >= 200 else k
    img = cv2.resize(rng.integers(0, 255, (6, 10, 3)).astype(np.uint8), TAM, interpolation=cv2.INTER_CUBIC)
    for x, y, vx, vy, r in rng.uniform((0, 0, -4, -3, 8), (320, 180, 4, 3, 30), (6, 5)):
        cor = tuple(int(c) for c in rng.integers(0, 255, 3))
        cv2.circle(img, (int(x + vx * k) % 320, int(y + vy * k) % 180), int(r), cor, -1)
    return img


def gravar(path, frames, crf=20, fps="30000/1001", escala="320:180", som=()):
    """frames = [(cena, k)]; None = tela preta. H.264 com frames B e GOPs de tamanho variado, como os vídeos reais."""
    p = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", "320x180",
                          "-r", fps, "-i", "-", *som, "-c:v", "libx264", "-preset", "veryfast", "-bf", "3", "-g", "90",
                          "-crf", str(crf), "-vf", f"scale={escala}", "-pix_fmt", "yuv420p", str(path)], stdin=subprocess.PIPE)
    for f in frames:
        p.stdin.write((imagem(*f) if f else np.zeros((180, 320, 3), np.uint8)).tobytes())
    p.stdin.close()
    if p.wait():
        raise RuntimeError("o ffmpeg não gravou o vídeo de teste")


def andar(tarefa):
    """Roda uma tarefa do chaves.py sem ler nada; devolve o resultado."""
    while True:
        try:
            next(tarefa)
        except StopIteration as fim:
            return fim.value


class CasoComCache(unittest.TestCase):
    def setUp(self):
        tmp = preparo.Pasta()
        self.addCleanup(tmp.cleanup)
        self.pasta = Path(tmp.name)
        p = patch.object(nucleo, "CACHE", self.pasta / "cache")
        p.start()
        self.addCleanup(p.stop)


class QuadrosTests(CasoComCache):
    def test_frames_lidos_aos_pedacos_sao_os_mesmos_da_leitura_inteira(self):
        for nome in ("v.mp4", "v.mkv"):
            with self.subTest(nome):
                v = self.pasta / nome
                gravar(v, [(k // 110, k) for k in range(400)])
                cru = subprocess.run(quadros.BASE + ["-skip_loop_filter", "all", "-i", str(v), "-vf", quadros.VF,
                                                     "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1"],
                                     capture_output=True).stdout
                certo = np.frombuffer(cru, np.uint8).reshape(-1, 90, 160)
                q = quadros.Quadros(v, nucleo.probe(str(v)))
                self.assertEqual(q.n, 400)
                idx = np.array([0, 3, 109, 110, 111, 250, 398, 399])
                quadros.ler([(q, 180, 215), (q, idx)])
                self.assertTrue(q.tem(idx).all())
                self.assertFalse(q.tem([300]).any())       # só o que foi pedido (e o que ele precisa) é lido
                lidos = q.tem(np.arange(400))
                np.testing.assert_array_equal(q.pegar(idx), certo[idx])
                np.testing.assert_array_equal(q.pegar(np.arange(180, 215)), certo[180:215])
                np.testing.assert_array_equal(q.pegar([5, 300, 301]), certo[[5, 300, 301]])    # não pedidos: lê na hora
                junto = quadros.Quadros(v, nucleo.probe(str(v)))       # outra comparação do mesmo vídeo
                np.testing.assert_array_equal(junto.frames(40, 20), certo[40:60])
                junto.fechar()
                q.fechar()
                q = quadros.Quadros(v, nucleo.probe(str(v)))           # na próxima vez, já estão no cache
                self.assertTrue(all(q.presentes(i, i + 1)[0] for i in idx))
                self.assertFalse(q.tem(idx).any())         # ... mas só contam depois de pedidos, e como da outra vez
                quadros.ler([(q, 180, 215), (q, idx)])
                np.testing.assert_array_equal(q.tem(np.arange(400)), lidos)
                np.testing.assert_array_equal(q.pegar(idx), certo[idx])
                q.fechar()


    def test_fim_da_imagem_nao_conta_o_som_que_sobra(self):
        v = self.pasta / "v.mkv"
        gravar(v, [(0, k) for k in range(90)], som=("-f", "lavfi", "-t", "4", "-i", "sine=440", "-c:a", "aac"))
        info = nucleo.probe(str(v))
        self.assertGreater(info["duration"], 3.9)
        self.assertAlmostEqual(nucleo.fim_imagem(str(v), info), 90 / FPS, delta=0.005)

    def test_outro_fps_na_grade_do_original(self):
        class Video:                                       # só o índice, sem imagem
            def __init__(self, n, gop, fps):
                self.n, self.fps, self.kp, self.tempo = n, fps, np.arange(0, n, gop), np.arange(n)
                self.chaves, self.fim = self.kp, np.r_[self.kp[1:], n]

            def gop_de(self, i):
                return int(np.searchsorted(self.kp, i, "right")) - 1
        for fa, fb in ((29.97, 25.0), (25.0, 29.97), (23.976, 29.97), (59.94, 25.0)):
            with self.subTest(original=fa, portugues=fb):
                f = quadros.FilaFps([Video(500, 48, fb), Video(377, 50, fb)], [0, 1200], fa)
                i = np.arange(f.n)
                r, v = f.dois(i)
                self.assertTrue((np.diff(r) >= 0).all())
                self.assertLessEqual(np.abs(r - i * f.passo).max(), max(0.5, f.passo / 2) + 1e-6)
                self.assertTrue(((v < 0) | (np.abs(v - r) == 1)).all())
                np.testing.assert_array_equal(f.dois(f.chaves)[0], f.pt.chaves)          # nenhum quadro-chave se perde
                for j in list(range(0, 400, 7)) + list(range(int(1200 / f.passo) + 5, f.n, 7)):
                    a, b = f.gop(j)
                    self.assertTrue(a <= j < b)
                    self.assertEqual(len({f.pt.gop(int(r[x])) for x in (a, j, b - 1)}), 1)
                for x, o in ((10, 3.37), (301, -40.8)):    # o clipe preso entra num frame inteiro do português
                    y = (x + f.prender(x, o)) * f.passo
                    self.assertAlmostEqual(y, round(y), places=6)
                    self.assertLessEqual(abs(f.prender(x, o) - o), 0.5 / f.passo + 1e-6)


class RapidaTests(CasoComCache):
    def test_cortes_no_frame_exato_com_o_menor_numero_de_clipes(self):
        """Original de 6 cenas. No 1º vídeo falta a cena 2; no 2º, 5 frames no meio da cena 5."""
        lim = np.cumsum([0, 210, 160, 250, 230, 190, 420])
        orig = [(c, k) for c, (a, b) in enumerate(zip(lim, lim[1:])) for k in range(b - a)]
        perde = int(lim[5]) + 200
        a, b1, b2 = self.pasta / "a.mp4", self.pasta / "b1.mkv", self.pasta / "b2.mkv"
        gravar(a, orig)
        gravar(b1, [(90, k) for k in range(75)] + orig[:lim[2]] + orig[lim[3]:lim[4]] + [(91, k) for k in range(60)], 27)
        gravar(b2, [(92, k) for k in range(100)] + orig[lim[4]:perde] + orig[perde + 5:], 27)
        eng = Engine(str(a), [str(b1), str(b2)], 5)
        rep = eng.run()
        self.assertTrue(eng.rapida)
        f0 = eng.B.frame0[1]
        achado = [(round(s["a0"] * FPS), round(s["a1"] * FPS), round((s["v"] * s["a0"] + s["c"] - s["a0"]) * FPS))
                  for s in rep.segments]
        certo = [(0, lim[2], 75), (lim[3], lim[4], 75 - (lim[3] - lim[2])),
                 (lim[4], perde, f0 + 100 - lim[4]), (perde, lim[6], f0 + 95 - lim[4])]
        self.assertEqual(len(achado), len(certo), achado)
        for x, y in zip(achado, certo):                    # (no meio da cena, o corte pode cair uns frames ao lado)
            self.assertEqual(x[2], y[2], achado)
            for u, v in zip(x[:2], y[:2]):
                self.assertLessEqual(abs(u - v), 5 if perde in (v, v - 5) else 0, achado)
        self.assertIn("Cena cortada no português", [p.kind for p in rep.problems])

    def test_microcorte_no_meio_da_mesma_cena(self):
        """Do meio de uma cena quase parada tiraram dois pedaços, com 4 s entre um e outro. A imagem de
        antes, do meio e de depois é quase a mesma: só o frame exato mostra que ali são três clipes."""
        cena = [(0, k) for k in range(300)] + [(200, k) for k in range(700)] + [(1, k) for k in range(300)]
        orig = cena[:450] + cena[510:630] + cena[675:]     # saíram [450, 510) e [630, 675)
        a, b = self.pasta / "a.mp4", self.pasta / "b.mkv"
        gravar(a, orig)
        gravar(b, [(90, k) for k in range(75)] + cena, 27)
        eng = Engine(str(a), str(b), 5)
        rep = eng.run()
        self.assertTrue(eng.rapida)
        achado = [(round(s["a0"] * FPS), round(s["a1"] * FPS), round((s["v"] * s["a0"] + s["c"] - s["a0"]) * FPS))
                  for s in rep.segments]
        self.assertEqual(len(achado), 3, achado)
        for x, certo in zip(achado, [(0, 450, 75), (450, 570, 135), (570, len(orig), 180)]):
            for u, v, folga in zip(x, certo, (3, 3, 1)):   # (de um frame para o outro a imagem quase não muda)
                self.assertLessEqual(abs(u - v), folga, achado)

    def test_cena_acelerada_no_original_nao_fica_vazia(self):
        """O original passa 12 s de uma cena a 150%: nenhum frame de lá cai no lugar certo por muito tempo,
        mas a cena existe no português, e poucos clipes parecidos servem mais do que um buraco."""
        a, b = self.pasta / "a.mp4", self.pasta / "b.mkv"
        gravar(a, [(0, k) for k in range(300)] + [(200, round(1.5 * k)) for k in range(360)] + [(1, k) for k in range(300)])
        gravar(b, [(90, k) for k in range(75)] + [(0, k) for k in range(300)] + [(200, k) for k in range(540)]
               + [(1, k) for k in range(300)], 27)
        eng = Engine(str(a), str(b), 5)
        rep = eng.run()
        self.assertTrue(eng.rapida)
        achado = [(round(s["a0"] * FPS), round(s["a1"] * FPS)) for s in rep.segments]
        self.assertLessEqual(len(achado), 5, achado)
        self.assertLessEqual(960 - sum(v - u for u, v in achado), 30, achado)

    def test_portugues_em_25_fps_menor_e_mais_comprimido(self):
        """O original (29,97 fps) para 2 s em tela preta no intervalo, e o português (25 fps, imagem ruim)
        tem 4 s que não estão no original. Os cortes saem no frame exato, a tela preta não é "cena
        cortada", e o português entra a menos de um frame do lugar certo."""
        lim = [0, 330, 390, 750, 1100]                     # cena 0, tela preta, cena 1, cena 2
        a, b = self.pasta / "a.mp4", self.pasta / "b.mkv"
        gravar(a, [(0, k) for k in range(330)] + [None] * 60 + [(1, k) for k in range(360)] + [(2, k) for k in range(350)])
        r, pt, comeca = FPS / 25, [(90, k) for k in range(75)], []
        for cena, n in ((0, 330), (1, 360), (91, 120), (2, 350)):
            comeca.append(len(pt))
            pt += [(cena, k * r) for k in range(math.ceil(n / r))]
        gravar(b, pt, 32, "25", "256:144")
        eng = Engine(str(a), str(b), 5)
        rep = eng.run()
        self.assertTrue(eng.rapida)
        achado = [(round(s["a0"] * FPS), round(s["a1"] * FPS)) for s in rep.segments]
        self.assertEqual(len(achado), 3, achado)
        for x, y in zip(achado, [(lim[0], lim[1]), (lim[2], lim[3]), (lim[3], lim[4])]):
            for u, v in zip(x, y):
                self.assertLessEqual(abs(u - v), 1, achado)
        for s, k in zip(rep.segments, (comeca[0], comeca[1], comeca[3])):
            entra = {comeca[0]: 0, comeca[1]: lim[2], comeca[3]: lim[3]}[k] / FPS
            self.assertAlmostEqual(s["v"] * entra + s["c"], k / 25, delta=0.03)
        self.assertEqual([(round(x * FPS), round(y * FPS)) for x, y in rep.black_spans], [achado[0][1:] + achado[1][:1]])
        self.assertEqual([p.kind for p in rep.problems], ["Trecho extra no início do português", "Trecho extra no português"])

    def test_sem_os_mesmos_frames_usa_a_varredura_completa(self):
        with patch.object(Engine, "_rapida", return_value=None), \
                patch.object(Engine, "_varredura", side_effect=InterruptedError) as varredura:
            a, b = self.pasta / "a.mp4", self.pasta / "b.mkv"
            gravar(a, [(0, k) for k in range(60)])
            gravar(b, [(1, k) for k in range(60)])
            with self.assertRaises(InterruptedError):
                Engine(str(a), str(b), 5).run()
        varredura.assert_called_once()


class SincroniaTests(unittest.TestCase):
    def setUp(self):
        self.c = Comparacao.__new__(Comparacao)            # sem vídeos: só as contas
        self.c.fps = 30.0
        self.c.a = None
        self.c.medidas = []
        self.c.b = type("Fila", (), {"pedir": staticmethod(lambda a, b: [])})()

    def test_corte_procura_alem_da_janela_quando_o_melhor_esta_na_beira(self):
        def custo(o, i, *_):                               # 1 serve até o frame 91; 2, a partir dele
            return np.where((i < 91) == (o == 1), 0.0, 2.0)
        self.c._custo = custo
        for e in (100, 70, 91):
            self.assertEqual(andar(self.c._t_decidir(e, 1, e, 2, 0, 400)), (91, 91))
        self.assertEqual(andar(self.c._t_decidir(100, 1, 100, 2, 97, 400)), (97, 97))    # sem passar do limite

    def test_corte_deixa_buraco_so_onde_nenhum_dos_dois_serve(self):
        self.c._custo = lambda o, i, *_: np.where(i < 50 if o == 1 else i >= 80, 0.0, 2.0)
        self.assertEqual(andar(self.c._t_decidir(50, 1, 80, 2, 0, 400)), (50, 80))
        self.c._custo = lambda o, i, *_: np.where(i < 50 if o == 1 else i >= 52, 0.0, 2.0)
        e, s = andar(self.c._t_decidir(50, 1, 52, 2, 0, 400))
        self.assertEqual(e, s)                             # dois frames soltos não viram um pisca

    def test_portugues_em_outra_velocidade_vai_para_a_varredura_completa(self):
        def nos(pos):                                      # um ponto medido a cada 45 s
            return [No(k, 1350 * k, o, True) for k, o in enumerate(pos)]
        self.c._mesma_velocidade(nos([100, 100, 100, 119, 119, 119, 5000, 5000, 5001, 5000]))    # só cenas cortadas
        with self.assertRaises(SemPar):
            self.c._mesma_velocidade(nos([-52 * k for k in range(12)]))                          # 4% mais rápido
        with self.assertRaises(SemPar):
            self.c._mesma_velocidade(nos([1, 0, -1, -3, -4, -5, -7, 900, 899, 897]))             # 0,1%, com um corte

    def test_pedaco_com_referencia_fora_do_buraco_nao_derruba_a_comparacao(self):
        self.c.a = type("Video", (), {"n": 400})()
        for nota, esperado in ((1.0, (100, 130)), (0.1, None)):
            self.c.sim = lambda o, i, nota=nota: np.full(len(np.asarray(i)), nota)
            for i in (90, 97, 110, 131, 145):              # o buraco vai do frame 100 ao 129
                t = andar(self.c._t_trecho(7, i, 100, 130))
                self.assertEqual(t and (t.i0, t.i1), esperado, i)

    def test_frame_ainda_nao_lido_nao_conta_como_imagem_errada(self):
        self.c.a = type("Video", (), {"n": 900})()
        def sim(o, i):                                     # só se leu um frame a cada 50, e em volta do 400
            i = np.asarray(i)
            return np.where((i % 50 == 0) | (np.abs(i - 400) < 9), np.where((i >= 100) & (i < 800), 1.0, 0.1), np.nan)
        self.c.sim = sim
        self.c._t_fim = lambda o, g, lim, passo, dicas=(): self.c._t_nada((800 if passo > 0 else 99, o, []))
        t = andar(self.c._t_trecho(7, 400, 0, 900))
        self.assertEqual((t.i0, t.i1), (100, 800))

    def test_volta_a_um_pedaco_do_original_que_ainda_nao_foi_lido(self):
        """O português bate até o 119 e de 190 a 249. A busca já está no 200 quando outra tarefa lê o 150, que
        não bate: ela volta, e o original entre 100 e 150 ninguém leu. (Isto derrubava a comparação rápida.)"""
        lidos = {"A": {0, 100, 200}, "B": {7}}             # do original, só os quadros-chave
        self.c.a = type("Video", (), {"n": 400, "tem": staticmethod(lambda i: np.isin(i, list(lidos["A"])))})()
        self.c.b = type("Fila", (), {"pedir": staticmethod(lambda a, b: [("B", a, b)])})()
        self.c.kA = np.array([0, 100, 200])

        def sim(o, i):
            i = np.asarray(i)
            leu = np.isin(i, list(lidos["A"])) & np.isin(i + o, list(lidos["B"]))
            bate = (o == 7) & ((i < 120) | (i >= 190) & (i < 250))
            return np.where(leu, np.where(bate, 1.0, 0.1), np.nan)

        def cenas(a, b):
            self.assertTrue(self.c.a.tem(np.arange(a, b)).all(), f"o original de {a} a {b} não foi lido")
            return np.array([c for c in (120, 190, 250) if a < c < b])
        self.c.sim, self.c._cenas = sim, cenas
        t = self.c._t_fim(7, 0, 300, 1)
        while True:
            try:
                pedidos = next(t)
            except StopIteration as fim:
                self.assertEqual(fim.value, (120, 7, []))
                break
            for video, a, b in pedidos:
                lidos["B" if video == "B" else "A"].update(range(a, b))
                if video is self.c.a:
                    lidos["A"].add(150), lidos["B"].add(157)

    def test_parecido_nao_e_igual(self):
        def olhar(erro):                                   # erro(d) = diferença da imagem d frames ao lado
            self.c.sim = lambda o, i: 1 - np.minimum(1.0, np.full(len(np.asarray(i)), erro(o - 100)))
            return andar(self.c._t_olhar(100, 500, 600))
        self.assertEqual(olhar(lambda d: 3e-4 + 4e-3 * d * d), (100, None))               # é ele mesmo
        self.assertEqual(olhar(lambda d: 0.03 + 4e-3 * d * d), (100, None))               # com um letreiro por cima
        self.assertEqual(olhar(lambda d: 3e-4 + 4e-3 * (d - 3) ** 2), (103, None))        # três frames ao lado
        self.assertEqual(olhar(lambda d: 3e-4 + 4e-3 * (d + 9) ** 2), (91, None))         # nove: olha mais longe
        self.assertEqual(olhar(lambda d: 7e-4 * abs(d + 44)), (None, 500))                # outro momento da cena

    def test_pedaco_que_falta_e_procurado_primeiro_entre_os_vizinhos(self):
        u, v, faixas = Trecho(0, 500, [(100, 40)]), Trecho(630, 900, [(700, 160)]), []
        self.c._t_frames = lambda e, s, vazios: self.c._t_nada((np.arange(e, s), None))
        self.c._parecidos = lambda *a: self.fail("nem precisava procurar no resto do português")
        def achar(e, s, I, XA, onde):
            faixas.append(onde)
            return self.c._t_nada(Trecho(520, 610, [(560, 90)]))
        self.c._t_achar = achar
        achados = andar(self.c._t_buraco(500, 630, [2000, 2000], u, v))
        self.assertEqual([(t.i0, t.i1, t.o0) for t in achados], [(520, 610, 90)])
        self.assertEqual(faixas, [[(540, 790)]])           # do fim de um ao começo do outro, no português

    def test_clipe_novo_so_quando_compensa_o_corte(self):
        clipes = lambda n: len(self.c._menor([Candidato(100, 100 + n, 7, [])], 100, 100 + n))
        self.assertEqual([clipes(n) for n in (12, 28, 36, 90)], [0, 0, 1, 1])    # menos de 1 s: o vizinho estica

    def test_buraco_curto_e_fechado_sem_piscar_outra_cena(self):
        cenas = np.r_[np.full(110, 1), np.full(90, 2), np.full(100, 3)]                   # o português inteiro
        vetor = np.eye(4, dtype=np.float32)
        self.c.b = type("Fila", (), {"pedir": staticmethod(lambda a, b: []), "tem": staticmethod(lambda j: np.ones(len(j), bool)),
                                     "existe": staticmethod(lambda j: (np.asarray(j) >= 0) & (np.asarray(j) < 300)),
                                     "pegar": staticmethod(lambda j: np.asarray(j))})()
        self.c._assinatura = lambda j, lado: vetor[cenas[j]][:, None, :]
        self.assertEqual(andar(self.c._t_emendar(100, 116, 0, 100)), (110, 110))          # um vai até o fim da cena dele
        self.assertEqual(andar(self.c._t_emendar(100, 116, 0, 90)), (110, 110))
        self.assertEqual(andar(self.c._t_emendar(100, 116, 95, 100)), (105, 105))
        self.assertEqual(andar(self.c._t_emendar(100, 116, None, 100)), (100, 100))       # na ponta, só há um vizinho
        self.assertEqual(andar(self.c._t_emendar(100, 116, 199, None)), (100, 116))       # e o português acabou ali

        # a sincronia que muda num trecho já pronto também não deixa uns frames vazios no corte (só o buraco de verdade fica)
        self.c._juntas = lambda tarefas: [andar(t) for t in tarefas]
        ts = [Trecho(0, 100, [(5, 0)]), Trecho(116, 150, [(120, 90)]), Trecho(150, 160, [(155, 90)]), Trecho(190, 210, [(195, 90)])]
        for t in ts:
            t.o = t.pontos[0][1]
        self.c._fechar_frestas(ts)
        self.assertEqual([(t.i0, t.i1) for t in ts], [(0, 110), (110, 150), (150, 160), (190, 210)])

    def test_corte_sem_mudanca_de_posicao_some(self):
        ts = [Trecho(a, b, [(a + 5, o)]) for a, b, o in ((0, 100, 5), (100, 200, 5), (200, 300, 9), (310, 400, 9), (400, 500, 8))]
        for t in ts:
            t.o = t.o0
        self.assertEqual([(t.i0, t.i1, t.o) for t in Comparacao._tirar_cortes(ts)],
                         [(0, 200, 5), (200, 300, 9), (310, 400, 9), (400, 500, 8)])
        self.assertEqual(Comparacao._tirar_cortes(ts)[0].pontos, [(5, 5), (105, 5)])
        self.assertEqual(Comparacao._tirar_cortes([]), [])

    def test_lugar_que_so_serve_a_um_plano_curto_nao_perde_a_vez(self):
        I = np.arange(1000, 2000)                          # uma vinheta de 25 s que se repete em 30 lugares ...
        copias = [(1000 + 30 * k, 5000 * (c + 1)) for c in range(30) for k in range(25)]
        pares = copias + [(1800 + 30 * k, 900000) for k in range(3)]                      # ... e um plano que só há num
        J = np.array([i + o for i, o in pares])
        S = np.zeros((len(J), len(I)), np.float32)
        S[np.arange(len(J)), [i - 1000 for i, _ in pares]] = 0.999
        self.assertIn(900000, self.c._lugares(S, J, I, 24))

    def test_plano_quase_parado_fica_no_frame_que_sobra_menos_diferenca(self):
        o = np.arange(90, 111)
        parado = 1 - (3e-4 + 1e-4 * np.abs(o - 94))        # tudo acima de 0,998, mas o melhor é 94
        self.assertEqual(Comparacao._linha([(o, parado)] * 3)[0], [94] * 3)

    def test_posicao_nao_medida_nao_ganha_da_medida(self):
        o = np.arange(-8, 9)
        curvas = [(o, 1 - np.minimum(0.6, 0.02 * (o - 1.0) ** 2)),                       # um frame ao lado
                  (o, np.where(o > 0, 0.0, 1 - 6e-4 * np.abs(o))),                       # depois dele, outra cena
                  (o, 1 - 4e-4 * np.abs(o)), (o, np.full(17, 0.9999))]
        for aberta in (False, True):
            linha = Comparacao._linha(curvas, aberta)[0]
            self.assertTrue(all(0 <= x <= 1 for x in linha), linha)

    def test_so_corta_o_trecho_quando_a_sincronia_muda_para_valer(self):
        def niveis(*partes):                               # partes = [(segundos, posição)], um ponto por segundo
            p = [o for s, o in partes for _ in range(s)]
            t = Trecho(0, 30 * len(p), [(30 * k + 15, o) for k, o in enumerate(p)])
            return self.c._niveis(t.i0, t.i1, t.pontos)
        self.assertEqual(niveis((40, 100), (30, 109)), [(0, 100), (40, 109)])
        self.assertEqual(niveis((40, 100), (2, 109), (30, 100)), [(0, 100)])             # passa logo
        self.assertEqual(niveis((40, 100), (30, 101)), [(0, 100)])                       # um frame não vale um corte
        self.assertEqual(niveis((20, 100), (30, 101)), [(0, 101)])                       # fica o que serve por mais tempo
        self.assertEqual(niveis((40, 100), (8, 56), (30, 100)), [(0, 100), (40, 56), (48, 100)])
        self.assertEqual(niveis((40, 100), (4, 105), (30, 100)), [(0, 100)])             # pouco, e por pouco tempo

    def test_uma_troca_de_poucos_frames_cai_onde_a_imagem_muda(self):
        """No episódio 2 de Red Valley ela tinha sido cravada 17 s antes, no meio da música da abertura."""
        def par(corte, a, b, *partes):                     # partes = [(segundos, posição)], um ponto por segundo; corte em segundos
            med = [(30 * k + 15, np.arange(o - 8, o + 9), 1 - .002 * np.abs(np.arange(-8, 9)))
                   for k, o in enumerate(o for s, o in partes for _ in range(s))]
            pts, ts, curvas, cortes = [(i, int(o[8])) for i, o, _ in med], [], {}, []
            for pos, x, y in ((a, 0, corte), (b, corte, len(pts))):
                ts.append(Trecho(30 * x, 30 * y, pts[x:y]))
                ts[-1].o, curvas[id(ts[-1])] = pos, list(zip(pts[x:y], med[x:y]))
            self.c._onde_a_imagem_muda(ts, cortes, curvas)
            u, v = ts
            self.assertEqual(cortes, [(u, v)] if u.i1 != v.i0 else [])
            self.assertTrue(all(len(t.pontos) == len(curvas[id(t)]) for t in ts))
            return (u.pontos[-1][0] // 30 + 1, u.o, v.o)
        self.assertEqual(par(63, 100, 98, (80, 100), (30, 97)), (80, 100, 97))           # e a segunda posição também se acerta
        self.assertEqual(par(90, 100, 99, (80, 100), (30, 99)), (80, 100, 99))           # para trás também
        self.assertEqual(par(80, 100, 97, (80, 100), (30, 97)), (80, 100, 97))           # já estava certa
        self.assertEqual(par(55, 100, 98, (80, 100), (30, 97)), (55, 100, 98))           # longe demais: não é a mesma troca
        self.assertEqual(par(63, 100, 98, (65, 100), (45, 98)), (65, 100, 98))
        self.assertEqual(par(62, 100, 99, (65, 100), (45, 99)), (62, 100, 99))           # 1 frame, por 3 s: não vale a pena
        self.assertEqual(par(63, 100, 140, (80, 100), (30, 140)), (63, 100, 140))        # um salto de verdade se crava pela cena

    def test_montagem_acelerada_fica_com_dois_clipes(self):
        def trechos(*partes):                              # (começo, fim, posição, só parecido)
            ts = []
            for a, b, o, solto in partes:
                ts.append(Trecho(a, b, [(a, o)]))
                ts[-1].solto = solto
            return ts
        dos_lados = (0, 900, 100, False), (1590, 2600, 500, False)
        def meio(*partes):
            return [(t.i0, t.i1, t.o0) for t in self.c._montagem(trechos(dos_lados[0], *partes, dos_lados[1]))][1:-1]
        self.assertEqual(meio((900, 1000, 160, False), (1000, 1170, 170, True), (1170, 1400, 265, True),
                              (1410, 1480, 390, True), (1480, 1580, 440, True)),
                         [(900, 1410, 170), (1410, 1580, 440)])
        dois = [(900, 1200, 160, True), (1200, 1590, 300, True)]
        self.assertEqual(meio(*dois), [x[:3] for x in dois])                             # já são só dois
        iguais = [(900, 1000, 160, False), (1000, 1100, 220, False), (1100, 1200, 290, False)]
        self.assertEqual(meio(*iguais), [x[:3] for x in iguais])                         # microcortes de verdade ficam
        soltos = [(900, 1000, 160, True), (1000, 1100, 9000, True), (1100, 1200, 290, True)]
        self.assertEqual(meio(*soltos), [x[:3] for x in soltos])                         # cenas de lugares diferentes também


if __name__ == "__main__":
    unittest.main()
