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
os.environ["DUBVOLTA_SEM_HISTORICO"] = "1"
if not os.environ.get("DUBVOLTA_DADOS"):
    os.environ["DUBVOLTA_DADOS"] = tempfile.mkdtemp(prefix="dubvolta_testes_")
    atexit.register(shutil.rmtree, os.environ["DUBVOLTA_DADOS"], ignore_errors=True)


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
