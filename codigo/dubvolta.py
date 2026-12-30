"""
dubvolta — o começo do programa: abre o registro, confere o que falta neste computador e abre a janela (app.py).

    python codigo\\dubvolta.py [original português [português2 ...] [--run]]
    python codigo\\dubvolta.py --conferir                  testa o programa neste computador (conferir.py)
"""
import sys

PYTHON = (3, 12)

FALTA_BIBLIOTECA = """Falta uma parte do programa: {erro}

Feche tudo e dê dois cliques em instalar.bat, na pasta do programa."""

FALTA_WINDOWS = """O Windows não conseguiu carregar uma parte do programa:
{erro}

Feche tudo e dê dois cliques em instalar.bat, na pasta do programa. O que aconteceu ficou escrito em:
{registro}"""

FALTA_FFMPEG = """Falta o ffmpeg, que lê os vídeos.

Dê dois cliques em instalar.bat, na pasta do programa, ou ponha ffmpeg.exe e ffprobe.exe em:
{pasta}"""

PAROU = """O programa parou por causa de um erro:
{erro}

O que aconteceu ficou escrito em:
{registro}"""


def _curto(e):
    return f"{type(e).__name__}: {e}"[:300]


def _avisar(texto):
    """O aviso na tela; com --calado, só no terminal e no registro (um aviso que ninguém fecha seguraria o programa)."""
    if "--calado" in sys.argv:
        return print(texto, file=sys.stderr)
    import sistema
    sistema.avisar(texto)


def main():
    if sys.platform != "win32":
        sys.exit("Esta versão do DubVolta só roda no Windows.")
    if sys.version_info < PYTHON or sys.maxsize < 1 << 32:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, "O DubVolta precisa do Python %d.%d ou mais novo, de 64 bits." % PYTHON,
                                         "DubVolta", 0x10)
        return 1
    import traceback

    import sistema
    sistema.registrar()
    faltam = sistema.falta_ffmpeg()
    if faltam:
        _avisar(FALTA_FFMPEG.format(pasta=sistema.PASTA / "ffmpeg"))
        return 1
    try:
        if "--conferir" in sys.argv:
            import conferir
            return conferir.main()
        import app
        app.main()
    except ModuleNotFoundError as e:
        texto = FALTA_BIBLIOTECA.format(erro=e.name)
    except ImportError as e:                                   # a biblioteca está aí, mas falta algo do próprio Windows
        texto = FALTA_WINDOWS.format(erro=_curto(e), registro=sistema.REGISTRO)
    except Exception as e:                                     # noqa: BLE001 (quem abre pelo ícone não vê o terminal)
        texto = PAROU.format(erro=_curto(e), registro=sistema.REGISTRO)
    else:
        return 0
    traceback.print_exc()
    _avisar(texto)
    return 1


if __name__ == "__main__":
    sys.exit(main())
