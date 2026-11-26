#!/usr/bin/env python3
"""
Gerador de Reels "faceless" - @guiapratinhofeliz (Receitas Infantis)
Fluxo: tema -> roteiro (Gemini) -> voz (edge-tts) -> b-roll (Pixabay ou Pexels)
       -> legendas (ASS) -> montagem (FFmpeg) -> saida/<pasta>/final.mp4

Uso:
    python gerar_video.py "bolinho de banana com aveia"
"""
import asyncio
import json
import os
import random
import re
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import edge_tts
import requests

# ----------------------------- CONFIGURAÇÃO -----------------------------
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", "")
PIXABAY_API_KEY = os.environ.get("PIXABAY_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "")  # vazio = escolher automático
VOZ = os.environ.get("VOZ", "pt-BR-FranciscaNeural")
VELOCIDADE = os.environ.get("VELOCIDADE", "+5%")
MUSICA = Path("musica.mp3")  # opcional: coloque um mp3 livre de direitos aqui
SAIDA = Path("saida")
LARGURA, ALTURA = 1080, 1920
PALAVRAS_POR_LEGENDA = 3

PROMPT = """Você cria roteiros de Reels para o perfil @guiapratinhofeliz, \
de receitas infantis, para pais e cuidadores.
Tema: {tema}

Regras:
- Português do Brasil, tom acolhedor e direto.
- 90 a 130 palavras de narração no total, divididas em 6 a 8 cenas.
- A primeira cena é um gancho de até 12 palavras.
- A última cena é um CTA curto (salvar o vídeo e seguir o perfil).
- Cada cena tem "narracao" (1 ou 2 frases curtas, sem emojis) e "busca"
  (2 a 4 palavras em INGLÊS para buscar um vídeo vertical de banco de imagens,
  ex.: "mashed banana bowl").
- Não prometa benefícios de saúde nem cura. Inclua uma frase de segurança
  quando fizer sentido (alérgenos, mel antes de 1 ano, risco de engasgo,
  supervisão de um adulto).

Responda SOMENTE com JSON neste formato:
{"titulo": "...", "legenda": "texto da legenda do post", "hashtags": ["#..."],
 "cenas": [{"narracao": "...", "busca": "..."}]}"""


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


# ------------------------------- 1. ROTEIRO -------------------------------
def _url_gemini(modelo: str) -> str:
    return (f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{modelo}:generateContent?key={GEMINI_API_KEY}")


def listar_modelos() -> list:
    """Lista os modelos 'flash' disponíveis, do mais novo para o mais antigo."""
    padrao = ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-flash-latest"]
    try:
        r = requests.get("https://generativelanguage.googleapis.com/v1beta/models",
                         params={"key": GEMINI_API_KEY, "pageSize": 100}, timeout=30)
        if r.status_code != 200:
            print(f"Não consegui listar os modelos ({r.status_code}).")
            return padrao
        nomes = [m["name"].split("/")[-1] for m in r.json().get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])]
    except requests.RequestException as e:
        print("Falha ao listar modelos:", e)
        return padrao
    numerados = [n for n in nomes if re.fullmatch(r"gemini-\d+(?:\.\d+)?-flash", n)]
    numerados.sort(key=lambda n: float(re.search(r"\d+(?:\.\d+)?", n).group()),
                   reverse=True)
    extras = [n for n in nomes if n == "gemini-flash-latest"]
    return (numerados + extras) or padrao


def gerar_roteiro(tema: str) -> dict:
    modelos = listar_modelos()
    if GEMINI_MODEL:
        modelos.insert(0, GEMINI_MODEL)
    print("   modelos a tentar:", ", ".join(modelos[:5]))
    corpo = {
        "contents": [{"parts": [{"text": PROMPT.replace("{tema}", tema)}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    total = min(len(modelos) * 2, 10)
    for tentativa in range(total):
        modelo = modelos[tentativa % len(modelos)]
        try:
            r = requests.post(_url_gemini(modelo), json=corpo, timeout=(15, 60))
        except requests.RequestException as e:
            print(f"Modelo {modelo}: erro de rede/tempo esgotado ({type(e).__name__}).")
            time.sleep(3)
            continue
        if r.status_code == 200:
            try:
                texto = r.json()["candidates"][0]["content"]["parts"][0]["text"]
                texto = re.sub(r"^```(?:json)?|```$", "", texto.strip()).strip()
                roteiro = json.loads(texto)
                if roteiro.get("cenas"):
                    print(f"   modelo usado: {modelo}")
                    return roteiro
            except (KeyError, IndexError, ValueError):
                pass
            print(f"Modelo {modelo}: resposta fora do formato.")
        else:
            print(f"Modelo {modelo}: erro {r.status_code} - {r.text[:150]!r}")
        time.sleep(4 + tentativa * 2)
    sys.exit("Não consegui gerar o roteiro com nenhum modelo. "
             "Tente rodar de novo em alguns minutos (o Gemini pode estar sobrecarregado).")


# --------------------------------- 2. VOZ ---------------------------------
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
    if not palavras:  # plano B: distribui as palavras de forma uniforme
        ws = texto.split()
        passo = dur / max(len(ws), 1)
        palavras = [(i * passo, (i + 1) * passo, w) for i, w in enumerate(ws)]
    return dur, palavras


# -------------------------------- 3. B-ROLL --------------------------------
def buscar_pexels(consulta: str, usados: set, destino: Path):
    headers = {"Authorization": PEXELS_API_KEY}
    for q in (consulta, "cooking food kitchen"):
        r = requests.get("https://api.pexels.com/videos/search", headers=headers,
                         params={"query": q, "orientation": "portrait", "per_page": 15},
                         timeout=30)
        videos = [v for v in r.json().get("videos", []) if v["id"] not in usados]
        if videos:
            break
    if not videos:
        sys.exit(f"Nenhum vídeo encontrado no Pexels para: {consulta}")
    v = random.choice(videos[:8])
    usados.add(v["id"])
    arqs = [f for f in v["video_files"]
            if f.get("file_type") == "video/mp4" and f["height"] >= f["width"]]
    bons = sorted([f for f in arqs if f["height"] >= 1080], key=lambda f: f["height"])
    escolhido = bons[0] if bons else max(arqs, key=lambda f: f["height"])
    with requests.get(escolhido["link"], stream=True, timeout=120) as resp:
        with open(destino, "wb") as f:
            for bloco in resp.iter_content(1 << 16):
                f.write(bloco)


def buscar_pixabay(consulta: str, usados: set, destino: Path):
    palavras = consulta.split()
    tentativas = [consulta, " ".join(palavras[:2]), "cooking food kitchen"]
    hits = []
    for q in tentativas:
        r = requests.get("https://pixabay.com/api/videos/",
                         params={"key": PIXABAY_API_KEY, "q": q, "per_page": 20,
                                 "safesearch": "true"}, timeout=30)
        hits = [h for h in r.json().get("hits", []) if h["id"] not in usados]
        if hits:
            break
    if not hits:
        sys.exit(f"Nenhum vídeo encontrado no Pixabay para: {consulta}")
    h = random.choice(hits[:10])
    usados.add(h["id"])
    tamanhos = h["videos"]
    link = (tamanhos.get("large", {}).get("url")
            or tamanhos.get("medium", {}).get("url")
            or tamanhos.get("small", {}).get("url"))
    with requests.get(link, stream=True, timeout=120) as resp:
        with open(destino, "wb") as f:
            for bloco in resp.iter_content(1 << 16):
                f.write(bloco)


def buscar_clipe(consulta: str, usados: set, destino: Path):
    if PIXABAY_API_KEY:
        return buscar_pixabay(consulta, usados, destino)
    return buscar_pexels(consulta, usados, destino)


def montar_cena(clipe: Path, dur: float, destino: Path):
    filtro = (f"scale={LARGURA}:{ALTURA}:force_original_aspect_ratio=increase,"
              f"crop={LARGURA}:{ALTURA},fps=30,setsar=1")
    rodar(["ffmpeg", "-y", "-stream_loop", "-1", "-i", str(clipe), "-t", f"{dur:.3f}",
           "-vf", filtro, "-an", "-c:v", "libx264", "-preset", "veryfast",
           "-pix_fmt", "yuv420p", str(destino)])


# ------------------------------- 4. LEGENDAS -------------------------------
def _t(seg: float) -> str:
    h, m, s = int(seg // 3600), int(seg % 3600 // 60), seg % 60
    return f"{h}:{m:02d}:{s:05.2f}"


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
        grupos = [palavras[i:i + PALAVRAS_POR_LEGENDA]
                  for i in range(0, len(palavras), PALAVRAS_POR_LEGENDA)]
        for i, g in enumerate(grupos):
            ini = offset + g[0][0]
            fim = offset + (grupos[i + 1][0][0] if i + 1 < len(grupos) else dur)
            texto = " ".join(p[2] for p in g).upper()
            linhas.append(f"Dialogue: 0,{_t(ini)},{_t(fim)},Default,,0,0,0,,{texto}")
        offset += dur
    destino.write_text(cab + "\n".join(linhas), encoding="utf-8")


# ------------------------------ 5. MONTAGEM ------------------------------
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


# ----------------------------------- MAIN -----------------------------------
def main():
    if not GEMINI_API_KEY or not (PIXABAY_API_KEY or PEXELS_API_KEY):
        sys.exit("Defina GEMINI_API_KEY e também PIXABAY_API_KEY (ou PEXELS_API_KEY).")
    tema = " ".join(sys.argv[1:]).strip() or input("Tema da receita: ").strip()

    print("1/5 Gerando roteiro...")
    roteiro = gerar_roteiro(tema)
    pasta = SAIDA / f"{slug(tema)}_{time.strftime('%Y%m%d_%H%M%S')}"
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "roteiro.json").write_text(
        json.dumps(roteiro, ensure_ascii=False, indent=2), encoding="utf-8")

    print("2/5 Gerando voz e buscando vídeos...")
    usados, videos, wavs, cenas_palavras = set(), [], [], []
    for i, cena in enumerate(roteiro["cenas"], 1):
        mp3, wav = pasta / f"c{i}.mp3", pasta / f"c{i}.wav"
        dur, palavras = gerar_voz(cena["narracao"], mp3, wav)
        bruto, cena_mp4 = pasta / f"b{i}.mp4", pasta / f"c{i}.mp4"
        buscar_clipe(cena["busca"], usados, bruto)
        montar_cena(bruto, dur, cena_mp4)
        wavs.append(wav)
        videos.append(cena_mp4)
        cenas_palavras.append((dur, palavras))
        print(f"   cena {i}/{len(roteiro['cenas'])} ok ({dur:.1f}s)")

    print("3/5 Gerando legendas...")
    gerar_ass(cenas_palavras, pasta / "legenda.ass")

    print("4/5 Juntando cenas e áudio...")
    concatenar(videos, pasta / "videos.txt", pasta / "video.mp4", pasta)
    concatenar(wavs, pasta / "audios.txt", pasta / "narracao.wav", pasta)

    print("5/5 Renderizando vídeo final...")
    montagem_final(pasta)

    texto_post = (f"{roteiro.get('legenda', '')}\n\n"
                  f"{' '.join(roteiro.get('hashtags', []))}\n")
    (pasta / "legenda_post.txt").write_text(texto_post, encoding="utf-8")
    for tmp in list(pasta.glob("c*.*")) + list(pasta.glob("b*.mp4")):
        tmp.unlink()
    print(f"\nPronto! Vídeo: {pasta / 'final.mp4'}")
    print(f"Legenda do post: {pasta / 'legenda_post.txt'}")


if __name__ == "__main__":
    main()
