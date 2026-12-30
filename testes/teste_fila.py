"""Testes da fila: um episódio com erro não para os outros, cancelar devolve o episódio para a fila, e o que cada um deixa pronto."""
import queue
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import preparo
import janela
import montagem
import resumo
from montagem import Medida, Montagem, Pedaco
from sync_engine import Cancelled, Report


class Motor:
    """No lugar do motor de verdade: só o que a fila usa quando algo dá errado."""
    def __init__(self, cancel):
        self.cancel = janela.CancelarUma(cancel)
        self.fechado = False

    def close(self):
        self.cancel.set()
        self.fechado = True


class Fila(unittest.TestCase):
    def roda(self, *acoes):
        """Cada ação é o que acontece com um episódio: 'ok', 'nem começou', 'erro' ou 'cancelar'."""
        painel = types.SimpleNamespace(events=queue.Queue(), cancel=threading.Event(), qlock=threading.Lock(),
                                       _soltar_motor=janela.Janela._soltar_motor, _feito=janela.Janela._feito, depois=None)
        painel.jobs = [dict(id=k, state="esperando", opts={}, acao=x) for k, x in enumerate(acoes)]
        self.motores = []

        def rodar(job, put, cancel, depois):
            if job["acao"] == "nem começou":
                raise RuntimeError("não encontrei o vídeo")
            job["engine"] = m = Motor(cancel)
            self.motores.append(m)
            if job["acao"] == "erro":
                raise RuntimeError("não deu para exportar")
            if job["acao"] == "cancelar":
                cancel.set()
                raise Cancelled()
            job["vista"] = types.SimpleNamespace(placar=dict(numero="97%"))
            return types.SimpleNamespace(segments=[1], fps_conversions=[]), m, None
        with patch.object(janela, "rodar", rodar):
            janela.Janela._queue_work(painel, 1)
        eventos = []
        while not painel.events.empty():
            eventos.append(painel.events.get()[0])
        self.assertEqual(eventos[-1], "qend", "a fila não avisou que terminou")
        return painel

    def test_erro_nao_para_a_fila(self):
        p = self.roda("nem começou", "erro", "ok")
        self.assertEqual([j["state"] for j in p.jobs], ["erro", "erro", "pronto"])
        self.assertEqual([j.get("err") for j in p.jobs], ["não encontrei o vídeo", "não deu para exportar", None])
        self.assertEqual(p.jobs[2]["done"], "pronta: 97% em português")
        self.assertEqual([m.fechado for m in self.motores], [True, False])
        self.assertFalse(p.cancel.is_set())

    def test_cancelar_devolve_o_episodio_e_para(self):
        p = self.roda("ok", "cancelar", "ok")
        self.assertEqual([j["state"] for j in p.jobs], ["pronto", "esperando", "esperando"])
        self.assertIsNone(p.jobs[1]["engine"])
        self.assertTrue(self.motores[1].fechado)

    def test_o_cancelar_da_fila_vale_para_o_motor(self):
        fila = threading.Event()
        uma = janela.CancelarUma(fila)
        self.assertFalse(uma.is_set())
        fila.set()
        self.assertTrue(uma.is_set())
        fila.clear()
        uma.set()
        self.assertEqual((uma.is_set(), fila.is_set()), (True, False))


class Uma(unittest.TestCase):
    """Uma comparação da fila, com um motor de mentira: o que ela deixa pronto."""

    def setUp(self):
        pasta = preparo.Pasta()
        self.addCleanup(pasta.cleanup)
        d = self.d = Path(pasta.name)
        for n in ("Red.Valley.S01E03.1080p.mkv", "Red Valley 3.mp4"):
            (d / n).touch()
        self.a, self.b = str(d / "Red.Valley.S01E03.1080p.mkv"), str(d / "Red Valley 3.mp4")
        self.r = Report(self.a, self.b, 100.0, 100.0, segments=[dict(a0=0.0, a1=90.0, v=1.0, c=0.0)])
        m = Montagem(self.a, [self.b], 25, 2500, [Pedaco(0, 2250, 0, 0.0)], tem={-1: 100.0, 0: 100.0})
        self.enterContext(patch.object(montagem, "GUARDADAS", d / "montagens"))
        self.enterContext(patch.object(montagem, "da_comparacao", lambda r: m))
        self.motor = types.SimpleNamespace(run=lambda: self.r)
        self.enterContext(patch.object(janela, "Engine", lambda *a, **k: self.motor))
        self.eventos = []

    def rodar(self, depois=None, **mais):
        self.job = dict(id=1, a=self.a, bs=[self.b], opts={}, nome=resumo.titulo(Path(self.a).stem), **mais)
        return janela.rodar(self.job, self.eventos.append, threading.Event(), depois)

    def test_guarda_a_timeline_e_o_relatorio(self):
        _, _, saiu = self.rodar()
        self.assertIsNone(saiu)
        g, = montagem.guardadas()
        self.assertEqual((g.nome, g.arq, g.vazios), ("Red Valley - Episódio 3", self.job["timeline"], 1))
        rel = self.job["relatorio"]
        self.assertEqual(rel.parent, self.d)
        self.assertIn("90% do vídeo tem português.", rel.read_text())
        self.assertTrue(rel.with_suffix(".json").is_file())
        self.assertEqual([e[0] for e in self.eventos if e[0] != "progress"], ["qcompared"])

    def test_a_timeline_ja_nasce_com_o_som_no_lugar(self):
        """A pessoa pode abrir ela com o resto da fila ainda rodando."""
        vistos = []

        def medir(m, progresso, parar, calma):
            progresso(.5)
            return [Medida(0, 0.0, 0.0, 90.0, .05, "musica")], [], [], []
        with patch.object(Montagem, "medir", medir):
            self.rodar(lambda job, r, eng, andamento, put: vistos.append(Montagem.ler(job["timeline"])))
        m, = vistos                                        # (ela já está guardada quando a exportação começa)
        self.assertEqual((m.falta_medir(), m.mexida, m.nome), (set(), False, "Red Valley - Episódio 3"))
        self.assertAlmostEqual(m.toca(0)[0][0][1], .05)
        self.assertIn(("progress", .5, "Acertando o som do português…"), self.eventos)

    def test_se_o_som_nao_da_para_medir_ela_vai_assim_mesmo(self):
        with patch.object(Montagem, "medir", side_effect=OSError("o disco saiu")):
            self.rodar()
        self.assertEqual(Montagem.ler(self.job["timeline"]).falta_medir(), {(0, 0.0)})

    def test_cancelar_enquanto_o_som_e_medido(self):
        def medir(m, progresso, parar, calma):
            cancelar.set()
            self.assertTrue(parar())
            raise RuntimeError("parou")
        cancelar = threading.Event()
        job = dict(id=1, a=self.a, bs=[self.b], opts={}, nome=None)
        with patch.object(Montagem, "medir", medir), self.assertRaises(Cancelled):
            janela.rodar(job, self.eventos.append, cancelar, lambda *a: self.fail("exportou uma que foi cancelada"))
        self.assertEqual(len(montagem.guardadas()), 1)

    def test_quem_exporta_grava_o_seu_relatorio(self):
        antes = set(self.d.iterdir())
        _, _, saiu = self.rodar(lambda job, r, eng, andamento, put: ("a", "b", {}))
        self.assertEqual(saiu, ("a", "b", {}))
        self.assertEqual({x.name for x in set(self.d.iterdir()) - antes}, {"montagens"})

    def test_a_resposta_sobre_o_fps_chega_ao_motor(self):
        for mais, certo in ((dict(fps=True), True), (dict(fps=False), False), ({}, False)):
            self.rodar(**mais)
            self.assertIs(self.motor.normalize_pt_fps, certo)

    def test_nada_bate(self):
        """Sem nenhum trecho em comum, não há timeline para guardar nem o que exportar: só o relatório."""
        self.r.segments = []
        self.rodar(lambda *a: self.fail("não havia o que exportar"))
        self.assertEqual(montagem.guardadas(), [])
        self.assertIn("Nada bate", self.job["relatorio"].read_text())

    def test_video_que_sumiu(self):
        Path(self.b).unlink()
        with self.assertRaisesRegex(RuntimeError, "não encontrei Red Valley 3.mp4"):
            self.rodar()


if __name__ == "__main__":
    unittest.main()
