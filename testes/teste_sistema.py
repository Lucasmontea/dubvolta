"""Testes do que é só do Windows (sistema.py): ler e gravar num ponto do arquivo, o cache que não gasta disco à toa, um HD externo
que volta com outra letra, e os arquivos que outro programa ainda segura."""
import os
import threading
import time
import unittest
from pathlib import Path

import preparo
import sistema


class Arquivos(unittest.TestCase):
    def setUp(self):
        pasta = preparo.Pasta()
        self.addCleanup(pasta.cleanup)
        self.d = Path(pasta.name)

    def abre(self, nome="a.bin"):
        fd = os.open(self.d / nome, os.O_RDWR | os.O_CREAT | os.O_BINARY)
        self.addCleanup(self.fecha, fd)
        return fd

    def fecha(self, fd):
        try:
            os.close(fd)
        except OSError:
            pass

    def test_ler_e_gravar_num_ponto(self):
        fd = self.abre()
        self.assertEqual(sistema.pwrite(fd, b"abcdef", 0), 6)
        self.assertEqual(sistema.pwrite(fd, bytearray(b"XY"), 2), 2)
        self.assertEqual((sistema.pread(fd, 6, 0), sistema.pread(fd, 2, 3), sistema.pread(fd, 50, 4)), (b"abXYef", b"Ye", b"ef"))
        self.assertEqual((sistema.pread(fd, 5, 100), sistema.pread(fd, 0, 0), sistema.pwrite(fd, b"", 0)), (b"", b"", 0))
        a, b = bytearray(3), bytearray(10)
        self.assertEqual((sistema.preadv(fd, [a, b], 1), bytes(a), bytes(b)), (5, b"bXY", b"ef" + bytes(8)))

    def test_partes_vazias_nao_gastam_disco(self):
        fd = self.abre()
        sistema.esparso(fd)
        longe = 5 << 30                                        # (além dos 4 GB, onde um número de 32 bits não chega)
        sistema.pwrite(fd, b"fim", longe)
        self.assertEqual((os.fstat(fd).st_size, sistema.pread(fd, 3, longe), sistema.pread(fd, 4, 1 << 30)), (longe + 3, b"fim", bytes(4)))
        if sistema.ocupa(self.d / "a.bin") > longe:
            self.skipTest("este disco não tem arquivo com partes vazias")
        self.assertLess(sistema.ocupa(self.d / "a.bin"), 1 << 20)

    def test_um_cache_e_de_uma_janela_so(self):
        um, outro = self.abre(), self.abre()
        sistema.pwrite(um, b"dados", 0)
        sistema.trancar(um)
        self.assertRaises(OSError, sistema.trancar, outro)
        self.assertEqual(sistema.pread(outro, 5, 0), b"dados", "a trava não pode impedir a leitura")
        os.close(um)
        sistema.trancar(outro)

    def test_espera_quem_ainda_segura_o_arquivo(self):
        """O antivírus costuma abrir por um instante o arquivo que acabou de ser gravado."""
        for faz in ("trocar", "apagar"):
            with self.subTest(faz):
                alvo, novo = self.d / "alvo.txt", self.d / "novo.txt"
                alvo.write_text("velho")
                novo.write_text("novo")
                preso = open(alvo)
                solta = threading.Timer(.3, preso.close)
                solta.start()
                t = time.monotonic()
                sistema.trocar(novo, alvo) if faz == "trocar" else sistema.apagar(alvo, self.d / "nunca existiu")
                self.assertGreater(time.monotonic() - t, .1)
                self.assertEqual(alvo.read_text() if alvo.exists() else None, "novo" if faz == "trocar" else None)
                solta.join()

    def test_hd_externo_com_outra_letra(self):
        f = self.d / "Episódio 1.mkv"
        f.touch()
        letra, resto = os.path.splitdrive(str(f))
        livre = next(x for x in "QRSTUVW" if not os.path.exists(f"{x}:\\"))
        self.assertEqual(sistema.identidade(f), sistema.identidade(str(f).upper()))
        self.assertEqual(sistema.identidade(f), os.path.splitdrive(str(f.resolve()))[1].lower())
        self.assertEqual(sistema.achar(f), str(f))
        self.assertEqual(os.path.splitdrive(sistema.achar(f"{livre}:{resto}"))[1], resto)
        self.assertTrue(os.path.isfile(sistema.achar(f"{livre}:{resto}")), "o mesmo arquivo está em outro disco")
        self.assertEqual(sistema.achar(f"{livre}:\\não existe\\x.mkv"), f"{livre}:\\não existe\\x.mkv")


class Programas(unittest.TestCase):
    def test_ffmpeg_com_acentos(self):
        with preparo.Pasta() as d:
            f = Path(d) / "Ação — capítulo 1.wav"
            sistema.subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=0.1", str(f)], check=True)
            r = sistema.subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=filename", "-of", "csv=p=0", str(f)],
                                       capture_output=True, text=True)
        self.assertIn("Ação — capítulo 1.wav", r.stdout)

    def test_a_escala_da_tela(self):
        self.assertGreaterEqual(sistema.ESCALA, 1)
        self.assertEqual(sistema.px(100), round(100 * sistema.ESCALA))


if __name__ == "__main__":
    unittest.main()
