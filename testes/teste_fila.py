"""Testes da fila do painel: um episódio com erro não para os outros, e cancelar devolve o episódio para a fila."""
import queue
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import preparo
import app
import montagem
from montagem import ORIGINAL, Montagem, Pedaco
from sync_engine import Cancelled


class Motor:
    """No lugar do motor de verdade: só o que a fila usa quando algo dá errado."""
    def __init__(self, cancel):
        self.cancel = app.CancelarUma(cancel)
        self.fechado = False

    def close(self):
        self.cancel.set()
        self.fechado = True


class Fila(unittest.TestCase):
    def roda(self, *acoes):
        """Cada ação é o que acontece com um episódio: 'ok', 'nem começou', 'erro' ou 'cancelar'."""
        painel = types.SimpleNamespace(events=queue.Queue(), cancel=threading.Event(), qlock=threading.Lock(),
                                       _soltar_motor=app.App._soltar_motor)
        painel.jobs = [dict(id=k, state="esperando", acao=x) for k, x in enumerate(acoes)]
        self.motores = []

        def run_job(job, put, cancel):
            if job["acao"] == "nem começou":
                raise RuntimeError("não encontrei o vídeo")
            job["engine"] = m = Motor(cancel)
            self.motores.append(m)
            if job["acao"] == "erro":
                raise RuntimeError("não deu para montar")
            if job["acao"] == "cancelar":
                cancel.set()
                raise Cancelled()
            return types.SimpleNamespace(problems=[], fps_conversions=[]), m, None
        with patch.object(app, "run_job", run_job):
            app.App._queue_work(painel, 1)
        eventos = []
        while not painel.events.empty():
            eventos.append(painel.events.get()[0])
        self.assertEqual(eventos[-1], "qend", "a fila não avisou que terminou")
        return painel

    def test_uma_comparacao_vira_timeline_e_relatorio(self):
        """O episódio montado fica na lista do Editor; de novo, com os mesmos vídeos, é a mesma timeline."""
        with preparo.Pasta() as pasta, patch.object(montagem, "GUARDADAS", Path(pasta) / "montagens"):
            a, b = Path(pasta) / "original.mp4", Path(pasta) / "portugues.mp4"
            a.touch()
            b.touch()
            feito = lambda: Montagem(a, [b], "30000/1001", 300, [Pedaco(0, 100, 0, 5.0), Pedaco(160, 300, 0, 9.0)],      # noqa: E731
                                     tem={ORIGINAL: 10.0, 0: 60.0})
            r = types.SimpleNamespace(a=str(a), b=str(b), speed=1.0, dur_a=10.0, geometry="mesmo", problems=[], fps_conversions=[],
                                      segments=[dict(a0=0.0, a1=10.0, v=1.0, c=0.0)], pt_parts=lambda: [dict(path=str(b), name=b.name)],
                                      tcb=str, to_dict=dict)
            motor = types.SimpleNamespace(run=lambda: r, measure_map=lambda **k: mediu.append(k), on_problem=None)
            mediu, prontas = [], []
            with patch.object(app, "Engine", return_value=motor), patch.object(app.App, "_map_rows", staticmethod(lambda r: [])), \
                    patch.object(montagem, "da_comparacao", lambda r: feito()):
                for _ in range(2):
                    prontas.append(app.run_job(dict(id=1, a=str(a), bs=[str(b)], legs=["x.srt"]), lambda ev: None, threading.Event())[2])
            self.assertEqual((len(mediu), r.legendas, prontas[0][0]), (2, ["x.srt"], prontas[1][0]))
            self.assertEqual([(g.nome, g.vazios) for g in montagem.guardadas()], [("original", 1)])
            self.assertTrue((Path(pasta) / "original x portugues_relatorio.txt").is_file())

    def test_nada_bate_so_o_relatorio(self):
        with preparo.Pasta() as pasta:
            a, b = Path(pasta) / "original.mp4", Path(pasta) / "portugues.mp4"
            a.touch()
            b.touch()
            r = types.SimpleNamespace(a=str(a), b=str(b), speed=1.0, dur_a=10.0, geometry="mesmo", problems=[], fps_conversions=[], segments=[],
                                      pt_parts=lambda: [dict(path=str(b), name=b.name)], tcb=str, to_dict=dict)
            motor = types.SimpleNamespace(run=lambda: r)
            with patch.object(app, "Engine", return_value=motor), patch.object(app.App, "_map_rows", staticmethod(lambda r: [])):
                self.assertIsNone(app.run_job(dict(id=1, a=str(a), bs=[str(b)]), lambda ev: None, threading.Event())[2])
            self.assertEqual(len(list(Path(pasta).glob("*_relatorio.txt"))), 1)

    def test_erro_nao_para_a_fila(self):
        p = self.roda("nem começou", "erro", "ok")
        self.assertEqual([j["state"] for j in p.jobs], ["erro", "erro", "pronto"])
        self.assertEqual([j.get("err") for j in p.jobs], ["não encontrei o vídeo", "não deu para montar", None])
        self.assertEqual([m.fechado for m in self.motores], [True, False])
        self.assertFalse(p.cancel.is_set())

    def test_cancelar_devolve_o_episodio_e_para(self):
        p = self.roda("ok", "cancelar", "ok")
        self.assertEqual([j["state"] for j in p.jobs], ["pronto", "esperando", "esperando"])
        self.assertIsNone(p.jobs[1]["engine"])
        self.assertTrue(self.motores[1].fechado)

    def test_o_cancelar_da_fila_vale_para_o_motor(self):
        fila = threading.Event()
        uma = app.CancelarUma(fila)
        self.assertFalse(uma.is_set())
        fila.set()
        self.assertTrue(uma.is_set())
        fila.clear()
        uma.set()
        self.assertEqual((uma.is_set(), fila.is_set()), (True, False))


if __name__ == "__main__":
    unittest.main()
