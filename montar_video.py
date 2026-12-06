#!/usr/bin/env python3
"""
Montador de vídeo - @guiapratinhofeliz
Você fornece as imagens (ou clipes) e o texto da narração; o script cuida de
voz, legendas, zoom suave e montagem. Não usa IA para roteiro nem para imagens.
Este arquivo é independente: não precisa do gerar_video.py.

Pasta do projeto (ex.: meu_video/):
    roteiro.txt            um bloco de texto por cena, separados por linha em branco
    1.jpg 2.png 3.mp4 ...  uma imagem ou clipe por cena, numerados na ordem
    legenda.txt            (opcional) legenda do post, copiada para a saída
    musica.mp3             (opcional) música de fundo só deste vídeo

Uso:
    python montar_video.py meu_video
"""
import asyncio
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import edge_tts
from PIL import Image, ImageFilter, ImageOps

# ----------------------------- CONFIGURAÇÃO -----------------------------
VOZ = os.environ.get("VOZ", "pt-BR-FranciscaNeural")
VELOCIDADE = os.environ.get("VELOCIDADE", "+5%")
MUSICA = Path("musica.mp3")  # opcional: música de fundo (raiz do repositório)
SAIDA = Path("saida")
LARGURA, ALTURA = 1080, 1920
PALAVRAS_POR_LEGENDA = 3
CONECTIVOS = {"a", "o", "as", "os", "e", "de", "do", "da", "dos", "das", "um", "uma",
              "que", "com", "para", "pra", "no", "na", "em", "ou", "se", "sem"}
EXT_IMAGEM = {".jpg", ".jpeg", ".png", ".webp"}
EXT_VIDEO = {".mp4", ".mov", ".m4v", ".webm"}


# ------------------------------ UTILITÁRIOS ------------------------------
def slug(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", texto.lower()).strip("-")[:40] or "video"


def rodar(cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        print("Erro no comando:", " ".join(map(str, cmd)))
        print(r.stderr[-1500:])
        sys.exit(1)
    return r.stdout


def duracao(arquivo: Path) -> float:
    saida = rodar(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                   "-of", "csv=p=0", str(arquivo)])
    return float(saida.strip())


async def _tts(texto: str, destino: Path):
    try:
        com = edge_tts.Communicate(texto, VOZ, rate=VELOCIDADE, boundary="WordBoundary")
    except TypeError:  # versão antiga do edge-tts, sem o parâmetro boundary
        com = edge_tts.Communicate(texto, VOZ, rate=VELOCIDADE)
    palavras = []
    with open(destino, "wb") as f:
        async for ch in com.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])
            elif ch["type"] == "WordBoundary":
                ini = ch["offset"] / 1e7
                palavras.append((ini, ini + ch["duration"] / 1e7, ch["text"]))
    return palavras


def gerar_voz(texto: str, mp3: Path, wav: Path):
    palavras = asyncio.run(_tts(texto, mp3))
    rodar(["ffmpeg", "-y", "-i", str(mp3), "-ar", "44100", "-ac", "2", str(wav)])
    dur = duracao(wav)
    tokens = texto.split()
    if palavras and len(tokens) == len(palavras):  # recupera a pontuação do texto
        palavras = [(a, b, tok) for (a, b, _), tok in zip(palavras, tokens)]
    if not palavras:  # plano B: distribui as palavras de forma uniforme
        ws = texto.split()
        passo = dur / max(len(ws), 1)
        palavras = [(i * passo, (i + 1) * passo, w) for i, w in enumerate(ws)]
    return dur, palavras


def montar_cena_foto(imagem: Path, dur: float, destino: Path, indice: int,
                     ia: bool = False):
    n = int(dur * 30) + 2
    if indice % 2:
        z = f"1.25-0.25*on/{n}"   # zoom out
    else:
        z = f"1+0.25*on/{n}"      # zoom in
    # nas imagens de IA, corta a faixa de baixo (onde fica a marca d'água)
    corte = "crop=iw:trunc(ih*0.88/2)*2:0:0," if ia else ""
    filtro = (f"{corte}scale=1350:2400:force_original_aspect_ratio=increase,"
              f"crop=1350:2400,"
              f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
              f"d={n}:s={LARGURA}x{ALTURA}:fps=30,setsar=1,format=yuv420p")
    rodar(["ffmpeg", "-y", "-i", str(imagem), "-vf", filtro, "-t", f"{dur:.3f}",
           "-an", "-c:v", "libx264", "-preset", "veryfast", str(destino)])


def montar_cena(clipe: Path, dur: float, destino: Path):
    filtro = (f"scale={LARGURA}:{ALTURA}:force_original_aspect_ratio=increase,"
              f"crop={LARGURA}:{ALTURA},fps=30,setsar=1")
    rodar(["ffmpeg", "-y", "-stream_loop", "-1", "-i", str(clipe), "-t", f"{dur:.3f}",
           "-vf", filtro, "-an", "-c:v", "libx264", "-preset", "veryfast",
           "-pix_fmt", "yuv420p", str(destino)])


def _t(seg: float) -> str:
    h, m, s = int(seg // 3600), int(seg % 3600 // 60), seg % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _agrupar(palavras, maximo: int = PALAVRAS_POR_LEGENDA):
    """Agrupa palavras em legendas curtas, quebrando em pontuação e pausas."""
    grupos, atual = [], []
    for p in palavras:
        if atual and p[0] - atual[-1][1] > 0.35:
            grupos.append(atual)
            atual = []
        atual.append(p)
        fim_frase = p[2].rstrip("\"»”)").endswith((",", ".", "!", "?", ";", ":", "…"))
        palavra = re.sub(r"\W+", "", p[2]).lower()
        if (len(atual) == maximo and not fim_frase and palavra in CONECTIVOS):
            continue  # não termina a legenda em "de", "e", "o"... (aceita 1 a mais)
        if len(atual) >= maximo or fim_frase:
            grupos.append(atual)
            atual = []
    if atual:
        grupos.append(atual)
    return grupos


def gerar_ass(cenas_palavras, destino: Path):
    cab = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {LARGURA}
PlayResY: {ALTURA}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,84,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,520,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    linhas = []
    offset = 0.0
    for dur, palavras in cenas_palavras:
        grupos = _agrupar(palavras)
        for i, g in enumerate(grupos):
            ini = offset + g[0][0]
            prox = grupos[i + 1][0][0] if i + 1 < len(grupos) else dur
            fim = offset + min(prox, g[-1][1] + 0.4)
            texto = " ".join(re.sub(r"[.,;:…]+$", "", p[2]) for p in g).upper()
            linhas.append(f"Dialogue: 0,{_t(ini)},{_t(fim)},Default,,0,0,0,,{texto}")
        offset += dur
    destino.write_text(cab + "\n".join(linhas), encoding="utf-8")


def concatenar(arquivos, lista: Path, saida: Path, pasta: Path):
    lista.write_text("".join(f"file '{a.name}'\n" for a in arquivos), encoding="utf-8")
    rodar(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lista.name,
           "-c", "copy", saida.name], cwd=pasta)


def montagem_final(pasta: Path):
    cmd = ["ffmpeg", "-y", "-i", "video.mp4", "-i", "narracao.wav"]
    if MUSICA.exists():
        cmd += ["-stream_loop", "-1", "-i", str(MUSICA.resolve())]
        fc = ("[0:v]ass=legenda.ass[v];[1:a]volume=1.0[n];[2:a]volume=0.08[m];"
              "[n][m]amix=inputs=2:duration=first:dropout_transition=0[a]")
    else:
        fc = "[0:v]ass=legenda.ass[v];[1:a]anull[a]"
    cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
            "-shortest", "final.mp4"]
    rodar(cmd, cwd=pasta)


# ----------------------------- PROJETO -----------------------------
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
    fundo = ImageOps.fit(im, (LARGURA, ALTURA), Image.LANCZOS)
    fundo = fundo.filter(ImageFilter.GaussianBlur(28))
    fundo = Image.blend(fundo, Image.new("RGB", fundo.size, (0, 0, 0)), 0.25)
    frente = ImageOps.contain(im, (LARGURA, ALTURA), Image.LANCZOS)
    fundo.paste(frente, ((LARGURA - frente.width) // 2,
                         (ALTURA - frente.height) // 2))
    fundo.save(destino, quality=95)
    return destino


def main():
    global MUSICA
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
        MUSICA = projeto / "musica.mp3"

    saida = SAIDA / f"{slug(projeto.name)}_{time.strftime('%Y%m%d_%H%M%S')}"
    saida.mkdir(parents=True, exist_ok=True)

    print(f"Montando {len(cenas)} cenas...")
    videos, wavs, cenas_palavras = [], [], []
    for i, (texto, midia) in enumerate(zip(cenas, midias), 1):
        mp3, wav = saida / f"c{i}.mp3", saida / f"c{i}.wav"
        dur, palavras = gerar_voz(texto, mp3, wav)
        cena_mp4 = saida / f"c{i}.mp4"
        if midia.suffix.lower() in EXT_VIDEO:
            montar_cena(midia, dur, cena_mp4)
        else:
            img = preparar_imagem(midia, saida / f"b{i}.jpg")
            montar_cena_foto(img, dur, cena_mp4, i)
        wavs.append(wav)
        videos.append(cena_mp4)
        cenas_palavras.append((dur, palavras))
        print(f"   cena {i}/{len(cenas)} ok ({midia.name}, {dur:.1f}s)")

    print("Gerando legendas e juntando tudo...")
    gerar_ass(cenas_palavras, saida / "legenda.ass")
    concatenar(videos, saida / "videos.txt", saida / "video.mp4", saida)
    concatenar(wavs, saida / "audios.txt", saida / "narracao.wav", saida)
    montagem_final(saida)

    if (projeto / "legenda.txt").exists():
        shutil.copy(projeto / "legenda.txt", saida / "legenda_post.txt")
    for tmp in list(saida.glob("c*.*")) + list(saida.glob("b[0-9]*.*")):
        tmp.unlink()
    print(f"\nPronto! Vídeo: {saida / 'final.mp4'}")


if __name__ == "__main__":
    main()
