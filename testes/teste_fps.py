"""Testes da conversão de fps: a pergunta, a cópia que ela cria e o que o resto do programa faz com a cópia."""
import threading
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import preparo
import janela
import montagem
import nucleo
import resumo
import sync_engine
import teste_janela
import teste_resumo
from teste_chaves import gravar
from sistema import subprocess

CINEMA = 24000 / 1001


class DeOndeSaiu(unittest.TestCase):
    """A cópia leva o nome do vídeo e um código: o resto do programa mostra só o nome, e sabe achar o vídeo de verdade."""

    def test_o_nome(self):
        for nome, certo in (("Red Valley - S01E05_fps23.976_b8a7517b4bd4.mkv", "Red Valley - S01E05"), ("Cap 039.mkv", "Cap 039"),
                            ("clipe_fps30.mp4", "clipe_fps30"), ("a_fps25.000_xyz.mkv", "a_fps25.000_xyz")):
            self.assertEqual(nucleo.nome_da_fonte("/x/" + nome), certo)

    def test_o_video_de_verdade(self):
        with preparo.Pasta() as d:
            d = Path(d)
            copia, fonte = d / "Cap 039_fps23.976_0123456789ab.mkv", d / "Cap 039.mp4"
            self.assertEqual(nucleo.fonte_da_copia(copia), str(copia), "a fonte não está mais ali")
            for n in (copia.name, fonte.name, "Cap 039.srt", "Cap 039.json", "Cap 0390.mp4"):
                (d / n).touch()
            self.assertEqual(nucleo.fonte_da_copia(copia), str(fonte))
            self.assertEqual(nucleo.fonte_da_copia(fonte), str(fonte))
            (d / "Cap 039.mkv").touch()
            self.assertEqual(nucleo.fonte_da_copia(copia), str(copia), "com dois do mesmo nome não dá para saber qual é")


    def test_o_editor_continua_sem_a_copia(self):
        """Quem apaga a cópia para abrir espaço não perde a timeline: o som é o mesmo no vídeo de onde ela saiu."""
        with preparo.Pasta() as d:
            d = Path(d)
            copia, fonte, arq = d / "Cap 039_fps23.976_0123456789ab.mkv", d / "Cap 039.mp4", d / "timeline.json"
            copia.touch(), fonte.touch()
            montagem.Montagem(str(d / "O.mkv"), [str(copia)], 25, 100, [montagem.Pedaco(0, 100, 0, 0.0)], tem={0: 4.0}).guardar(arq)
            self.assertEqual(montagem.Montagem.ler(arq).pts, [str(copia)])
            copia.unlink()
            self.assertEqual(montagem.Montagem.ler(arq).pts, [str(fonte)])
            fonte.unlink()
            self.assertEqual(montagem.Montagem.ler(arq).pts, [str(copia)], "sem nenhum dos dois, o Editor diz qual falta")


class Conversao(unittest.TestCase):
    """Um original a 23,976 e o português a 30, sem os 5 primeiros segundos, com o motor e o ffmpeg de verdade."""

    @classmethod
    def setUpClass(cls):
        pasta = preparo.Pasta()
        cls.addClassCleanup(pasta.cleanup)
        d = cls.d = Path(pasta.name)
        cls.a, cls.b = d / "original.mp4", d / "portugues.mp4"
        cena = lambda q: (int(q // 110), q)                                      # noqa: E731 — (q: em trigésimos de segundo)
        gravar(cls.a, [cena(k * 30 / CINEMA) for k in range(round(40 * CINEMA))], fps="24000/1001")
        gravar(cls.b, [cena(k) for k in range(150, 1200)], fps="30", som=("-f", "lavfi", "-i", "anoisesrc=d=35:a=.1", "-c:a", "aac"))

    def setUp(self):
        self.enterContext(patch.object(nucleo, "CACHE", self.d / "cache"))
        self.andou = []

    def motor(self, cancel=None):
        eng = sync_engine.Engine(str(self.a), str(self.b), on_progress=lambda f, m: self.andou.append((f, m)), cancel=cancel)
        eng.normalize_pt_fps = True
        self.addCleanup(eng.close)
        return eng

    def som(self, video):
        return subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-map", "0:a", "-c", "copy", "-f", "md5", "-"],
                              capture_output=True, text=True, check=True).stdout

    def test_1_cancelar_nao_deixa_nada(self):
        parar, antes, ffmpeg = threading.Event(), set(self.d.iterdir()), nucleo._run_ffmpeg

        def a_pessoa_cancela(*a):                          # com a conversão já andando
            parar.set()
            ffmpeg(*a)
        with patch.object(nucleo, "_run_ffmpeg", a_pessoa_cancela), self.assertRaises(sync_engine.Cancelled):
            self.motor(parar).run()
        self.assertEqual(set(self.d.iterdir()) - {self.d / "cache"}, antes - {self.d / "cache"})

    def test_2_converte_compara_e_reaproveita(self):
        era = self.b.stat()
        r = self.motor().run()
        c, = r.fps_conversions
        copia = Path(c["output"])
        self.assertEqual((c["source"], copia.parent, nucleo.fonte_da_copia(copia)), (str(self.b), self.d, str(self.b)))
        self.assertAlmostEqual(nucleo.probe(str(copia))["fps"], CINEMA, places=3)
        self.assertEqual(self.som(copia), self.som(self.b), "o som da cópia é o mesmo")
        self.assertEqual((self.b.stat().st_size, self.b.stat().st_mtime_ns), (era.st_size, era.st_mtime_ns))
        p, = r.pt_parts()
        self.assertEqual((p["path"], p["name"]), (str(copia), "portugues.mp4"))
        self.assertAlmostEqual(r.segments[0]["a0"], 5, delta=.1)
        self.assertGreater(sum(s["a1"] - s["a0"] for s in r.segments), 34.5)
        # a barra: a conversão leva a maior parte, e o resto continua de onde ela parou
        fs = [f for f, m in self.andou if m.startswith("Convertendo português 1/1 para 23,976 fps")]
        resto = [f for f, m in self.andou[len(fs):] if f is not None]
        self.assertEqual((fs, fs[-1]), (sorted(fs), sync_engine.CONVERTER))
        self.assertTrue(resto and min(resto) >= sync_engine.CONVERTER and resto[-1] == 1)
        # de novo: a cópia já existe
        self.andou.clear()
        with patch.object(nucleo, "_run_ffmpeg", side_effect=AssertionError("converteu de novo")):
            self.assertEqual(self.motor().run().fps_conversions, r.fps_conversions)
        self.assertLess(min(f for f, _ in self.andou if f is not None), .5)


class OutrosArquivos(unittest.TestCase):
    def setUp(self):
        pasta = preparo.Pasta()
        self.addCleanup(pasta.cleanup)
        self.d = Path(pasta.name)

    def test_um_mp4_com_legenda_dentro(self):
        v = self.d / "v.mp4"
        (self.d / "l.srt").write_text("1\n00:00:00,500 --> 00:00:01,500\nOlá, tudo bem?\n", encoding="utf-8")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=2", "-i", str(self.d / "l.srt"),
                        "-map", "0", "-map", "1", "-c:v", "libx264", "-preset", "ultrafast", "-c:s", "mov_text", str(v)], check=True)
        copia = nucleo.convert_fps(str(v), CINEMA, lambda x: None, "24000/1001")
        txt = subprocess.run(["ffmpeg", "-v", "error", "-i", copia, "-map", "0:s", "-f", "srt", "-"], capture_output=True, text=True).stdout
        self.assertIn("Olá, tudo bem?", txt)

    def test_disco_cheio(self):
        v, vezes = self.d / "v.mp4", []
        v.write_bytes(bytes(1000))

        def ffmpeg(cmd, *a):
            vezes.append(1)
            Path(cmd[-1]).write_bytes(b"x")
            raise RuntimeError("av_interleaved_write_frame(): No space left on device")
        with patch.object(nucleo, "probe", lambda p: dict(fps=30.0, w=1, h=1, duration=1.0, start=0.0)), \
                patch.object(nucleo, "_run_ffmpeg", ffmpeg), \
                self.assertRaisesRegex(RuntimeError, "cópia de v.mp4 com outro fps: só [0-9]+,[0-9] GB livres"):
            nucleo.convert_fps(str(v), CINEMA)
        self.assertEqual(([p.name for p in self.d.iterdir()], len(vezes)), (["v.mp4"], 1))
        usa = lambda livre: patch.object(janela.shutil, "disk_usage", lambda p: SimpleNamespace(free=livre))     # noqa: E731
        with usa(1500):
            self.assertEqual(janela.disco_apertado([str(v), str(self.d / "sumiu.mp4")]), 1500)
        with usa(2500):
            self.assertIsNone(janela.disco_apertado([str(v)]))
        self.assertIsNone(janela.disco_apertado([]))


class NaJanela(teste_janela.ComMotor):
    """Com 20% ou mais de diferença para o fps do original, a janela pergunta antes de começar."""

    def setUp(self):
        de_verdade = janela.fps_longe
        super().setUp()
        self.enterContext(patch.object(janela, "fps_longe", de_verdade))
        self.fps, self.resposta, self.perguntou = {self.a: CINEMA, self.b: 30.0}, True, []
        self.enterContext(patch.object(nucleo, "probe", lambda p: dict(fps=self.fps[p], w=640, h=360, duration=100.0, start=0.0)))

    def respondendo(self):
        def pergunta(w, casos):
            self.perguntou.append(casos)
            return self.resposta
        self.enterContext(patch.object(janela.Janela, "_perguntar_fps", pergunta))

    def novo(self, nome, fps):
        (self.d / nome).touch()
        self.fps[v := str(self.d / nome)] = fps
        return v

    def test_converte(self):
        self.respondendo()
        self.w._start()
        self.viver(lambda: not self.w.busy)
        self.assertEqual(self.perguntou, [[(self.b, 30.0, CINEMA)]])
        self.assertIs(self.motor.normalize_pt_fps, True)

    def test_segue_sem_converter(self):
        self.respondendo()
        self.resposta = False
        self.w._start()
        self.viver(lambda: not self.w.busy)
        self.assertEqual((len(self.perguntou), self.motor.normalize_pt_fps), (1, False))

    def test_cancelar_nao_comeca_nada(self):
        self.respondendo()
        self.resposta = None
        self.w._start()
        self.assertEqual((self.w.busy, self.w.report, self.w.lembra.get("ultimos", [])), (False, None, []))
        self.assertFalse(hasattr(self.motor, "normalize_pt_fps"))

    def test_diferenca_pequena_nao_pergunta(self):
        self.respondendo()
        for a, b in ((30000 / 1001, 30.0), (30000 / 1001, 25.0), (CINEMA, 25.0), (25.0, 25.0)):
            self.fps.update({self.a: a, self.b: b})
            self.w._start()
            self.viver(lambda: not self.w.busy)
            self.assertEqual((self.perguntou, self.motor.normalize_pt_fps), ([], False), (a, b))

    def test_a_copia_aparece_no_resultado_e_nos_arquivos(self):
        copia = str(self.d / "PT 1_fps23.976_0123456789ab.mkv")
        self.r.fps_conversions = [dict(source=self.b, output=copia, target_fps=CINEMA)]
        self.r.parts = [dict(path=copia, start=0.0, dur=100.0, name="PT 1.mkv")]
        self.respondendo()
        w = self.w
        w._start()
        self.viver(lambda: not w.busy)
        self.assertIn("convertido para 23,976 fps numa cópia, na pasta dele", w.notas["text"])
        w.abas.select(w.arquivos)
        w._refresh_file_list()
        self.assertEqual([(cs[0][0], cs[1][0]) for _, cs in w.lista_arqs.dados][:3], [
            ("Vídeo original", "O.mkv"), ("Português", "PT 1.mkv"), ("Criado aqui", Path(copia).name)])

    def test_a_fila_pergunta_uma_vez_por_todos(self):
        self.respondendo()
        w = self.w
        w._queue_add()
        for k, fps in ((2, 30.0), (3, CINEMA)):
            w._videos(self.novo(f"O{k}.mkv", CINEMA), [self.novo(f"PT {k}.mkv", fps)])
            w._queue_add()
        self.assertEqual(self.perguntou, [], "parada, ela só pergunta quando começar")
        self.resposta = None
        w._queue_run()
        self.assertEqual((w.queue_running, [j["state"] for j in w.jobs]), (False, ["esperando"] * 3))
        self.resposta = True
        with patch.object(w, "_queue_work", lambda run: None):
            w._queue_run()
        self.assertEqual([[Path(c[0]).name for c in casos] for casos in self.perguntou], [["PT 1.mkv", "PT 2.mkv"]] * 2)
        self.assertEqual([j["fps"] for j in w.jobs], [True, True, False])
        if hasattr(w, "_opts_text"):
            self.assertEqual(["converter fps" in str(w._linha_da_fila(1, j)) for j in w.jobs], [True, True, False])
        # com a fila andando, quem entra é perguntado na hora
        novo = self.novo("O4.mkv", CINEMA), [self.novo("PT 4.mkv", 60.0)]
        self.resposta = None
        w._videos(*novo)
        w._queue_add()
        self.assertEqual(len(w.jobs), 3)
        self.resposta = True
        w._queue_add()
        self.assertEqual((len(w.jobs), w.jobs[-1]["fps"]), (4, True))
        w.queue_running = False

    def test_os_tres_botoes(self):
        w, textos = self.w, []
        self.enterContext(patch.object(tk.Misc, "grab_set", lambda x: None))     # (a janela dos testes está escondida)

        def todos(x):
            for y in x.winfo_children():
                yield y
                yield from todos(y)

        def aperta(nome):
            d, = (x for x in w.winfo_children() if x.winfo_class() == "Toplevel")
            textos.append(next(x["text"] for x in todos(d) if x.winfo_class() == "TLabel"))
            d.destroy() if nome is None else next(x for x in todos(d) if x.winfo_class() == "TButton" and x["text"] == nome).invoke()
        um, muitos = [(self.b, 30.0, CINEMA)], [(f"{k}.mkv", 30.0, 25.0 + k % 2) for k in range(14)]
        for casos, nome, certo in ((um, "Converter cópia", True), (um, "Seguir sem converter", False), (um, "Cancelar", None),
                                   (um, None, None), (muitos, "Converter cópias", True)):
            w.after(20, aperta, nome)
            self.assertIs(w._perguntar_fps(casos), certo)
        with patch.object(janela, "disco_apertado", lambda videos: 1.2e9):
            w.after(20, aperta, "Cancelar")
            w._perguntar_fps([(self.b, 30.0, CINEMA)])
        self.assertIn("Atenção: só há 1,2 GB livres no disco", textos.pop())
        self.assertFalse([x for x in textos if "Atenção" in x])
        self.assertIn("O original tem 23,976 fps", textos[0])
        self.assertIn("PT 1.mkv: 30,000 fps\n", textos[0])
        self.assertIn("1.mkv: 30,000 fps (o original dele tem 26,000)", textos[4])
        self.assertIn("… e mais 2", textos[4])


class NoResumo(unittest.TestCase):
    def test_o_que_diz_e_o_relatorio(self):
        r, m = teste_resumo.comparacao(100, [(0, 100, 0, 0)])
        r.fps_conversions = [dict(source="/x/PT 1.mkv", output="/x/PT 1_fps23.976_0123456789ab.mkv", target_fps=CINEMA)]
        self.assertEqual(resumo.resultado(r, m)["notas"], [
            "O português foi convertido para 23,976 fps numa cópia, na pasta dele: é ela que vai para o Editor e a timeline."])
        with preparo.Pasta() as d:
            resumo.gravar(r, resumo.olhar(r, m), Path(d) / "r.txt")
            txt = (Path(d) / "r.txt").read_text(encoding="utf-8")
        self.assertIn("Cópia convertida para 23.976 fps (H.264, CRF 18): /x/PT 1_fps23.976_0123456789ab.mkv\n   Feita de: /x/PT 1.mkv", txt)
        r.fps_conversions *= 3
        self.assertIn("3 vídeos em português foram convertidos para 23,976 fps em cópias", resumo.resultado(r, m)["notas"][0])

    def test_a_copia_continua_sendo_o_mesmo_capitulo(self):
        """O código no nome da cópia tem números que não são o do capítulo."""
        for nomes, certo in ((("038", "039", "040"), ["39", "40"]), (("Começo", "Meio", "Fim"), ["Fim", "Meio"])):
            copias = [f"{n}_fps23.976_{k}123456789ab.mkv" for k, n in enumerate(nomes)]
            m = teste_resumo.comparacao(2700, [(0, 1300, 1, 0), (1300, 2700, 2, 0)], nomes=copias, dura_pt=2700)[1]
            self.assertEqual(sorted(c.nome for c in resumo.capitulos(m)), certo)


if __name__ == "__main__":
    unittest.main()
