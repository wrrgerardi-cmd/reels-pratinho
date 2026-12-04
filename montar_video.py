#!/usr/bin/env python3
"""
Montador de vídeo - @guiapratinhofeliz
Você fornece as imagens (ou clipes) e o texto da narração; o script cuida de
voz, legendas, zoom suave e montagem. Não usa IA para roteiro nem para imagens.

Pasta do projeto (ex.: meu_video/):
    roteiro.txt            um bloco de texto por cena, separados por linha em branco
    1.jpg 2.png 3.mp4 ...  uma imagem ou clipe por cena, numerados na ordem
    legenda.txt            (opcional) legenda do post, copiada para a saída
    musica.mp3             (opcional) música de fundo só deste vídeo

Uso:
    python montar_video.py meu_video
"""
import re
import shutil
import sys
import time
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

import gerar_video as g

EXT_IMAGEM = {".jpg", ".jpeg", ".png", ".webp"}
EXT_VIDEO = {".mp4", ".mov", ".m4v", ".webm"}


def ler_cenas(pasta: Path) -> list:
    arq = pasta / "roteiro.txt"
    if not arq.exists():
        sys.exit(f"Não encontrei {arq}. Crie o roteiro.txt dentro da pasta.")
    texto = arq.read_text(encoding="utf-8-sig").strip()
    blocos = re.split(r"\n\s*\n", texto)
    return [" ".join(b.split()) for b in blocos if b.strip()]


def listar_midias(pasta: Path) -> list:
    achadas = {}
    for f in pasta.iterdir():
        m = re.fullmatch(r"(?:cena[-_ ]?)?(\d+)", f.stem, re.IGNORECASE)
        if m and f.suffix.lower() in EXT_IMAGEM | EXT_VIDEO:
            numero = int(m.group(1))
            if numero in achadas:
                sys.exit(f"Há dois arquivos com o número {numero}: "
                         f"{achadas[numero].name} e {f.name}")
            achadas[numero] = f
    return [achadas[n] for n in sorted(achadas)]


def preparar_imagem(origem: Path, destino: Path) -> Path:
    """Corrige a rotação da foto. Se não for vertical, põe um fundo desfocado."""
    im = ImageOps.exif_transpose(Image.open(origem)).convert("RGB")
    w, h = im.size
    proporcao = w / h
    if 0.50 <= proporcao <= 0.62:  # já é (quase) 9:16: o FFmpeg só corta a sobra
        im.save(destino, quality=95)
        return destino
    fundo = ImageOps.fit(im, (g.LARGURA, g.ALTURA), Image.LANCZOS)
    fundo = fundo.filter(ImageFilter.GaussianBlur(28))
    fundo = Image.blend(fundo, Image.new("RGB", fundo.size, (0, 0, 0)), 0.25)
    frente = ImageOps.contain(im, (g.LARGURA, g.ALTURA), Image.LANCZOS)
    fundo.paste(frente, ((g.LARGURA - frente.width) // 2,
                         (g.ALTURA - frente.height) // 2))
    fundo.save(destino, quality=95)
    return destino


def main():
    if len(sys.argv) < 2:
        sys.exit("Uso: python montar_video.py <pasta_do_projeto>")
    projeto = Path(sys.argv[1])
    if not projeto.is_dir():
        sys.exit(f"A pasta '{projeto}' não existe no repositório.")

    cenas = ler_cenas(projeto)
    midias = listar_midias(projeto)
    if not cenas:
        sys.exit("O roteiro.txt está vazio.")
    if len(cenas) != len(midias):
        sys.exit(f"O roteiro tem {len(cenas)} cena(s) (blocos separados por linha em "
                 f"branco), mas a pasta tem {len(midias)} imagem(ns)/clipe(s) "
                 f"numerados. Os dois números precisam ser iguais.")
    if (projeto / "musica.mp3").exists():
        g.MUSICA = projeto / "musica.mp3"

    saida = g.SAIDA / f"{g.slug(projeto.name)}_{time.strftime('%Y%m%d_%H%M%S')}"
    saida.mkdir(parents=True, exist_ok=True)

    print(f"Montando {len(cenas)} cenas...")
    videos, wavs, cenas_palavras = [], [], []
    for i, (texto, midia) in enumerate(zip(cenas, midias), 1):
        mp3, wav = saida / f"c{i}.mp3", saida / f"c{i}.wav"
        dur, palavras = g.gerar_voz(texto, mp3, wav)
        cena_mp4 = saida / f"c{i}.mp4"
        if midia.suffix.lower() in EXT_VIDEO:
            g.montar_cena(midia, dur, cena_mp4)
        else:
            img = preparar_imagem(midia, saida / f"b{i}.jpg")
            g.montar_cena_foto(img, dur, cena_mp4, i)
        wavs.append(wav)
        videos.append(cena_mp4)
        cenas_palavras.append((dur, palavras))
        print(f"   cena {i}/{len(cenas)} ok ({midia.name}, {dur:.1f}s)")

    print("Gerando legendas e juntando tudo...")
    g.gerar_ass(cenas_palavras, saida / "legenda.ass")
    g.concatenar(videos, saida / "videos.txt", saida / "video.mp4", saida)
    g.concatenar(wavs, saida / "audios.txt", saida / "narracao.wav", saida)
    g.montagem_final(saida)

    if (projeto / "legenda.txt").exists():
        shutil.copy(projeto / "legenda.txt", saida / "legenda_post.txt")
    for tmp in list(saida.glob("c*.*")) + list(saida.glob("b[0-9]*.*")):
        tmp.unlink()
    print(f"\nPronto! Vídeo: {saida / 'final.mp4'}")


if __name__ == "__main__":
    main()
