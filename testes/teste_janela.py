"""Testes da janela da comparação, escondida e com um motor de mentira: o resultado, a anotação dos capítulos, os últimos episódios
e o que cada botão pode fazer. Nada é copiado para a área de transferência de verdade, nem gravado fora da pasta do teste."""
import gc
import json
import os
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import preparo
import app
import janela
import montagem
import nucleo
import resumo
import teste_resumo
from teste_resumo import comparacao, problema


class ComJanela(unittest.TestCase):
    def setUp(self):
        pasta = preparo.Pasta()
        self.addCleanup(pasta.cleanup)
        self.d = Path(pasta.name)
        self.copiado, self.avisos = [], []
        for onde, nome, f in (
                (montagem, "GUARDADAS", self.d / "montagens"), (nucleo, "grab", lambda *a, **k: ()),
                (tk.Misc, "clipboard_clear", lambda w: self.copiado.clear()), (tk.Misc, "clipboard_append", lambda w, t: self.copiado.append(t)),
                (janela.messagebox, "showwarning", lambda t, m, detail="": self.avisos.append((t, m, detail))),
                (janela.messagebox, "showerror", lambda t, m, detail="": self.avisos.append((t, m, detail)))):
            self.enterContext(patch.object(onde, nome, f))
        try:
            self.w = app.App()
        except tk.TclError:
            self.skipTest("sem tela")
        self.w.withdraw()
        self.addCleanup(self.fechar)

    def fechar(self):
        self.w._close()
        self.w = None
        gc.collect()

    def viver(self, ate, s=15):
        fim = time.monotonic() + s
        while time.monotonic() < fim and not ate():
            self.w.update()
            time.sleep(.005)
        self.assertTrue(ate(), f"não aconteceu em {s} s {self.avisos}")

    def mostra(self, *a, **k):
        r, m = comparacao(*a, **k)
        v = resumo.olhar(r, m)
        self.w._finish(r, v)
        return r, v

    def linhas(self, tabela):
        return [cs[0][0] if k is None else k for k, cs in tabela.dados]


class Resultado(ComJanela):
    def test_o_que_falta_vem_primeiro_e_ja_escolhido(self):
        w = self.w
        self.mostra(100, [(0, 50, 0, 0), (52, 100, 0, 60)], original="/x/Red.Valley.S01E03.1080p.mkv", problemas=[
            problema("Trecho extra no português", 20, 20, 20, 23), problema("Cena cortada", 50, 52, 50, 50)])
        self.assertEqual((w.numero["text"], w.frase["text"]), ("98%", "Red Valley - Episódio 3"))
        self.assertEqual(self.linhas(w.lista), ["FICAM SEM SOM EM PORTUGUÊS (1)", 1, "SÓ PARA SABER: NÃO PRECISA FAZER NADA (1)", 0])
        self.assertEqual((w.ponto, w.lista.sel, w.mapa.sel), (1, [1], 1))
        self.assertIn("Falta uma cena.", w.detalhe["text"])
        w._ponto(0)                                        # um clique na barra
        self.assertEqual((w.lista.sel, w.mapa.sel), ([0], 0))
        self.assertIn("Um pedaço a mais.", w.detalhe["text"])
        self.assertIn("No original, em 00:00:20.000; no português, de 00:00:20.000 a 00:00:23.000.", w.detalhe["text"])
        self.assertIs(w.agora, w.resultado)

    def test_bate_tudo_e_nada_bate(self):
        w = self.w
        self.mostra(100, [(0, 100, 0, 0)])
        self.assertEqual(self.linhas(w.lista), ["NÃO FALTA NADA EM PORTUGUÊS"])
        self.assertTrue(w.btn_editor.vivo)
        self.mostra(100, [])
        self.assertEqual((w.numero["text"], self.linhas(w.lista)), ("0%", ["NENHUM TRECHO EM COMUM"]))
        self.assertFalse(w.btn_editor.vivo, "não há o que montar")

    def test_a_lista_ou_o_texto(self):
        w = self.w
        self.mostra(100, [(0, 90, 0, 0)], problemas=[problema("Final ausente no português", 90, 100)])
        w._trocar_lista()
        self.assertEqual([bool(x.winfo_manager()) for x in (w.lista, w.em_texto, w.direita)], [False, True, False])
        self.assertIn("não existe no português", w.em_texto.dados[1][1][0][0])
        w._trocar_lista()
        self.assertEqual([bool(x.winfo_manager()) for x in (w.lista, w.em_texto, w.direita)], [True, False, True])

    def test_comparar_so_chama_a_atencao_se_ha_algo_novo_para_comparar(self):
        w = self.w
        w._videos("/x/O.mkv", ["/x/PT 1.mkv"])
        cor = w.btn_run.cor
        self.assertEqual(cor, janela.DESTAQUE)
        self.mostra(100, [(0, 100, 0, 0)])
        self.assertNotEqual(w.btn_run.cor, cor, "o próximo passo é montar, não comparar de novo")
        w._videos(portugueses=["/x/PT 2.mkv"])
        self.assertEqual(w.btn_run.cor, cor)


class Anotacao(ComJanela):
    SEGS = [(0, 4, 0, 10), (4, 60, 1, 0), (123, 1300, 1, 60), (1300, 2600, 2, 0), (2605, 2620, 3, 0), (2620, 2640, 4, 0)]

    def episodio(self, n=11):
        return self.mostra(2700, self.SEGS, nomes=teste_resumo.Capitulos.NOMES, dura_pt=2700, original=f"/x/S01E{n} Silver Harbor - Episode {n}.mkv")

    def test_um_video_so_nao_tem_anotacao(self):
        self.mostra(100, [(0, 100, 0, 0)])
        self.assertFalse(self.w.balanco.winfo_manager())

    def test_ja_vem_pronta_e_o_botao_copia(self):
        w = self.w
        self.episodio()
        self.assertTrue(w.balanco.winfo_manager())
        certo = "Silver Harbor - Episódio 11\n───────────────\nCapítulos: 39 + 40\nCenas do próximo episódio: 41 + 42"
        self.assertEqual(w.anota.ler(), certo)
        self.assertEqual([(t, [f[1] for f in fs]) for t, fs in w.etiquetas.grupos], [
            ("CAPÍTULOS DESTE EPISÓDIO", ["39", "40"]), ("CENAS DO PRÓXIMO", ["41", "42"]), ("SÓ DE PASSAGEM", ["38"])])
        w.anota.copiar()
        self.assertEqual((self.copiado, w.anota.botao["text"]), ([certo], "Copiado"))

    def test_um_clique_tira_ou_poe_um_capitulo_sem_mexer_no_titulo(self):
        w = self.w
        self.episodio()
        w.anota.por(w.anota.ler().replace("Silver Harbor - Episódio 11", "Porto, o 11"))
        k = next(k for k, c in enumerate(w.vista.capitulos) if c.nome == "38")
        w.etiquetas.mudou(k)
        self.assertIn("Capítulos: 38 + 39 + 40", w.anota.ler())
        self.assertEqual(w.anota.ler().splitlines()[0], "Porto, o 11")
        self.assertIn("Clique para tirar da anotação", w.do_mapa["text"])
        w.etiquetas.mudou(k)
        self.assertIn("Capítulos: 39 + 40", w.anota.ler())

    def test_o_formato_e_o_titulo_valem_para_o_proximo(self):
        w = self.w
        self.episodio()
        w._outro_formato()
        w._outro_formato()
        self.assertEqual(w.anota.ler(), "Silver Harbor - Episódio 11 = 39 + 40 + cenas do próximo episódio (41 + 42)")
        w.anota.por(w.anota.ler().replace("Silver Harbor - Episódio 11", "Jardim Azulado 11"))
        w.anota.copiar()
        self.episodio(12)
        self.assertEqual(w.anota.ler(), "Jardim Azulado 12 = 39 + 40 + cenas do próximo episódio (41 + 42)")


class ComMotor(ComJanela):
    """Com os vídeos nos quadros, e um motor que já sabe a resposta."""

    def setUp(self):
        super().setUp()
        for n in ("O.mkv", "PT 1.mkv"):
            (self.d / n).touch()
        self.a, self.b = str(self.d / "O.mkv"), str(self.d / "PT 1.mkv")
        self.r, self.m = comparacao(100, [(0, 90, 0, 0)], original=self.a)
        self.r.b, self.r.geometry = self.b, "tela inteira"
        self.faz = lambda: self.r
        self.motor = SimpleNamespace(run=lambda: self.faz(), close=lambda: None)
        self.enterContext(patch.object(janela, "Engine", lambda *a, **k: self.motor))
        self.enterContext(patch.object(janela, "fps_longe", lambda jobs: ()))    # (os vídeos daqui são arquivos vazios)
        self.enterContext(patch.object(montagem, "da_comparacao", lambda r: self.m))
        self.enterContext(patch.object(janela.Janela, "_por_que_nao", lambda w, v: ""))
        self.enterContext(patch.object(janela, "adiantar_o_som", lambda m, parar: None))
        self.w._videos(self.a, [self.b])


class Comparar(ComMotor):
    """Do botão Comparar até a tela do resultado."""

    def test_do_comeco_ao_fim(self):
        w = self.w
        self.assertEqual(w.status.get(), "Confira os dois quadros e clique em Comparar.")
        w._start()
        self.assertTrue(w.busy and w.andamento.winfo_manager())
        self.assertFalse(w.btn_run.vivo)
        self.viver(lambda: not w.busy)
        self.assertEqual((w.numero["text"], w.agora, w.andamento.winfo_manager()), ("90%", w.resultado, ""))
        self.assertIn("Comparado em", w.status.get())
        self.assertIn("Enquadramento: tela inteira.", w.status.get())
        self.assertTrue(w.btn_run.vivo)
        u, = w.lembra["ultimos"]
        self.assertEqual((u["a"], u["bs"]), (self.a, [self.b]))

    def test_um_erro_volta_para_o_comeco(self):
        def falha():
            raise RuntimeError("não deu")
        self.faz = falha
        self.w._start()
        self.viver(lambda: not self.w.busy)
        self.assertEqual((self.w.agora, self.avisos), (self.w.inicio, [("Erro", "não deu", "")]))

    def test_um_aviso_com_erro_nao_deixa_a_janela_surda(self):
        w = self.w
        with patch.object(w, "_ev_passando", side_effect=ZeroDivisionError), patch.object(w, "report_callback_exception"):
            w.events.put(("passando", True))
            w.events.put(("error", "chegou"))
            self.viver(lambda: self.avisos)
        self.assertEqual(self.avisos[0][1], "chegou")


class Cache(ComMotor):
    """Apagar o cache: cancelar, só apagar, ou apagar e comparar de novo."""

    def setUp(self):
        super().setUp()
        self.apagou, self.botoes = [], None
        self.enterContext(patch.object(nucleo, "cache_usage", lambda: (3, 2.5e9)))
        self.enterContext(patch.object(nucleo, "clear_cache", lambda: self.apagou.append(1) or (3, 2.5e9)))

    def escolhe(self, nome):
        def pergunta(w, titulo, texto, botoes, enter):
            self.botoes = {n: pode for n, _, pode in botoes}
            return next(x for n, x, _ in botoes if n == nome)
        with patch.object(janela.Janela, "_perguntar", pergunta):
            self.w._ask_clear_cache()

    def test_cancelar(self):
        self.escolhe("Cancelar")
        self.assertEqual((self.apagou, self.w.busy), ([], False))

    def test_so_apagar(self):
        self.escolhe("Só apagar")
        self.assertEqual((self.apagou, self.w.busy, self.w.status.get()), ([1], False, "Cache apagado: 3 arquivos, 2,5 GB liberados."))

    def test_apagar_e_comparar_de_novo(self):
        self.escolhe("Apagar e comparar de novo")
        self.assertEqual((self.apagou, self.w.busy), ([1], True))
        self.viver(lambda: not self.w.busy)
        self.w._videos("", [])
        self.escolhe("Cancelar")
        self.assertEqual(self.botoes, {"Cancelar": True, "Só apagar": True, "Apagar e comparar de novo": False})


class Ultimos(ComJanela):
    def test_um_clique_traz_os_videos_de_volta(self):
        w = self.w
        for n in ("O.mkv", "1.mkv"):
            (self.d / n).touch()
        a, b, sumiu = (str(self.d / n) for n in ("O.mkv", "1.mkv", "2.mkv"))
        w._lembrar_videos(a, [b, sumiu], [])
        w._mostrar_ultimos()
        self.assertEqual(w.ultimos.dados[0][1][0][0], "O")
        w.ultimos.escolher(0)
        self.assertEqual((w.original, w.portugueses), (a, [b]))
        self.assertIn("1 vídeo(s) desta comparação não estão mais onde estavam", w.status.get())

    def test_so_os_oito_ultimos_e_cada_um_uma_vez(self):
        for k in (*range(10), 9, 5):
            self.w._lembrar_videos(f"{k}.mkv", ["x"], [])
        self.assertEqual([u["a"][0] for u in self.w.lembra["ultimos"]], list("59876432"))


class Memoria(unittest.TestCase):
    def test_grava_le_e_aguenta_um_arquivo_estragado(self):
        with preparo.Pasta() as d, patch.dict(os.environ):
            del os.environ["DUBVOLTA_SEM_HISTORICO"]
            arq = Path(d) / "pasta" / "janela.json"
            janela.Memoria(arq).guardar(formato=2)
            self.assertEqual(json.loads(arq.read_text()), {"formato": 2})
            self.assertEqual(janela.Memoria(arq)["formato"], 2)
            self.assertEqual([x.name for x in arq.parent.iterdir()], ["janela.json"])
            arq.write_text("{estragado")
            self.assertEqual(janela.Memoria(arq), {})

    def test_nos_testes_ela_nem_le_nem_grava(self):
        with preparo.Pasta() as d:
            arq = Path(d) / "janela.json"
            arq.write_text('{"formato": 1}')
            m = janela.Memoria(arq)
            m.guardar(formato=2)
            self.assertEqual((m, arq.read_text()), ({"formato": 2}, '{"formato": 1}'))


if __name__ == "__main__":
    unittest.main()
