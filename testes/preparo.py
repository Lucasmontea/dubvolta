"""Antes de cada teste: o programa no caminho, e os dados dele (cache, timelines, registro) numa pasta provisória, para os testes
não mexerem no que é de quem usa o programa."""
import atexit
import gc
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "codigo"))
if not os.environ.get("COMPARADOR_DADOS"):
    os.environ["COMPARADOR_DADOS"] = tempfile.mkdtemp(prefix="comparador_testes_")
    atexit.register(shutil.rmtree, os.environ["COMPARADOR_DADOS"], ignore_errors=True)


class Pasta(tempfile.TemporaryDirectory):
    """Uma pasta provisória. No Windows, um arquivo aberto não se apaga: ela espera as leituras que ainda estão terminando, e
    reclama se alguma não terminar."""
    def cleanup(self):
        fim = time.monotonic() + 10
        while True:
            try:
                return super().cleanup()
            except OSError:
                if time.monotonic() > fim:
                    raise
                gc.collect()
                time.sleep(.05)
