"""Testes da aba Editor, com a janela escondida: cortar com Ctrl+B, descer o original, tirar um fade só, uma tela ou duas, a lista
do que falta, a lista de timelines, copiar um trecho de uma para outra, o som que se acerta sozinho, e gerar o arquivo. Nada se
ouve."""
import gc
import os
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import preparo
import app
import editor
import janela
import montagem
import nucleo
import sistema
from montagem import ORIGINAL, SR, Montagem, Pedaco
from teste_encaixe import atrasado, chiado, encaixe, gravar
from teste_tocador import SEM_AV, tocador, videos
from teste_tocador import montagem as nova
from sistema import subprocess


def setUpModule():
    """Uma leitura que ainda corre quando um teste acaba não pode ir parar no cache da pessoa."""
    pasta = preparo.Pasta(ignore_cleanup_errors=True)
    unittest.addModuleCleanup(pasta.cleanup)
    nucleo.CACHE = Path(pasta.name)


@unittest.skipUnless(tocador, SEM_AV)
class Janela(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pasta = preparo.Pasta()
        cls.addClassCleanup(pasta.cleanup)
        cls.d = Path(pasta.name)
        videos(cls.d)

    def setUp(self):
        pasta = preparo.Pasta(ignore_cleanup_errors=True)          # (uma onda ainda pode estar sendo guardada)
        self.addCleanup(pasta.cleanup)
        self.casa = Path(pasta.name)
        self.enterContext(patch.object(montagem, "GUARDADAS", self.casa / "montagens"))
        self.enterContext(patch.object(nucleo, "CACHE", self.casa / "cache"))
        self.perguntas, self.respostas = [], []

        def pergunta(titulo, txt, **k):
            self.perguntas.append(txt)
            return self.respostas.pop(0)
        self.enterContext(patch.object(editor.messagebox, "askyesno", pergunta))
        self.enterContext(patch.object(editor.messagebox, "showerror", lambda titulo, txt, **k: self.perguntas.append(txt)))
        try:
            self.r = tk.Tk()
        except tk.TclError:
            self.skipTest("sem tela")
        self.r.withdraw()
        self.r.geometry("1440x800")
        self.app = SimpleNamespace(report=None, busy=False, queue_running=False, status=tk.StringVar(self.r))
        self.abrir()

    def abrir(self, m=None):
        """O Editor com esta montagem: um buraco de 200 a 260."""
        self.ed = ed = editor.Editor(self.r, self.app)
        ed.pack(fill="both", expand=True)
        self.addCleanup(self.fechar, ed)
        self.r.update()
        ed.mostrar()
        ed._carregar(lambda: m or nova(self.d, buraco=True), "Montando…")
        self.viver(lambda: ed.toc)
        ed.toc.volume(0.0)
        self.desenhar()

    def desenhar(self):
        """Espera a timeline ficar pronta. (Escondida, a janela não diz às partes dela que tamanho têm.)"""
        tl = self.ed.tl
        if tl.larg < 500:
            tl.medir(330)
            tl._tamanho(SimpleNamespace(width=1254))
        self.viver(lambda: not tl.pendente)

    def fechar(self, ed):
        if ed.toc:
            ed.fechar()
        if self.r:
            self.r.destroy()
            self.r = self.app = self.ed = None
            gc.collect()                                               # (aqui, e não numa thread do teste seguinte)

    def viver(self, ate=lambda: False, s=15):
        fim = time.monotonic() + s
        while time.monotonic() < fim and not (r := ate()):
            self.r.update()
            time.sleep(.005)
        self.assertTrue(r, f"não aconteceu em {s} s {self.perguntas}")

    def tecla(self, *nomes):
        for n in nomes:
            self.ed.teclas[n]()

    def mouse(self, *pontos, shift=False):
        """Aperta no primeiro ponto, passa pelos outros e solta no último. Cada ponto: (frame, faixa)."""
        self.desenhar()
        tl = self.ed.tl
        e = [SimpleNamespace(x=tl.x(f), y=tl.y[faixa][0] + tl.y[faixa][1] / 2, state=int(shift)) for f, faixa in pontos]
        tl._passou(e[0])
        tl._apertou(e[0])
        for p in e[1:]:
            tl._arrastou(p)
        tl._largou(e[-1])
        self.r.update()

    def lista(self):
        return [(p.ini, p.fim, p.fonte) for p in self.ed.m.pedacos]


class Editar(Janela):
    def test_setas_param_em_todos_os_cortes(self):
        """↓ leva a agulha ao primeiro frame do clipe seguinte e ↑ ao do anterior, nas duas faixas, também tocando."""
        ed = self.ed
        ed.m.cortar(90, a2=False)                          # um corte só no original
        ed.m.cortar(400, original=False)                   # e um só no português
        ed._mudou()
        ed.ir(0)
        descendo = []
        for _ in range(6):
            self.tecla("<Down>")
            descendo.append(ed.toc.onde())
        self.assertEqual(descendo, [90, 200, 260, 400, 598, 598])        # (o buraco tem começo e fim; depois, o último frame)
        subindo = []
        for _ in range(6):
            self.tecla("<Up>")
            subindo.append(ed.toc.onde())
        self.assertEqual(subindo, [400, 260, 200, 90, 0, 0])
        ed.ir(300)
        self.tecla("<space>")
        self.viver(lambda: ed.toc.onde() > 300 or ed.recado["text"].startswith("Não consegui"))
        if not ed.toc.tocando:
            self.skipTest("este computador está sem saída de som")
        self.tecla("<Down>")
        self.assertTrue(ed.toc.tocando and 400 <= ed.toc.onde() < 430)

    def test_cortar_com_cmd_b_e_descer_o_original(self):
        """O pedido: Ctrl+B nas duas pontas do que falta, e arrastar o pedaço do original para baixo."""
        ed = self.ed
        ed.ir(150)
        self.tecla("<Down>")
        self.assertEqual((ed.toc.onde(), ed.tl.alvo()), (200, ("buraco", 200, 260)))
        self.tecla("<Escape>", "<Control-b>")
        ed.ir(260)
        self.tecla("<Control-b>")
        self.assertEqual(ed.m.do_original(), [(0, 200), (200, 260), (260, 599)])
        self.mouse((230, "a1"), (230, "a1"), (230, "fades"), (230, "a2"))
        self.assertEqual(self.lista(), [(0, 200, 0), (200, 260, ORIGINAL), (260, 599, 1)])
        self.assertEqual(ed.fa_tit["text"], "TUDO TEM SOM")
        self.mouse((230, "a2"), (230, "fades"), (230, "a1"))           # e de volta para cima
        self.assertEqual(ed.m.buracos(), [(200, 260)])
        self.tecla("<Control-z>")
        self.assertEqual(ed.m.buracos(), [])

    def test_sem_cortar_desce_o_tamanho_do_buraco(self):
        self.mouse((230, "a1"), (230, "a2"))
        self.assertEqual(self.lista()[1], (200, 260, ORIGINAL))

    def test_soltar_no_meio_do_caminho_nao_muda_nada(self):
        self.mouse((230, "a1"), (230, "a2"), (230, "a1"))
        self.assertEqual(self.ed.m.buracos(), [(200, 260)])
        self.assertFalse(self.ed.m._voltar)

    def test_inteiro_o_original_so_desce_cortado(self):
        self.mouse((100, "a1"), (100, "a2"))                           # em cima de português, e sem corte nenhum
        self.assertEqual(len(self.lista()), 2)
        self.assertIn("Ctrl+B", self.ed.recado["text"])

    def test_cmd_b_com_um_pedaco_escolhido_corta_so_ele(self):
        ed = self.ed
        ed.ir(100)
        self.mouse((50, "a2"))
        self.tecla("<Control-b>")
        self.assertEqual((self.lista()[:2], ed.m.cortes_a), ([(0, 100, 0), (100, 200, 0)], set()))
        ed.ir(150)
        self.tecla("<Escape>", "<Control-b>")                          # sem nada escolhido, corta tudo
        self.assertEqual((sorted(ed.m.cortes()), ed.m.cortes_a), ([100, 150], {150}))

    def test_lamina_corta_a_faixa_clicada(self):
        self.tecla("b")
        self.mouse((100, "v2"))
        self.assertEqual((sorted(self.ed.m.cortes()), self.ed.m.cortes_a), ([100], set()))
        self.mouse((50, "v1"))
        self.assertEqual((sorted(self.ed.m.cortes()), self.ed.m.cortes_a), ([100], {50}))

    def test_tirar_o_fade_de_um_corte_so(self):
        ed = self.ed
        ed.completar_tudo()
        ed.fades_em_todos()
        self.assertEqual(set(ed.m.fades), {200, 260})
        self.assertEqual(ed.fd_txt["text"], "2 de 2")
        self.mouse((200, "fades"))                                     # clica no fade e aperta Del
        self.assertEqual(ed.tl.alvo(), ("corte", 200))
        self.tecla("<BackSpace>")
        self.assertEqual(set(ed.m.fades), {260})
        self.tecla("<Control-t>")                                      # e põe de volta
        self.assertEqual(set(ed.m.fades), {200, 260})

    def test_apagar_e_completar_pelas_teclas(self):
        self.mouse((400, "a2"))
        self.tecla("<BackSpace>")
        self.assertEqual(self.ed.m.buracos(), [(200, 599)])
        self.tecla("c")
        self.assertEqual(self.lista(), [(0, 200, 0), (200, 599, ORIGINAL)])

    def test_arrastar_um_corte(self):
        ed = self.ed
        ed.completar_tudo()
        ed.tl.mostrar_perto(200, 260, 4, 10)
        self.mouse((260, "a2"), (280, "a2"), (290, "a2"))
        self.assertEqual(self.lista()[1:], [(200, 290, ORIGINAL), (290, 599, 1)])

    def test_editar_tocando_nao_para(self):
        ed = self.ed
        ed.ir(100)
        self.tecla("<space>")
        self.viver(lambda: ed.toc.onde() > 105 or ed.recado["text"].startswith("Não consegui"))
        if not ed.toc.tocando:
            self.skipTest("este computador está sem saída de som")
        self.tecla("<Control-b>")
        ed.completar((200, 260))
        antes = ed.toc.onde()
        self.viver(lambda: ed.toc.onde() > antes + 10)
        self.assertTrue(ed.toc.tocando)
        self.tecla("<space>")
        self.assertFalse(ed.toc.tocando)


class Telas(Janela):
    def test_uma_tela_ou_duas_e_a_escolha_fica(self):
        ed = self.ed
        self.assertTrue(ed.duas)
        self.assertEqual(ed.toc.vistas, {"original", "portugues"})
        ed._telas(False)                                               # uma só: a V2 por cima da V1
        self.assertEqual((ed.toc.vistas, ed.toc.fundo), ({"portugues"}, True))
        ed.fechar()
        ed.destroy()
        self.abrir()
        self.assertFalse(self.ed.duas)

    def test_esconder_a_imagem_do_portugues(self):
        ed = self.ed
        ed._esconder_v2()
        self.assertEqual(ed.toc.vistas, {"original"})
        ed._telas(False)
        self.assertEqual(ed.toc.vistas, {"original"})
        ed._esconder_v2()
        self.assertEqual(ed.toc.vistas, {"portugues"})
        self.assertEqual(ed.toc.ligadas, {"portugues"}, "esconder a imagem não pode mexer no som")

    def test_mudo_e_solo(self):
        ed = self.ed
        self.assertEqual(ed.toc.ligadas, {"portugues"})
        ed.sm["original", "solo"].acao()
        self.assertEqual(ed.toc.ligadas, {"original"})
        ed.sm["original", "solo"].acao()
        ed.sm["portugues", "mudo"].acao()
        self.assertEqual(ed.toc.ligadas, set())


class Guardar(Janela):
    def test_a_montagem_fica_guardada_sozinha(self):
        ed = self.ed
        ed.completar_tudo()
        lugar = montagem.lugar(ed.m.original)
        self.viver(lambda: lugar.is_file() and montagem.Montagem.ler(lugar).buracos() == [])
        ed.fades_em_todos()
        ed.fechar()                                                    # fechar logo depois também guarda
        self.assertEqual(set(montagem.Montagem.ler(lugar).fades), {200, 260})

    def test_comparar_de_novo_pergunta_antes_de_trocar(self):
        ed = self.ed
        ed.completar_tudo()
        ed.salvar()
        self.app.report = SimpleNamespace(a=ed.m.original, segments=[1])
        with patch.object(montagem, "da_comparacao", lambda r: nova(self.d, buraco=True)):
            self.respostas += [True]
            ed.mostrar()
            self.viver(lambda: not ed.carregando)
            self.assertIn("“Original”", self.perguntas[-1])
            self.assertIn("Continuar nela?", self.perguntas[-1])
            self.assertEqual(ed.m.buracos(), [])
            self.app.report = SimpleNamespace(a=ed.m.original, segments=[1])
            self.respostas += [False]
            ed.mostrar()
            self.viver(lambda: not ed.carregando)
        self.assertEqual(ed.m.buracos(), [(200, 260)])
        self.assertEqual({g.nome: g.vazios for g in montagem.guardadas()}, {"Original": 0, "Original (2)": 1})

    def test_montagem_que_nao_abre_deixa_a_de_antes(self):
        m = self.ed.m

        def falha():
            raise ValueError("arquivo estranho")
        self.ed._carregar(falha, "Abrindo…")
        self.viver(lambda: not self.ed.carregando)
        self.assertIn("arquivo estranho", self.perguntas[-1])
        self.assertIs(self.ed.m, m)


class Trechos(Janela):
    """Marcar um trecho, e levar ele de uma timeline para outra."""

    def nomes(self):
        return [g.nome for _, g in self.ed.pool.linhas]

    def ir_para(self, nome):
        self.ed.abrir_guardada(next(g.arq for _, g in self.ed.pool.linhas if g.nome == nome))
        self.viver(lambda: not self.ed.carregando)
        self.ed.toc.volume(0.0)

    def test_marcar_com_i_e_o(self):
        ed = self.ed
        ed.ir(100)
        self.tecla("i")
        self.assertEqual(ed.tl.trecho, (100, 200), "sozinho, o trecho vai até o fim do pedaço")
        self.tecla("<Down>", "<Down>", "<Down>", "o")                  # andar pelos cortes não solta o trecho
        self.assertEqual((ed.toc.onde(), ed.tl.trecho), (598, (100, 599)))
        ed.ir(300)
        self.tecla("o")
        self.assertEqual(ed.tl.trecho, (100, 300))
        ed.ir(400)
        self.tecla("i")                                                # o começo depois do fim: vale até o fim do pedaço
        self.assertEqual(ed.tl.trecho, (400, 599))
        ed.ir(260)
        self.tecla("o")                                                # num corte, o trecho acaba no que vem antes dele
        self.assertEqual(ed.tl.trecho, (200, 260))
        self.assertIn("Trecho", ed.esc_txt["text"])
        self.tecla("<Escape>")
        self.assertIsNone(ed.tl.trecho)

    def test_marcar_com_o_mouse(self):
        ed = self.ed
        antes = self.lista()
        self.mouse((60, "a2"), (100, "a2"), (150, "a2"))
        a, z = ed.tl.trecho
        self.assertTrue(abs(a - 60) <= 1 and abs(z - 150) <= 1, (a, z))
        self.mouse((400, "a2"), (300, "a2"), (257, "a2"))              # para trás, e perto de um corte: gruda nele
        self.assertTrue(ed.tl.trecho[0] == 260 and abs(ed.tl.trecho[1] - 400) <= 1, ed.tl.trecho)
        self.mouse((100, "a2"))
        self.mouse((400, "a2"), shift=True)                            # ⇧: do que estava escolhido até aqui
        self.assertEqual(ed.tl.trecho, (0, 599))
        self.mouse((100, "a2"))
        self.assertEqual(ed.tl.alvo(), ("pedaco", 0, 200))
        self.assertEqual(self.lista(), antes, "marcar não muda nada")

    def test_o_que_desceu_do_original_sobe_ou_marca(self):
        """Puxado para cima, ele volta; puxado para o lado, marca um trecho como os outros."""
        ed = self.ed
        ed.completar_tudo()
        self.mouse((210, "a2"), (230, "a2"), (250, "a2"))
        a, z = ed.tl.trecho
        self.assertTrue(abs(a - 210) <= 1 and abs(z - 250) <= 1 and not ed.m.buracos())
        self.mouse((230, "a2"), (230, "fades"), (230, "a1"))
        self.assertEqual(ed.m.buracos(), [(200, 260)])

    def test_copiar_de_uma_timeline_para_outra(self):
        """O pedido: um trecho de uma timeline vai para outra do mesmo original, no mesmo lugar."""
        ed = self.ed
        ed.duplicar(ed.onde_salva)
        self.assertEqual(self.nomes(), ["Original", "Original (2)"])
        ed.pool.nome.delete(0, "end")
        ed.pool.nome.insert(0, "Outra")
        ed.pool.nome.event_generate("<FocusOut>")
        self.r.update()
        self.assertEqual((self.nomes(), ed.m.nome), (["Original", "Outra"], "Original"))
        ed.completar_tudo()                                            # nesta, o buraco é completado, e há um corte e um fade
        ed.m.cortar(300, original=False)
        ed.m.por_fades(20, [260])
        ed.tl.marcar(180, 320)
        ed.ir(210)
        self.tecla("<Control-c>")
        self.assertIn("Copiado", ed.recado["text"])
        tudo = lambda: [(p.ini, p.fim, p.fonte, round(p.entra, 6)) for p in ed.m.pedacos]     # noqa: E731
        certo = tudo()
        self.ir_para("Outra")
        self.assertEqual((ed.m.nome, ed.m.buracos()), ("Outra", [(200, 260)]))
        self.assertEqual((ed.toc.onde(), ed.tl.trecho), (210, (180, 320)), "abre no mesmo ponto do episódio")
        self.tecla("<Control-v>")
        self.assertEqual((ed.m.buracos(), ed.m.fades), ([], {260: (10, 10)}))
        self.assertEqual(tudo(), certo)
        self.tecla("<Control-z>")
        self.assertEqual(ed.m.buracos(), [(200, 260)])
        self.tecla("<Control-Shift-z>")
        self.ir_para("Original")
        self.tecla("<Control-z>", "<Control-z>", "<Control-z>")        # a de antes volta com o desfazer dela
        self.assertEqual(ed.m.buracos(), [(200, 260)])

    def test_trazer_sem_abrir_a_outra(self):
        ed = self.ed
        outro = montagem.duplicar(ed.onde_salva)
        m = montagem.Montagem.ler(outro)
        m.completar_tudo()
        m.guardar(outro)
        ed.trazer_de(outro)                                            # sem trecho marcado não faz nada
        self.assertEqual(ed.m.buracos(), [(200, 260)])
        ed.tl.marcar(190, 270)
        ed.trazer_de(outro)
        self.assertEqual(ed.m.buracos(), [])

    def test_de_outro_original_nao_cola(self):
        ed = self.ed
        outro = self.casa / "Outro.mp4"
        os.link(self.d / "Original.mp4", outro)
        self.mouse((100, "a2"))
        self.tecla("<Control-c>")                                      # (sem trecho, vale o pedaço escolhido)
        self.assertEqual(ed.copiado[1:], (0, 200))
        m = nova(self.d, buraco=True)
        m.original, m.nome = str(outro), "Outro"
        ed._carregar(lambda: m, "Abrindo…")
        self.viver(lambda: not ed.carregando)
        antes = self.lista()
        self.tecla("<Control-v>")
        self.assertIn("outro vídeo original: Original", ed.recado["text"])
        self.assertEqual(self.lista(), antes)

    def test_nada_para_copiar(self):
        ed = self.ed
        self.tecla("<Control-v>", "<Control-c>")
        self.assertIsNone(ed.copiado)
        ed.tl.marcar(205, 255)
        self.tecla("<Control-c>")
        self.assertIsNone(ed.copiado)
        self.assertIn("Não há som neste trecho", ed.recado["text"])

    def test_teclas_com_um_trecho(self):
        ed = self.ed
        ed.tl.marcar(100, 300)
        self.tecla("<BackSpace>")
        self.assertEqual((ed.m.buracos(), ed.tl.trecho), ([(100, 300)], (100, 300)))
        self.tecla("c")
        self.assertEqual(self.lista(), [(0, 100, 0), (100, 300, ORIGINAL), (300, 599, 1)])


class ListaDeTimelines(Janela):
    def clicar(self, nome, x=120, y=30):
        p = self.ed.pool
        y += next(y0 for y0, g in p.linhas if g.nome == nome) - p.c.canvasy(0)
        p._clicou(SimpleNamespace(x=x, y=y, x_root=0, y_root=0))

    def test_guardar_abrir_e_apagar(self):
        ed = self.ed
        ed.completar_tudo()
        self.tecla("<Control-Shift-s>")
        self.assertEqual(ed.m.nome, "Original", "a que está aberta continua aberta")
        ed.pool.nome.event_generate("<FocusOut>")
        self.r.update()
        ed.desfazer()
        self.clicar("Original (2)")
        self.viver(lambda: ed.m.nome == "Original (2)")
        self.assertEqual((ed.m.buracos(), ed.nome["text"]), ([], "Original (2)"))
        self.assertEqual({g.nome: g.vazios for g in montagem.guardadas()}, {"Original": 1, "Original (2)": 0})
        aberta = ed.onde_salva
        outra = next(g for _, g in ed.pool.linhas if g.nome == "Original")
        self.respostas += [False, True]
        ed.apagar_guardada(outra)
        self.assertIn("Apagar “Original”", self.perguntas[-1])
        self.assertTrue(outra.arq.exists())
        ed.apagar_guardada(outra)
        self.assertEqual([g.arq for g in montagem.guardadas()], [aberta])
        self.assertIsNotNone(ed.m)
        self.respostas += [True]
        ed.apagar_guardada(ed.pool.linhas[0][1])                       # a que está aberta: o Editor fica vazio
        self.assertEqual((ed.m, montagem.guardadas()), (None, []))
        self.assertEqual([bool(x.winfo_manager()) for x in (ed.capa, ed.comeco, ed.capa_txt, ed.recentes)], [True, True, False, False])
        self.viver(lambda: True)
        ed.salvar(ja=True)
        self.assertEqual(montagem.guardadas(), [], "a apagada não pode voltar")

    def test_renomear_a_que_esta_aberta(self):
        ed = self.ed
        ed.renomear(ed.onde_salva, "Episódio 1")
        ed.completar_tudo()
        ed.salvar()
        self.assertEqual((ed.nome["text"], [g.nome for g in montagem.guardadas()]), ("Episódio 1", ["Episódio 1"]))
        ed.pool.renomear(ed.onde_salva)
        ed.pool.nome.insert("end", " novo")
        ed.pool.nome.event_generate("<Escape>")                        # (sem foco, a janela escondida nem recebe a tecla)
        if ed.pool.nome:
            ed.pool.nome.delete(0, "end")
            ed.pool.nome.insert(0, "Episódio 1")
            ed.pool.nome.event_generate("<FocusOut>")
        self.assertEqual(ed.m.nome, "Episódio 1")

    def test_a_lista_se_esconde_e_a_escolha_fica(self):
        ed = self.ed
        self.assertTrue(ed.pool.winfo_manager())
        ed.btn_lista.acao()
        self.assertFalse(ed.pool.winfo_manager())
        ed.fechar()
        ed.destroy()
        self.abrir()
        self.assertFalse(self.ed.pool.winfo_manager())

    def test_nomes_compridos_guardam_o_fim(self):
        p = self.ed.pool
        nome = p._em_duas("S01E12 Silver Harbor - Episode 12 com os capítulos que vieram depois (13)", 150)
        self.assertEqual(nome.count("\n"), 1)
        self.assertTrue(nome.startswith("S01E12") and nome.endswith("(13)") and "…" in nome, nome)
        self.assertTrue(all(p.negrito.measure(x) <= 150 for x in nome.split("\n")))
        self.assertTrue(p._em_duas("a" * 300, 150).endswith("a"))
        self.assertEqual(p._em_duas("Curto", 150), "Curto")


class ComSom(Janela):
    """O primeiro vídeo está 90 ms atrasado, e o outro não tem a música do original."""
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        musica, vozes = chiado(40, 1), [chiado(40, k) for k in (2, 3)]
        for nome, x, dura in (("O", (musica + vozes[0]) * 2, 30), ("A", atrasado(musica + vozes[1], 5.09), 40), ("B", chiado(40, 9), 40)):
            som = gravar(cls.d / f"{nome}.wav", x[:dura * SR] * .5)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=gray:s=64x36:r=25:d={dura}", "-i", som, "-c:v",
                            "libx264", "-preset", "ultrafast", "-c:a", "flac", str(cls.d / f"{nome}.mkv")], check=True)

    def setUp(self):
        self.calmo = encaixe.analisar
        super().setUp()

    def nova(self):
        d = self.d
        return Montagem(d / "O.mkv", [d / "A.mkv", d / "B.mkv"], 25, 750,
                        [Pedaco(0, 300, 0, 5.0), Pedaco(350, 500, 0, 19.0), Pedaco(500, 700, 1, 20.0)],
                        tem={ORIGINAL: 30.0, 0: 40.0, 1: 40.0})

    def abrir(self, m=None):
        """Uma timeline em que alguém já mexeu: os buracos e os cortes dela ficam como estão."""
        m = m or self.nova()
        m.mexida = True
        super().abrir(m)

    def entra(self, sons=None):
        """O segundo do arquivo que toca no começo do episódio."""
        s = (sons or self.ed.toc.m.sons())[0]
        return (s.entra - s.a) / SR

    def esquecer(self):
        self.ed.m.medidas, self.ed.m._tocam = [], None

    def medido(self):
        self.viver(lambda: not self.ed.medindo and not self.ed.a_medir - self.ed.sem_jeito)


@unittest.skipUnless(tocador, SEM_AV)
class SomNoLugar(ComSom):
    """O som que se acerta sozinho."""

    def test_abriu_mediu(self):
        ed = self.ed
        self.medido()
        for p in ed.m.pedacos[:2]:
            (_, d, como), = ed.m.atrasos(p)
            self.assertEqual(como, "musica")
            self.assertAlmostEqual(d, .09, delta=.001)
        self.assertEqual(ed.recado["text"], "Sincronia fina pronta em 3 pedaços. Convém ouvir um deles: na lista.")
        self.assertEqual(ed.a2_txt["text"], "é o som final")
        self.assertEqual([x[2] for x in ed.itens], ["buraco", "ouvir", "buraco"])
        ed.ir(0)                                                       # N: o que falta, um por um, e volta ao começo
        vistos = []
        for _ in range(4):
            self.tecla("n")
            vistos.append(ed.tl.alvo()[:2])
        self.assertEqual(vistos, [("buraco", 300), ("pedaco", 500), ("buraco", 700), ("buraco", 300)])
        ed.tl.escolher("pedaco", 0)
        self.assertIn("O som do vídeo estava 90 ms atrasado.", ed.esc_txt["text"])
        self.assertAlmostEqual(self.entra(), 5.09, delta=.001)

    def test_uma_nova_ja_nasce_acertada(self):
        """No buraco o português toca a mesma música: numa timeline em que ninguém mexeu, ele já vem tapado."""
        ed, m = self.ed, self.nova()
        self.medido()
        ed._carregar(lambda: m, "Montando…")
        self.viver(lambda: ed.m is m)
        self.medido()
        self.assertEqual((m.buracos(), m.mexida), ([(700, 750)], False))
        self.assertEqual(ed.recado["text"], "Sincronia fina pronta em 3 pedaços. O português tapou 1 buraquinho. Convém ouvir um deles: "
                         "na lista.")

    def test_mede_mesmo_com_a_fila_rodando(self):
        """Sem a medida, o que se ouve está fora do lugar: a pessoa mexeria num corte que não tem nada."""
        ed, m = self.ed, self.nova()
        self.medido()
        self.app.queue_running = self.app.busy = True
        ed._carregar(lambda: m, "Montando…")
        self.viver(lambda: ed.m is m and m.medidas)
        self.assertEqual((m.falta_medir(), ed.a2_txt["text"]), (set(), "é o som final"))

    def test_as_chaves(self):
        ed = self.ed
        self.medido()
        self.assertEqual([ed.chaves[k].sim for k in ("encaixa", "nivela")], [True, True])
        ed.completar_tudo()
        db = ed.m.toca(1)[1]
        self.assertLess(db, -3, "o original, mais alto, desce até o volume do português")
        ed._automatico("nivela")
        self.assertEqual((ed.m.toca(1)[1], ed.chaves["nivela"].sim), (0, False))
        ed._automatico("encaixa")
        self.assertEqual((self.entra(), ed.chaves["encaixa"].sim), (5.0, False))
        self.tecla("<Control-z>")                                      # (desfazer é para os cortes: as chaves ficam como estão)
        self.assertEqual([ed.chaves[k].sim for k in ("encaixa", "nivela")], [False, False])
        ed.fechar()
        m = Montagem.ler(ed.onde_salva)
        self.assertEqual((m.encaixa, m.nivela, m.falta_medir()), (False, False, set()))
        self.assertIs(ed._gosto()["nivela"], False)

    def test_a_escolha_do_volume_vale_para_a_proxima(self):
        self.medido()
        self.ed._automatico("nivela")
        m = Montagem(self.d / "A.mkv", [self.d / "O.mkv"], 25, 750, [Pedaco(0, 300, 0, 5.0)], tem={ORIGINAL: 40.0, 0: 30.0})
        self.ed._carregar(lambda: m, "Montando…")
        self.viver(lambda: self.ed.m is m)
        self.assertEqual((m.encaixa, m.nivela), (True, False))

    def test_fechar_no_meio(self):
        ed, viu = self.ed, []
        self.medido()

        def sem_fim(original, faixa, dur, pecas, progresso, parar, *a):
            while not parar():
                time.sleep(.01)
            viu.append("parou")
            raise encaixe.Parou
        with patch.object(encaixe, "analisar", sem_fim):
            self.esquecer()
            ed._mudou(nada=True)
            self.viver(lambda: ed.medindo)
            ed.fechar()
            self.viver(lambda: viu)

    def test_se_a_medida_falhar_o_som_fica_junto_da_imagem(self):
        ed = self.ed
        self.medido()
        with patch.object(encaixe, "analisar", side_effect=OSError("sumiu o disco")):
            self.esquecer()
            ed._mudou(nada=True)
            self.viver(lambda: "sumiu o disco" in ed.recado["text"])
            self.assertEqual(self.entra(), 5.0)
            time.sleep(.2)
            self.r.update()
            self.assertIsNone(ed.medindo, "não fica tentando sem parar")

    def test_gerar_espera_a_medida(self):
        ed, levou = self.ed, []
        self.medido()
        ed.completar_tudo()
        self.esquecer()

        def devagar(*a, **k):
            time.sleep(.3)
            return self.calmo(*a, **k)
        with patch.object(encaixe, "analisar", devagar), \
                patch.object(tocador, "gerar", lambda m, s, *a: levou.append(m.sons()) or Path(s).touch()):
            ed._mudou(nada=True)
            ed.gerar()
            self.viver(lambda: not ed.gerando)
        self.addCleanup(lambda: [x.unlink() for x in self.d.glob("*sincronizado*")])
        self.assertAlmostEqual(self.entra(levou[0]), 5.09, delta=.001)

    def test_a_mao_por_cima(self):
        ed = self.ed
        self.medido()
        ed.tl.escolher("pedaco", 500)
        for tecla, soma in (("<period>", 40), ("<greater>", 50), ("<comma>", 10), ("<less>", 0)):
            self.tecla(tecla)
            self.assertAlmostEqual(ed.m.pedacos[2].mao * 1000, soma, places=6)
            if soma:
                self.assertIn(f"Som atrasado {soma} ms à mão.", ed.esc_txt["text"])
                self.assertNotIn("ouvir", [x[2] for x in ed.itens], "quem foi acertado à mão já foi ouvido")
        self.assertIn("a música não ajudou", ed.esc_txt["text"])


class Gerar(Janela):
    def setUp(self):
        super().setUp()
        self.levou = []
        self.enterContext(patch.object(sistema, "mkvtoolnix_aberto", lambda: bool(self.levou)))
        self.enterContext(patch.object(sistema, "abrir_no_mkvtoolnix", lambda *x: self.levou.append(x)))
        self.saida = self.d / "Original (áudio sincronizado).mka"
        self.addCleanup(self.saida.unlink, missing_ok=True)

    def test_avisa_do_que_falta_e_gera(self):
        ed = self.ed
        self.respostas += [False]
        ed.gerar()
        self.assertIn("1 lugar ainda está sem som: 00:06", self.perguntas[0])
        self.assertFalse(ed.gerando or self.saida.exists())
        ed.completar_tudo()
        ed.gerar()
        self.viver(lambda: not ed.gerando)
        self.assertTrue(self.saida.is_file())
        self.assertTrue(ed.recado["text"].startswith("Pronto em"), ed.recado["text"])
        self.assertEqual((len(self.perguntas), self.levou), (1, []))
        self.levou.append("aberto")                                    # com o MKVToolNix aberto, ele recebe os dois
        self.respostas += [True]
        ed.gerar()
        self.viver(lambda: not ed.gerando)
        self.assertIn("já existe", self.perguntas[1])
        self.assertEqual([Path(x).name for x in self.levou[1]], ["Original.mp4", self.saida.name])

    def test_cancelar(self):
        ed = self.ed
        ed.completar_tudo()
        self.viver(lambda: not ed.medindo and not ed.a_medir - ed.sem_jeito)       # (senão o fim da medida chega junto com o cancelar)
        lento = tocador.gerar
        with patch.object(tocador, "gerar", lambda m, s, p, *a: lento(m, s, lambda f: (p(f), time.sleep(.1)), *a)):
            ed.gerar()
            self.viver(lambda: ed.gerando["f"] > .1)
            ed.gerar()                                                 # o botão virou "Cancelar"
            self.viver(lambda: not ed.gerando)
        self.assertFalse(self.saida.exists())
        self.assertIn("Cancelado", ed.recado["text"])

    def test_sem_reencodar(self):
        """Um botão à parte, que faz outro arquivo e não mexe no do botão de sempre."""
        ed, copia = self.ed, self.d / "Original (áudio sem reencodar).mka"
        self.addCleanup(copia.unlink, missing_ok=True)
        ed.completar_tudo()
        self.viver(lambda: not ed.medindo and not ed.a_medir - ed.sem_jeito)
        self.levou.append("aberto")
        ed.btn_copiar.acao()
        self.assertEqual((ed.btn_copiar["text"], ed.btn_copiar.vivo, ed.btn_gerar["text"], ed.btn_gerar.vivo),
                         ("Cancelar", True, "Gerar o som (.mka)", False))
        self.viver(lambda: not ed.gerando)
        self.assertTrue(copia.is_file() and not self.saida.exists())
        self.assertRegex(ed.recado["text"], r"^\d\d% copiado · já está no MKVToolNix$")
        self.assertEqual([Path(x).name for x in self.levou[1]], ["Original.mp4", copia.name])
        self.assertEqual((ed.pronto[0], ed.btn_copiar["text"], ed.btn_gerar.vivo), (copia, "Gerar sem reencodar", True))
        for x in ("Faixa “Português”, em pt-BR", "AAC estéreo de 48 kHz, como no vídeo",
                  "Refeito: 2,0 s do original   ·", "Nenhum pedaço a mais de ", copia.name):
            self.assertIn(x, ed.linha["text"])
        ed.dica()
        self.assertNotIn(copia.name, ed.linha["text"])
        self.assertIn(copia.name, ed.recado_inteiro(), "com o mouse no recado, tudo aparece de novo")
        ed.dizer("outra coisa")
        self.assertEqual(ed.recado_inteiro(), "outra coisa")
        self.assertEqual(self.perguntas, [])

    def test_o_nome_da_faixa(self):
        """O nome escrito no Editor vai nos dois jeitos de gerar, sempre em pt-BR, e fica guardado para a próxima vez."""
        ed, copia = self.ed, self.d / "Original (áudio sem reencodar).mka"
        self.addCleanup(copia.unlink, missing_ok=True)
        ed.completar_tudo()
        self.viver(lambda: not ed.medindo and not ed.a_medir - ed.sem_jeito)
        self.assertEqual(ed.nome_faixa.get(), "Português")
        ed.nome_faixa.set("  Dublagem   da TV ")
        for copiando, arq in ((False, self.saida), (True, copia)):
            ed.gerar(copiando)
            self.viver(lambda: not ed.gerando)
            with tocador.av.open(str(arq)) as a:
                self.assertEqual([a.streams.audio[0].metadata.get(x) for x in ("title", "language")], ["Dublagem da TV", "por"])
            self.assertIn("Faixa “Dublagem da TV”, em pt-BR", ed.recado_inteiro())
        self.assertEqual((ed.nome_faixa.get(), ed._gosto()["faixa"]), ("Dublagem da TV",) * 2)
        outro = editor.Editor(self.r, self.app)
        self.addCleanup(outro.destroy)
        self.assertEqual(outro.nome_faixa.get(), "Dublagem da TV")
        outro.nome_faixa.set("  ")
        self.assertEqual((outro._da_faixa(), outro.nome_faixa.get(), outro._gosto()["faixa"]), ("Português",) * 3, "sem nome, volta o de sempre")

    def test_quando_nao_da_para_copiar(self):
        """Diz por quê e oferece o jeito de sempre, sem perguntar de novo o que já se perguntou."""
        import sem_reencodar
        ed, feitos = self.ed, []
        self.viver(lambda: not ed.medindo and not ed.a_medir - ed.sem_jeito)

        def nao(*a):
            raise sem_reencodar.NaoDa("O som de “x.webm” está em Opus.")
        with patch.object(sem_reencodar, "gerar", nao), \
                patch.object(tocador, "gerar", lambda m, s, *a: feitos.append(Path(s).name) or 0.0):
            self.respostas += [True, False]                            # (há um lugar sem som: gerar assim mesmo)
            ed.gerar(True)
            self.viver(lambda: not ed.gerando)
            self.assertEqual((len(self.perguntas), feitos), (2, []))
            self.assertIn("está em Opus.\n\nGerar do jeito normal", self.perguntas[1])
            self.assertIn("não dá para copiar", ed.recado["text"])
            self.respostas += [True, True]
            ed.gerar(True)
            self.viver(lambda: feitos and not ed.gerando)
        self.assertEqual((feitos, len(self.perguntas)), ([self.saida.name], 4))

    def test_um_erro_aparece(self):
        import sem_reencodar
        ed = self.ed
        ed.completar_tudo()
        self.viver(lambda: not ed.medindo and not ed.a_medir - ed.sem_jeito)
        for copiando, onde in ((True, sem_reencodar), (False, tocador)):
            with patch.object(onde, "gerar", side_effect=OSError("acabou o disco")):
                ed.gerar(copiando)
                self.viver(lambda: not ed.gerando)
            self.assertIn("acabou o disco", self.perguntas.pop())
            self.assertTrue(ed.btn_gerar.vivo and ed.btn_copiar.vivo)


@unittest.skipUnless(tocador, SEM_AV)
class OQueFalta(ComSom):
    """A lista do lado: o que falta em cima, o que já foi feito embaixo, e um botão em cada linha."""

    def linhas(self):
        """[título de cada grupo, ou (o que é, frame, o botão)]"""
        return [cs[0][0] if k is None else (*k, cs[-1][0]) for k, cs in self.ed.lista.dados]

    def test_um_botao_para_cada_coisa(self):
        ed = self.ed
        self.medido()
        self.assertEqual(self.linhas(), ["SEM SOM (2)", ("buraco", 300, "Completar"), ("buraco", 700, "Completar"),
                                         "CONVÉM OUVIR (1)", ("ouvir", 500, "Já ouvi")])
        self.assertEqual(ed.fa_tit["text"], "O QUE FALTA")
        ed.lista.botoes[2](("buraco", 300))
        self.assertEqual(ed.m.pedacos[ed.m.em(300)].fonte, ORIGINAL)
        self.assertEqual(self.linhas()[-2:], ["COM O SOM DO ORIGINAL (1)", ("original", 300, "Tirar")])
        ed.lista.botoes[2](("ouvir", 500))
        self.assertEqual(self.linhas(), ["SEM SOM (1)", ("buraco", 700, "Completar"), "COM O SOM DO ORIGINAL (1)",
                                         ("original", 300, "Tirar")])
        ed.lista.botoes[2](("buraco", 700))
        self.assertEqual((ed.fa_tit["text"], ed.btn_tudo.vivo), ("TUDO TEM SOM", False))
        ed.lista.botoes[2](("original", 300))
        self.assertEqual(self.linhas()[:2], ["SEM SOM (1)", ("buraco", 300, "Completar")])

    def test_um_corte_que_fica_melhor_no_silencio(self):
        ed = self.ed
        self.medido()
        a, b = ((p.fonte, p.entra - ed.m.seg(p.ini)) for p in ed.m.pedacos[1:])
        ed.m.passagens = [montagem.Passagem(a, b, 20.0, 20.0, 20.0, 20.0, 19.6, 19.5, 19.7, .5, .1, 0.0)]
        ed._mudou(nada=True)
        self.assertEqual(self.linhas()[-2:], ["MELHOR NO SILÊNCIO (1)", ("corte", 500, "Mover")])
        self.assertEqual(ed.lista.dados[-1][1][1][0], "◂ 10 frames")
        ed.tl.escolher("corte", 500)
        self.assertEqual(ed.lista.sel, [("corte", 500)])
        self.assertIn("A música passa melhor 10 frames antes.", ed.esc_txt["text"])
        ed.lista.botoes[2](("corte", 500))
        self.assertEqual(([p.ini for p in ed.m.pedacos], ed.tl.sel), ([0, 350, 490], ("corte", 490)))
        self.assertEqual([tuple(round(x, 3) for x in s) for s in ed.m.silencios()], [(19.5, 19.7)])
        self.assertIn("ficou 10 frames antes. Ctrl+Z desfaz.", ed.recado["text"])
        self.assertNotIn("corte", [x[2] for x in ed.itens])
        ed.desfazer()
        self.assertEqual(self.linhas()[-1], ("corte", 500, "Mover"))

    def test_ja_ouvi_fica_guardado_e_se_desfaz(self):
        ed = self.ed
        self.medido()
        ed.lista.botoes[2](("ouvir", 500))
        self.assertEqual(ed.m.duvidas(), [])
        ed.salvar(ja=True)
        self.assertEqual(Montagem.ler(ed.onde_salva).duvidas(), [])
        ed.desfazer()
        self.assertEqual([a for a, _ in ed.m.duvidas()], [500])

    def test_a_linha_leva_ate_la_e_acompanha_a_timeline(self):
        ed = self.ed
        self.medido()
        ed.lista.escolher(("buraco", 700))
        self.assertEqual((ed.toc.onde(), ed.tl.alvo()[:2]), (700, ("buraco", 700)))
        ed.tl.escolher("buraco", 310)
        self.assertEqual(ed.lista.sel, [("buraco", 300)])
        ed.tl.escolher("corte", 300)
        self.assertEqual(ed.lista.sel, [])


@unittest.skipUnless(tocador, SEM_AV)
class LinhaDeBaixo(Janela):
    def test_diz_o_que_da_para_fazer_agora(self):
        ed = self.ed
        diz = lambda: ed.linha["text"]                                                     # noqa: E731
        self.assertIn("Espaço toca", diz())
        ed.tl.escolher("buraco", 200)
        self.assertIn("Arraste o original para baixo", diz())
        ed.dica("Desfazer (Ctrl+Z).")                                      # o mouse passou num botão
        self.assertEqual(diz(), "Desfazer (Ctrl+Z).")
        ed.dica()
        self.assertIn("Arraste o original para baixo", diz())
        self.tecla("b")
        self.assertIn("Lâmina", diz())
        self.tecla("a", "<Escape>")
        self.assertIn("Espaço toca", diz())
        self.assertEqual({None, "buraco", "corte", "original", "trecho", "pedaco", "lamina"}, set(ed.AGORA))


@unittest.skipUnless(tocador, SEM_AV)
class ComparacaoAtras(Janela):
    """Uma comparação que acaba com o Editor na frente."""

    def acaba(self, r):
        self.app.busy = True
        self.ed._da_comparacao()
        self.app.busy, self.app.report = False, r
        self.ed._da_comparacao()

    def test_com_uma_timeline_aberta_so_avisa(self):
        self.acaba(SimpleNamespace(segments=[1], a="x.mkv"))
        self.assertIn("Comparação pronta", self.ed.recado["text"])
        self.assertIsNone(self.ed.carregando)

    def test_sem_nada_aberto_ela_ja_abre_com_o_nome_do_episodio(self):
        ed = self.ed
        self.respostas += [True]
        ed.apagar_guardada(ed.pool.linhas[0][1])
        self.assertIsNone(ed.m)
        self.app.lembra = {"titulos": {}}
        with patch.object(montagem, "da_comparacao", lambda r: nova(self.d, buraco=True)):
            self.acaba(SimpleNamespace(segments=[1], a="S01E11 Silver Harbor - Episode 11.mkv"))
            self.viver(lambda: ed.m)
        self.assertEqual(ed.m.nome, "Silver Harbor - Episódio 11")

    def test_uma_que_nao_bateu_nao_abre(self):
        self.acaba(SimpleNamespace(segments=[], a="x.mkv"))
        self.assertIsNone(self.ed.carregando)


@unittest.skipUnless(tocador, SEM_AV)
class AnotacaoDosCapitulos(Janela):
    def test_copia_pela_lista_de_timelines(self):
        ed, copiado = self.ed, []
        with patch.object(tk.Misc, "clipboard_clear", lambda w: copiado.clear()), \
                patch.object(tk.Misc, "clipboard_append", lambda w, txt: copiado.append(txt)):       # (a de verdade é de quem usa o computador)
            ed.anotar(ed.onde_salva)
        self.assertEqual(copiado[0].splitlines()[0], editor.resumo.titulo("Original"))
        self.assertIn("Capítulos:", copiado[0])
        self.assertIn("copiada", ed.recado["text"])


class NoPrograma(unittest.TestCase):
    def setUp(self):
        pasta = preparo.Pasta()
        self.addCleanup(pasta.cleanup)
        self.enterContext(patch.object(montagem, "GUARDADAS", Path(pasta.name) / "montagens"))
        try:
            self.w = app.App()
        except tk.TclError:
            self.skipTest("sem tela")
        self.addCleanup(self.fechar)
        self.w.withdraw()

    def fechar(self):
        self.w._close()
        self.w = None
        gc.collect()

    def test_arrastar_arquivos_no_editor_nao_mostra_nada(self):
        """O aviso "Solte os vídeos aqui" é da outra aba: no Editor, arrastar é mexer na timeline."""
        w = self.w
        ligou = {}
        with patch.object(janela.arrastar, "ligar", lambda janela, soltou, passando, aceita: ligou.update(aceita=aceita)):
            w._aceitar_arquivos()
        self.assertTrue(ligou["aceita"]())
        w._passando(True)
        self.assertTrue(w.capa.winfo_manager())
        w.abas.select(w.editor)
        self.assertFalse(w.capa.winfo_manager(), "o aviso não pode ficar por cima do Editor")
        self.assertFalse(ligou["aceita"]())
        w._passando(True)
        self.assertFalse(w.capa.winfo_manager())
        w.abas.select(0)
        self.assertTrue(ligou["aceita"]())

    def test_a_aba_usa_a_janela_inteira(self):
        w = self.w
        w.update()
        self.assertEqual((w.pag.winfo_manager(), w.editor.winfo_manager(), w.editor.visivel), ("pack", "", False))
        w._abrir_no_editor()
        w.update()
        self.assertEqual((w.pag.winfo_manager(), w.editor.winfo_manager(), w.editor.visivel), ("", "pack", True))
        w.abas.select(0)
        w.update()
        self.assertEqual((w.pag.winfo_manager(), w.editor.winfo_manager(), w.editor.visivel), ("pack", "", False))

if __name__ == "__main__":
    unittest.main()
