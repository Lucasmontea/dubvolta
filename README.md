# DubVolta

**A dublagem em português de volta no lugar certo.** Para Windows, de graça e com o código aberto.

Quando uma novela, uma série, um desenho ou um filme é lançado em outro país, ou relançado com outra edição, as cenas são
cortadas, juntadas e mudam de ordem, e a dublagem deixa de servir. O DubVolta compara a **imagem** do vídeo novo com a dos
vídeos em português, descobre de onde veio cada cena e monta o som em português no tempo do vídeo novo. Depois você confere
e termina a montagem num editor leve, dentro do próprio programa, e gera um `.mka` pronto para juntar ao vídeo.

## O que ele faz

- **Compara** um vídeo com quantos vídeos em português você quiser, em qualquer ordem, mesmo com cenas cortadas, repetidas ou
  fora de lugar, e com outra qualidade, outro tamanho ou outro número de frames por segundo.
- **Editor** com a montagem já feita: duas faixas de vídeo, duas de som, uma tela ou duas lado a lado para conferir
  se a boca bate com a fala, lâmina, fade cruzado de −3 dB e o som do original para completar o que o português não tem.
- **Sincronia fina**: acerta o som de cada pedaço pela imagem e pela música que as duas versões têm em comum, e leva os
  cortes para o silêncio. Onde não dá para medir, o Editor avisa que convém ouvir.
- **Volume igual**: deixa o som do original no volume do português, que nunca muda. As duas coisas se ligam e desligam.
- **Timelines guardadas** numa lista. Um trecho copiado de uma entra no mesmo lugar de outra, se as duas forem do mesmo
  vídeo original.
- **Som pronto** num `.mka` no tempo do original, de dois jeitos: refeito em AAC estéreo de 320 kbps, ou **sem reencodar**,
  com o português copiado do vídeo como ele está. Se o MKVToolNix estiver aberto, o vídeo e o som já entram nele.
- **Legenda em português** no tempo do original, se você tiver a dos vídeos em português.
- **Anotação dos capítulos**: um texto curto, pronto para copiar, que diz de quais vídeos em português o original foi feito.
- **Conversão de fps** opcional, numa cópia, quando os vídeos têm números de frames muito diferentes.
- **Fila** para comparar vários vídeos de uma vez, e arrastar e soltar os vídeos na janela.

Nada é enviado para a internet, e os seus vídeos nunca são alterados.

## Requisitos

| | Mínimo | Recomendado |
|---|---|---|
| Windows | 10 ou 11, de 64 bits | 11, de 64 bits |
| Processador | 4 núcleos, nota 5.500 ou mais no PassMark (Core i5-6500) | nota 23.500 ou mais (Core i5-13400, Ryzen 5 7600, Ryzen 7 5700X) |
| Memória | 8 GB | 16 GB |
| Placa de vídeo | qualquer uma, até a do próprio processador | qualquer uma |
| Espaço livre | 6 GB | 10 GB, num SSD |
| Tela | 1366 × 768 | 1920 × 1080 |
| **45 min de vídeo, contra 4 em português** | uns 2 min 30 s | uns 40 s |
| **45 min de vídeo, contra 30 em português** | uns 9 min | uns 2 min |

Esses números são uma **estimativa**, e não um teste em cada computador. Eles vêm de medidas feitas num Mac mini M4 de
16 GB, onde o programa nasceu:

- contra 4 vídeos em português, a comparação levou 36 s, 233 s de processador somando os núcleos e 2,3 GB de memória;
- contra 30 vídeos, 127 s, 546 s de processador e 3,5 GB de memória;
- no Editor, cada segundo de vídeo em 1080p custa uns 0,2 s de um núcleo; com duas telas, menos de meio núcleo.

O tempo no Windows foi calculado pela nota de vários núcleos do [PassMark](https://www.cpubenchmark.net): o M4 tem uns
23.500 pontos, e o Core i5-6500, uns 5.600. A placa de vídeo não acelera nada, porque toda a leitura é feita pelo
processador. O disco também conta: só contra os 4 vídeos, a comparação leu 3,9 GB, e num HD externo USB ela demora mais do
que está aí. A sincronia fina leva mais uns 5 a 25 s por
vídeo no mesmo Mac, medidos à parte, e roda enquanto você já mexe no Editor. O espaço livre é para o cache, que guarda o que já foi lido e se mantém perto de 3 GB.

## Instalar

### Pelo código

1. Instale o [Python](https://www.python.org/downloads/windows/) 3.12 ou mais novo, de 64 bits, com a opção *Add python.exe
   to PATH* marcada.
2. Baixe este repositório (**Code → Download ZIP**) e extraia para uma pasta.
3. Dê dois cliques em **`instalar.bat`**. Ele cria uma pasta só do programa para o Python e baixa as bibliotecas e o ffmpeg
   (uns 185 MB).
4. Dê dois cliques em **`abrir.bat`**.

Para saber se tudo funciona no seu computador, dê dois cliques em **`conferir.bat`**: em menos de um minuto, o programa cria
três vídeos pequenos, compara, toca, gera o som dos dois jeitos e diz se deu certo.

Quem já tem `ffmpeg` e `ffprobe` no PATH, ou prefere pôr os dois em `codigo\ffmpeg`, pode instalar só as bibliotecas:

```bat
py -m pip install -r requirements.txt
py codigo\dubvolta.py
```

### Pelo executável (extra)

Para não instalar o Python, há um `.zip` pronto em [**Releases**](../../releases). Extraia ele inteiro e abra
`DubVolta.exe`. Como o programa não tem assinatura paga, o Windows pode mostrar "O Windows protegeu o computador": clique em
*Mais informações* e em *Executar assim mesmo*.

O executável é gerado deste mesmo código por [`empacotar\gerar.py`](empacotar/gerar.py), e você pode gerar o seu.

## Usar

### 1. Comparar

1. Escolha o vídeo **original** (o que tem a imagem que você vai usar) e os vídeos em **português**, ou solte tudo na janela:
   o programa descobre qual é qual pelo idioma do som e pelos números nos nomes.
2. Clique em **Comparar**. O resultado diz quanto do vídeo tem português e o que falta, com uma prévia dos dois lados.
3. Clique em **Montar no Editor**.

Para vários originais, use **+ Adicionar à fila** e **Comparar a fila**. Cada um vira uma timeline no Editor.

### 2. Conferir e completar no Editor

As faixas **V1** e **A1** são o original; **V2** e **A2**, o português. A A2 é o som final.

- O que falta em português aparece em vermelho. Nada é completado sozinho: arraste o som do original para baixo em cima
  do lugar vermelho.
- Para trocar outro pedaço, corte com **Ctrl+B** nas duas pontas e arraste para baixo.
- **Ctrl+T** põe ou tira o fade de −3 dB de um corte, e **Pôr todos** põe em todos os cortes em que o som muda.
- A **Sincronia** e o **Volume**, na faixa A2, já vêm ligados. Espere o **medindo…** acabar para ouvir o resultado.
- A lista **O que falta**, à direita, leva a cada ponto que pede atenção e tem o botão que resolve cada um.
- Tudo se salva sozinho.

| Tecla | O que faz |
|---|---|
| Espaço | tocar e parar |
| ← → | um frame (com Shift, um segundo) |
| ↑ ↓ | corte anterior e seguinte |
| Ctrl+B | cortar na agulha |
| Ctrl+T | pôr ou tirar o fade do corte |
| N | ir para o próximo da lista |
| C | pôr o som do original no lugar escolhido |
| I e O | marcar o começo e o fim de um trecho |
| Ctrl+C e Ctrl+V | copiar o trecho e colar noutra timeline do mesmo original |
| , e . | adiantar e atrasar o som de um pedaço em 1 frame (com Shift, 10 milésimos de segundo) |
| Ctrl+Z e Ctrl+Y | desfazer e refazer |
| Ctrl + rolar | zoom |

O botão **Atalhos** do Editor mostra todas.

### 3. Gerar o som

**Gerar o som (.mka)** grava a faixa ao lado do vídeo original, com o idioma português marcado. Com o MKVToolNix aberto, o
vídeo e o som já entram nele, e juntar é com você. O nome da faixa se escreve no alto do Editor, à direita.

**Gerar sem reencodar** copia o som em português do vídeo, sem perder qualidade. Só são refeitos os cortes, os fades, os
trechos com o som do original e os pedaços em que você mudou o volume. Ele tem limites:

- um pedaço pode ficar até uns 15 milésimos de segundo fora do lugar, menos de meio frame. O outro botão é o mais exato;
- funciona com AAC comum e Dolby Digital. Com HE-AAC, MP3, Opus, DTS ou um português em outra velocidade não dá: o Editor
  diz o motivo e oferece o jeito normal.

## Onde ficam os arquivos

Em `%LOCALAPPDATA%\DubVolta`: `montagens` (as timelines do Editor), `cache` (pode apagar), `conferir` (o resultado do
`conferir.bat`) e `registro.txt` (os erros).

Se algo der errado, abra uma *issue* e mande o `conferir\resultado.txt` e o `registro.txt`. O registro cita os nomes dos seus
arquivos: dê uma olhada antes.

## Para quem vai mexer no código

```
codigo\       o programa. Começa em dubvolta.py; a janela é janela.py, e o Editor, editor.py
testes\       os testes automáticos
empacotar\    o ícone, o ffmpeg e o executável
```

- `sync_engine.py` acha de onde veio cada cena; `quadros.py`, `chaves.py` e `dense.py` leem os vídeos sem abrir mais do que
  precisam; `montagem.py` é a timeline; `encaixe.py` acerta o som; `tocador.py` toca e
  grava o som, e `sem_reencodar.py` o copia; `janela.py`, `pecas.py` e `resumo.py` são as telas; `sistema.py` tem tudo o que é só do Windows.
- Testes: `.venv\Scripts\python testes\todos.py`. Eles criam os próprios vídeos e não mexem nos seus dados.
- Executável: `.venv\Scripts\python -m pip install pyinstaller` e `.venv\Scripts\python empacotar\gerar.py`.
- [`windows.yml`](.github/workflows/windows.yml) faz as duas coisas no Windows do GitHub e, quando sai uma versão, põe o
  executável na página dela.

## O que já foi testado

No Windows do GitHub (Server 2025, a base do Windows 11, com 4 núcleos e 16 GB), a versão 1.1 passou pela instalação com o
`instalar.bat`, pelos testes automáticos e pelo `conferir.bat` do executável.

O uso com teclado e mouse de verdade (arrastar do Explorador, os atalhos, tocar com som, o MKVToolNix aberto) foi testado
lá na versão 1.0, e não foi repetido na 1.1.

Ainda não foi testado num PC de casa. Se você usar num, conte como foi: qualquer resultado ajuda.

## Licença

[MIT](LICENSE). Os componentes que o programa usa têm as próprias licenças, e o executável, por incluir o FFmpeg com x264, é
distribuído nos termos da GPL 3: veja [LICENCAS-DE-TERCEIROS.md](LICENCAS-DE-TERCEIROS.md).
