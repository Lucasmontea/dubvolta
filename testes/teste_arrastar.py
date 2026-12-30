"""Testes de arrastar vídeos para a janela: quem é o original, quem vai com quem e o caminho pelo Windows."""
import ctypes
import struct
import unittest
from pathlib import Path
from unittest.mock import patch

import preparo
import app
import arrastar
import nucleo
from sistema import subprocess

SPA, ENG, UND, NADA, POR, DUAL = ["spa"], ["eng"], ["und"], [""], ["por"], ["por", "eng"]
WEB = "Serie.Exemplo.S01E00{}.1080p.WEB-DL.DUAL.AAC2.0.AV1-GRUPO.mkv"


def quem(falta=None, **marcas):
    """marcas: idioma=[nomes]. Retorna (originais, portugueses, dúvida)."""
    faixas = {n: (globals()[k], [""] * len(globals()[k])) for k, ns in marcas.items() for n in ns}
    a = arrastar.definir(sorted(faixas, key=arrastar.ordem), faixas, falta)
    return a.originais, a.portugueses, a.duvida


class QuemEQuem(unittest.TestCase):
    def test_original_marcado_em_espanhol(self):
        orig, pt = [f"{k}.mkv" for k in range(1, 6)], [f"cdu 0{k}.mp4" for k in range(1, 6)]
        self.assertEqual(quem(SPA=orig, UND=pt), (orig, pt, False))

    def test_portugues_com_duas_dublagens(self):
        self.assertEqual(quem(SPA=["x.mkv"], DUAL=[WEB.format(2)]), (["x.mkv"], [WEB.format(2)], False))

    def test_edicao_marca_ingles_no_original(self):
        pt = ["03.mkv", "04.mkv", WEB.format(3)]
        self.assertEqual(quem(ENG=["04edited.mp4"], NADA=pt[:2], DUAL=pt[2:]), (["04edited.mp4"], pt, False))

    def test_so_o_portugues_e_marcado(self):
        self.assertEqual(quem(POR=["b.mp4"], UND=["a.mp4"]), (["a.mp4"], ["b.mp4"], False))

    def test_nome_desempata(self):
        self.assertEqual(quem(ENG=["¡SU ESPOSO SIGUE VIVO! [1sh0].mp4", "cap 3 dublado.mp4"]),
                         (["¡SU ESPOSO SIGUE VIVO! [1sh0].mp4"], ["cap 3 dublado.mp4"], False))
        self.assertIsNone(arrastar.papel("Esperanza 03.mkv"))       # "esp" só vale como palavra inteira

    def test_sem_nenhuma_pista_pergunta(self):
        self.assertEqual(quem(UND=["serie.mp4", "05.mkv", "06.mkv"]), (["serie.mp4"], ["05.mkv", "06.mkv"], True))
        self.assertTrue(quem(UND=["05.mkv", "06.mkv"])[2])

    def test_metade_que_falta(self):
        pt = ["03.mkv", "04.mkv"]
        self.assertEqual(quem("pt", NADA=pt), ([], pt, False))
        self.assertEqual(quem("orig", NADA=pt), (pt, [], False))
        self.assertEqual(quem("pt", NADA=["03.mkv"], DUAL=[WEB.format(2)]), ([], ["03.mkv", WEB.format(2)], False))
        self.assertEqual(quem("pt", SPA=["1.mkv"], UND=["b.mp4"]), (["1.mkv"], ["b.mp4"], False))   # vieram as duas

    def test_pasta_vale_pelos_videos_dela(self):
        with preparo.Pasta() as d:
            for n in ("10.mkv", "9.mkv", "9.srt", ".x.mkv", "x.txt", "t (legenda sincronizada).srt", "t (legenda forçada sincronizada).srt"):
                (Path(d) / n).touch()
            solto = Path(d) / "9.mkv"
            vs, fora = arrastar.videos([d, solto, Path(d) / "9.srt", Path(d) / "x.txt"])
            self.assertEqual([Path(v).name for v in vs], ["9.mkv", "10.mkv"])
            self.assertEqual([Path(f).name for f in fora], ["x.txt"])
            self.assertEqual([Path(x).name for x in arrastar.legendas([d])], ["9.srt"])    # (menos as que o programa fez)

class QuemComQuem(unittest.TestCase):
    def pares(self, orig, pt):
        p, sozinhos, como = arrastar.juntar(orig, pt)
        return [(o, *bs) for o, bs in p], sozinhos, como

    def test_pelo_numero(self):
        self.assertEqual(self.pares(["2.mkv", "10.mkv"], ["cdu 10.mp4", "cdu 02.mp4"]),
                         ([("2.mkv", "cdu 02.mp4"), ("10.mkv", "cdu 10.mp4")], [], "número"))
        self.assertEqual(self.pares(["Serie S01E01.mkv", "Serie S01E02.mkv"], ["sm 01 TLN 2024-03-25.mkv", "sm 02 TLN 2024-03-26.mkv"])[0],
                         [("Serie S01E01.mkv", "sm 01 TLN 2024-03-25.mkv"), ("Serie S01E02.mkv", "sm 02 TLN 2024-03-26.mkv")])

    def test_episodio_em_partes(self):
        self.assertEqual(self.pares(["1.mkv", "2.mkv"], ["c 1 a.mp4", "c 1 b.mp4", "c 2 a.mp4"])[0],
                         [("1.mkv", "c 1 a.mp4", "c 1 b.mp4"), ("2.mkv", "c 2 a.mp4")])

    def test_falta_um_portugues(self):
        self.assertEqual(self.pares(["1.mkv", "2.mkv", "3.mkv"], ["c 1.mp4", "c 3.mp4"]),
                         ([("1.mkv", "c 1.mp4"), ("3.mkv", "c 3.mp4")], ["2.mkv"], "número"))

    def test_numeros_que_nao_combinam(self):
        a, b = "manifest_2026-12-23_12-15-16.mkv", "manifest_2026-12-23_12-27-13.mkv"
        self.assertEqual(self.pares([b, a], ["sm 02 TLN.mkv", "sm 03 TLN.mkv"]),
                         ([(a, "sm 02 TLN.mkv"), (b, "sm 03 TLN.mkv")], [], "ordem"))
        pt = ["03.mkv", "04.mkv", "05.mkv", WEB.format(2)]
        self.assertEqual(self.pares(["02edited.mp4", "04edited.mp4"], pt),
                         ([("02edited.mp4", *pt), ("04edited.mp4", *pt)], [], "todos"))


class NoPainel(unittest.TestCase):
    def setUp(self):
        self.w = app.App()
        self.w.withdraw()
        self.addCleanup(self.fecha)
        self.avisos = []
        for f in ("showwarning", "showerror"):
            p = patch.object(app.messagebox, f, side_effect=lambda t, m: self.avisos.append(t))
            p.start()
            self.addCleanup(p.stop)

    def fecha(self):
        self.w.editor.fechar()                             # (as tarefas dele, só ele pode cancelar)
        for pendente in self.w.tk.splitlist(self.w.tk.call("after", "info")):
            self.w.after_cancel(pendente)
        self.w.destroy()

    def solta(self, orig=(), pt=(), legendas=()):
        self.w._definidos(arrastar.Achado(list(orig), list(pt), legendas=list(legendas)), "")

    def campos(self):
        return self.w.path_a.get(), self.w._pt_paths()

    def fila(self):
        return [(j["a"], *j["bs"]) for j in self.w.jobs]

    def test_um_original_preenche_os_campos(self):
        self.solta(["1.mkv"], ["a.mp4", "b.mp4"])
        self.assertEqual(self.campos(), ("1.mkv", ["a.mp4", "b.mp4"]))
        self.solta(pt=["c.mp4"])                           # só o português: o original continua
        self.assertEqual(self.campos(), ("1.mkv", ["c.mp4"]))
        self.assertFalse(self.w.jobs)

    def test_muitos_videos_nao_empurram_o_resto_da_janela(self):
        w, pts = self.w, [f"Cap {k:03d}.mkv" for k in range(1, 30)]
        w.geometry("1440x820+20+40")
        w.deiconify()
        w.lower()

        def assenta():
            for _ in range(5):
                w.update()

        def aparece(k):
            """A linha do k-ésimo vídeo está inteira na parte visível da lista?"""
            y, h = w.pt_rows[k - 2][2].winfo_y() - w.pt_canvas.canvasy(0), w.pt_rows[k - 2][2].winfo_height()
            return 0 <= y and y + h <= w.pt_canvas.winfo_height()

        def fim(x):
            return x.winfo_rooty() + x.winfo_height() - w.winfo_rooty()
        self.solta(["5.mp4"], pts)
        assenta()
        self.assertEqual(self.campos(), ("5.mp4", pts))
        self.assertEqual(w.pt_titulo.get(), "2. Vídeos em português (29)")
        for x in (w.btn_run, w.btn_editor, w.prog_frame, w.tabs):
            self.assertTrue(x.winfo_ismapped() and fim(x) <= w.winfo_height(), x)
        self.assertGreater(w.tabs.winfo_height(), .45 * w.winfo_height())            # (numa tela menor, a janela não chega a 820)
        self.assertEqual((w.pt_barra.winfo_ismapped(), aparece(2), aparece(29)), (1, True, False))
        w.pt_rows[3][2].event_generate("<MouseWheel>", delta=-120)       # uma volta do mouse: uma linha
        assenta()
        self.assertEqual((aparece(2), aparece(3)), (False, True))
        w.pt_rows[3][2].event_generate("<MouseWheel>", delta=-120 * 40)
        assenta()
        self.assertTrue(aparece(29))
        w.pt_canvas.yview_moveto(0)
        w.pt_rows[19][2].event_generate("<FocusIn>")                     # (a tecla Tab chegou nele)
        assenta()
        self.assertTrue(aparece(21))
        with patch.object(app.filedialog, "askopenfilenames", return_value=("mais.mkv",)):
            w._add_pt_click()
        assenta()
        self.assertEqual((self.campos()[1], aparece(30)), (pts + ["mais.mkv"], True))
        self.solta(pt=pts[:3])
        assenta()
        self.assertEqual((w.pt_barra.winfo_ismapped(), aparece(2), aparece(3)), (0, True, True))
        w._remove_pt_row(w.pt_rows[0][0])
        w._remove_pt_row(w.pt_rows[0][0])
        assenta()
        self.assertEqual((self.campos()[1], w.pt_canvas.winfo_ismapped(), w.pt_titulo.get()), (pts[:1], 0, "2. Vídeo em português"))

    def test_varios_originais_viram_a_fila(self):
        self.solta(["1.mkv", "2.mkv"], ["c 1.mp4", "c 2.mp4"])
        self.assertEqual(self.fila(), [("1.mkv", "c 1.mp4"), ("2.mkv", "c 2.mp4")])
        self.solta(["1.mkv", "2.mkv"], ["c 1.mp4", "c 2.mp4"])
        self.assertEqual(len(self.w.jobs), 2)              # de novo: não repete

    def test_as_duas_metades_em_duas_vezes(self):
        certo = [("1.mkv", "c 1.mp4"), ("2.mkv", "c 2.mp4")]
        self.solta(["1.mkv", "2.mkv"])
        self.assertIn("Agora arraste", self.w.status.get())
        self.solta(pt=["c 1.mp4", "c 2.mp4"])
        self.assertEqual(self.fila(), certo)
        self.w.jobs.clear()
        self.solta(pt=["c 1.mp4", "c 2.mp4"])              # agora o português primeiro
        self.solta(["1.mkv", "2.mkv"])
        self.assertEqual((self.fila(), self.campos()), (certo, ("", [])))
        self.assertFalse(self.avisos)

    def test_original_sem_portugues_avisa(self):
        self.solta(["1.mkv", "2.mkv", "3.mkv"], ["c 1.mp4", "c 3.mp4"])
        self.assertEqual((len(self.w.jobs), self.avisos), (2, ["Sem português"]))

    def test_legenda_solta_com_os_videos(self):
        with preparo.Pasta() as d:
            legs = [str(Path(d) / f"ep {n}.srt") for n in (1, 2)]
            for x in legs:
                Path(x).write_text("1\n00:00:01,000 --> 00:00:02,000\nVocê também não vem com ele?\n")
            self.solta(["1.mkv"], ["c 1.mkv"], legs[:1])
            self.assertEqual((self.w.legs, self.w.leg_txt.get()), (legs[:1], "ep 1.srt"))
            self.solta(["1.mkv"], ["c 2.mkv"])             # outro português: a legenda de antes não é dele
            self.assertEqual((self.w.legs, self.w.leg_txt.get()), ([], app.SEM_LEG))
            self.solta(legendas=legs[1:])                  # só a legenda: os vídeos continuam
            self.assertEqual((self.w.legs, self.campos()), (legs[1:], ("1.mkv", ["c 2.mkv"])))
            self.w._set_legs([])
            self.solta(["1.mkv", "2.mkv"], ["c 1.mkv", "c 2.mkv"], legs)       # na fila, cada um com a sua
            self.assertEqual([(j["a"], j["legs"]) for j in self.w.jobs], [("1.mkv", legs[:1]), ("2.mkv", legs[1:])])
            self.assertEqual(self.w.legs, [])

    def test_legendas_que_chegam_antes_dos_portugueses(self):
        with preparo.Pasta() as d:
            legs = [str(Path(d) / f"ep {n}.srt") for n in (1, 2)]
            for x in legs:
                Path(x).write_text("1\n00:00:01,000 --> 00:00:02,000\nVocê também não vem com ele?\n")
            self.solta(["1.mkv", "2.mkv"], legendas=legs)
            self.assertIn("Agora arraste", self.w.status.get())
            self.solta(pt=["c 1.mkv", "c 2.mkv"])
            self.assertEqual([j["legs"] for j in self.w.jobs], [legs[:1], legs[1:]])

    def test_cancelar_a_pergunta_nao_muda_nada(self):
        self.w.path_a.set("x.mkv")
        with patch.object(self.w, "_perguntar_originais", return_value=None):
            self.w._definidos(arrastar.Achado(["a.mp4"], ["b.mp4"], duvida=True), "")
        self.assertEqual(self.campos(), ("x.mkv", []))
        with patch.object(self.w, "_perguntar_originais", return_value=["b.mp4"]):
            self.w._definidos(arrastar.Achado(["a.mp4"], ["b.mp4"], duvida=True), "")
        self.assertEqual(self.campos(), ("b.mp4", ["a.mp4"]))


class SemImagem(unittest.TestCase):
    """Um download que falhou pode deixar no arquivo só a legenda (foi o que fez o painel dizer "list index out of range")."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = preparo.Pasta()
        cls.addClassCleanup(cls.tmp.cleanup)
        d = Path(cls.tmp.name)
        (d / "x.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nOi\n")

        def grava(nome, *args):
            subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(d / nome)], check=True)
        imagem, som = ("-f", "lavfi", "-i", "testsrc=s=64x36:r=25:d=1"), ("-f", "lavfi", "-i", "sine=d=1")
        grava("orig.mp4", *imagem)
        grava("Cap 1.mkv", *imagem, *som)
        grava("Cap 2.mkv", "-i", str(d / "x.srt"))
        grava("Cap 3.mkv", "-i", str(d / "x.srt"), *som, "-map", "0", "-map", "1")
        (d / "Cap 4.mp4").write_bytes(bytes(5000))
        (d / "Cap 5.mkv").touch()
        cls.orig, *cls.caps = [str(d / n) for n in ("orig.mp4", "Cap 1.mkv", "Cap 2.mkv", "Cap 3.mkv", "Cap 4.mp4", "Cap 5.mkv")]

    def setUp(self):
        self.w = app.App()
        self.w.withdraw()
        self.addCleanup(NoPainel.fecha, self)
        self.perguntas, self.erros, self.motores, self.resposta = [], [], [], True

        def pergunta(titulo, msg, detail=""):
            self.perguntas.append((msg, detail))
            return self.resposta

        def motor(a, b, *_, **k):
            self.motores.append((a, b))
            raise RuntimeError("chegou até aqui")
        for onde, nome, f in ((app.messagebox, "askyesno", pergunta), (app, "Engine", motor),
                              (app.messagebox, "showerror", lambda t, m, detail="": self.erros.append((m, detail)))):
            p = patch.object(onde, nome, f)
            p.start()
            self.addCleanup(p.stop)

    def compara(self, *caps):
        self.w.path_a.set(self.orig)
        self.w._set_pts(list(caps))
        self.w._start()
        if self.w.busy:
            self.w.worker.join(10)
            self.w.busy = False

    def test_o_que_falta_em_cada_arquivo(self):
        self.assertEqual(nucleo.probe(self.caps[0])["fps"], 25)
        for cap, diz in zip(self.caps[1:], ("Cap 2.mkv: só tem legenda, sem imagem", "Cap 3.mkv: só tem som e legenda, sem imagem",
                                            "Cap 4.mp4: não abre (está incompleto ou não é um vídeo)",
                                            "Cap 5.mkv: não abre (está incompleto ou não é um vídeo)")):
            with self.assertRaises(nucleo.SemImagem) as e:
                nucleo.probe(cap)
            self.assertEqual(str(e.exception), diz)

    def test_compara_sem_eles(self):
        self.compara(*self.caps)
        (msg, detalhe), = self.perguntas
        self.assertEqual(msg, "4 vídeos em português não têm imagem. Comparar sem eles?")
        self.assertIn("Só tem legenda, sem imagem:\nCap 2.mkv\n\n", detalhe)
        self.assertIn("um vídeo):\nCap 4.mp4\nCap 5.mkv\n\n", detalhe)
        self.assertNotIn("Cap 1.mkv", detalhe)
        self.assertEqual((self.w._pt_paths(), self.motores), (self.caps[:1], [(self.orig, self.caps[0])]))

    def test_dizer_nao_deixa_tudo_como_estava(self):
        self.resposta = False
        self.compara(*self.caps[:2])
        self.assertEqual(self.perguntas[0][0], "Um vídeo em português não tem imagem. Comparar sem ele?")
        self.assertEqual((self.w._pt_paths(), self.motores, self.w.busy), (self.caps[:2], [], False))

    def test_nenhum_tem_imagem(self):
        self.compara(*self.caps[1:3])
        self.assertEqual((self.perguntas, self.motores, len(self.erros)), ([], [], 1))
        self.assertIn("Cap 2.mkv", self.erros[0][1])

    def test_todos_tem_imagem_nao_pergunta(self):
        self.compara(self.caps[0])
        self.assertEqual((self.perguntas, self.erros, len(self.motores)), ([], [], 1))

    def test_original_sem_imagem(self):
        self.orig = self.caps[1]
        self.compara(self.caps[0])
        self.assertEqual((self.erros, self.motores), ([("Cap 2.mkv: só tem legenda, sem imagem", "")], []))

    def test_na_fila(self):
        self.w._enfileirar(self.orig, self.caps[:3])
        self.resposta = False
        with patch.object(self.w, "_queue_work") as comeca:
            self.w._queue_run()
            self.assertEqual((comeca.called, self.w.queue_running, self.w.jobs[0]["bs"]), (False, False, self.caps[:3]))
            self.resposta = True
            self.w._queue_run()
            self.assertEqual((comeca.called, self.w.jobs[0]["bs"]), (True, self.caps[:1]))


class PeloWindows(unittest.TestCase):
    def test_arquivo_solto_chega_ao_painel(self):
        """Um arrastar de mentira: a mesma lista de arquivos que o Explorer entrega, passada às funções que o Windows chama."""
        P, D, L = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_long
        k32 = ctypes.WinDLL("kernel32")
        k32.GlobalAlloc.restype, k32.GlobalAlloc.argtypes = P, [ctypes.c_uint, ctypes.c_size_t]
        k32.GlobalLock.restype, k32.GlobalLock.argtypes, k32.GlobalUnlock.argtypes = P, [P], [P]
        with preparo.Pasta() as d:
            nomes = ["ação 1.mkv", "ação 2.mkv"]
            for n in nomes:
                (Path(d) / n).touch()
            lista = struct.pack("<LllLL", 20, 0, 0, 0, 1) + ("\0".join(str(Path(d) / n) for n in nomes) + "\0\0").encode("utf-16-le")      # DROPFILES

            def entrega(_eu, _formato, meio):                  # GetData: a lista, na memória; quem pediu é que a solta
                h = k32.GlobalAlloc(2, len(lista))
                ctypes.memmove(k32.GlobalLock(h), lista, len(lista))
                k32.GlobalUnlock(h)
                meio[0], meio[1], meio[2] = 1, h, None
                return 0
            funcoes = [ctypes.WINFUNCTYPE(L, P, P, ctypes.POINTER(P))(entrega), ctypes.WINFUNCTYPE(L, P, P)(lambda _eu, _formato: 0)]
            funcoes = {3: funcoes[0], 5: funcoes[1]}           # as duas do IDataObject que interessam
            as_12 = (P * 12)(*(ctypes.cast(funcoes[n], P) if n in funcoes else None for n in range(12)))
            objeto = (P * 1)(ctypes.addressof(as_12))
            dados = P(ctypes.addressof(objeto))
            w = app.tk.Tk()
            self.addCleanup(w.destroy)
            w.withdraw()
            w.update()
            vistos, quer = [], [False]
            self.assertTrue(arrastar.ligar(w, lambda ps: vistos.append(ps), vistos.append, lambda: quer[0]))
            alvo = arrastar._vivos[-1][2]
            eu = ctypes.addressof(alvo)
            tabela = ctypes.cast(eu, ctypes.POINTER(ctypes.POINTER(P)))[0]

            def chama(n, *args):
                """Uma das funções da tabela, como o Windows a chama; devolve o que ela diz do cursor."""
                efeito = D(7)
                tipos = {3: (P, D, ctypes.c_int64, P), 4: (D, ctypes.c_int64, P), 5: (), 6: (P, D, ctypes.c_int64, P)}[n]
                f = ctypes.WINFUNCTYPE(ctypes.c_long, P, *tipos)(tabela[n])
                self.assertEqual(f(eu, *args, *([ctypes.addressof(efeito)] if tipos else [])), 0)
                return efeito.value
            self.assertEqual((chama(3, dados, 1, 0), chama(4, 1, 0), vistos), (0, 0, []))     # (o Editor na frente: nada aparece)
            chama(5)
            quer[0] = True
            self.assertEqual((chama(3, dados, 1, 0), chama(4, 1, 0)), (1, 1))
            chama(5)
            chama(3, dados, 1, 0)
            self.assertEqual(chama(6, dados, 1, 0), 1)
            soltos = vistos.pop()
            self.assertEqual(vistos, [False, True, False, True, False])
            self.assertEqual([Path(p).name for p in arrastar.videos(soltos)[0]], nomes)


if __name__ == "__main__":
    unittest.main()
