# Licenças de terceiros

O código deste repositório está sob a licença MIT ([LICENSE](LICENSE)). O programa usa os componentes abaixo, cada
um com a sua licença. Eles não estão no repositório: `instalar.bat` os baixa dos lugares oficiais.

| Componente | Para quê | Licença | Fonte |
|---|---|---|---|
| Python e Tcl/Tk | a linguagem e a janela | PSF; Tcl/Tk (tipo BSD) | <https://www.python.org> · <https://www.tcl-lang.org> |
| NumPy | contas | BSD de 3 cláusulas | <https://github.com/numpy/numpy> |
| OpenCV (opencv-python-headless) | comparar imagens | Apache 2.0 (a biblioteca) e MIT (o pacote) | <https://github.com/opencv/opencv> · <https://github.com/opencv/opencv-python> |
| Pillow | mostrar imagens | MIT-CMU | <https://github.com/python-pillow/Pillow> |
| PyAV | ler vídeo e som no Editor | BSD de 3 cláusulas; as bibliotecas do FFmpeg que vêm nele incluem x264 e x265 (GPL) | <https://github.com/PyAV-Org/PyAV> |
| FFmpeg (compilação do BtbN) | ler, converter e gravar | GPL 3, por incluir x264 e outros | <https://ffmpeg.org> · <https://github.com/BtbN/FFmpeg-Builds> |

## O executável

O `.zip` do executável leva esses componentes dentro. Como o FFmpeg e o PyAV que vão nele incluem partes sob a GPL, **o
conjunto do executável é distribuído nos termos da GPL, versão 3** (<https://www.gnu.org/licenses/gpl-3.0.html>). O
código deste repositório continua sob a MIT, que é compatível com ela.

O código-fonte de tudo o que vai no executável:

- este programa: este repositório, na versão marcada com o mesmo número;
- FFmpeg e as bibliotecas dele: <https://github.com/BtbN/FFmpeg-Builds> (as receitas da compilação, com o endereço
  e a versão de cada fonte), <https://git.ffmpeg.org/ffmpeg.git>, <https://code.videolan.org/videolan/x264> e
  <https://bitbucket.org/multicoreware/x265_git>;
- PyAV e as bibliotecas dele: <https://github.com/PyAV-Org/PyAV> e <https://github.com/PyAV-Org/pyav-ffmpeg>;
- os outros: nos endereços da tabela.

Os textos das licenças estão na pasta `licencas` do executável.
