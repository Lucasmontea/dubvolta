"""
app — a janela do DubVolta: a comparação, a fila e o Editor (janela.py).

    python codigo\\dubvolta.py [original português [português2 ...] [--run]]
"""
from __future__ import annotations

import sys

import sistema
from janela import Janela


class App(Janela):
    def _menu_extra(self, item):
        item("Mostrar os dados do programa", lambda: sistema.mostrar(sistema.DADOS))


def main():
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    if not args and not sistema.so_uma():                      # já está aberto: a janela dele veio para a frente
        return
    app = App()
    if len(args) >= 2:
        app._videos(args[0], args[1:])
        if "--run" in sys.argv:
            app.after(300, app._start)
    app.mainloop()


if __name__ == "__main__":
    main()
