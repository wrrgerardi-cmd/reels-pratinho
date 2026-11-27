#!/usr/bin/env python3
"""
Gerador de Reels "faceless" - @guiapratinhofeliz (Receitas Infantis)
Fluxo: tema -> roteiro (Gemini ou Groq) -> voz (edge-tts) -> b-roll (Pixabay ou Pexels)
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
import urllib.parse
from pathlib import Path

import edge_tts
import requests

# ----------------------------- CONFIGURAÇÃO -----------------------------
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", "")
PIXABAY_API_KEY = os.environ.get("PIXABAY_API_KEY", "")
MODO_VISUAL = os.environ.get("MODO_VISUAL", "ia")  # "ia", "foto" ou "video"
HF_TOKEN = os.environ.get("HF_TOKEN", "")  # opcional (plano B de imagens por IA)
HF_IMAGE_MODEL = os.environ.get("HF_IMAGE_MODEL", "black-forest-labs/FLUX.1-schnell")
POLLINATIONS_API_KEY = os.environ.get("POLLINATIONS_API_KEY", "")  # opcional
FALLBACK_FOTO = os.environ.get("FALLBACK_FOTO", "0") == "1"  # foto do Pixabay se a IA falhar
INTERVALO_IA = float(os.environ.get("INTERVALO_IA", "5"))  # segundos entre pedidos de imagem
_ultimo_pedido = [0.0]
CONECTIVOS = {"a", "o", "as", "os", "e", "de", "do", "da", "dos", "das", "um", "uma",
              "que", "com", "para", "pra", "no", "na", "em", "ou", "se", "sem"}
CORES_FUNDO = ["FFE9C9", "D9F0D3", "FFD6E0", "D6E6FF", "FFF3B0"]
ESTILO = ("cute children's picture-book illustration, flat pastel colors, soft rounded "
          "shapes, warm friendly kitchen, simple clean background, vertical 9:16 "
          "composition, one single main subject centered, no people, no hands, "
          "no text, no letters, no words")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "")  # vazio = escolher automático
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "")  # vazio = escolher automático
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
- Cada cena tem "narracao" (1 ou 2 frases curtas, sem emojis), "busca" e
  "busca_alt". A "busca" são 1 a 3 palavras em INGLÊS, concretas e simples,
  que descrevam o que aparece na imagem e existam num banco de fotos de comida
  (ex.: "banana", "oatmeal bowl", "pancakes", "fruit skewers", "child eating").
  Evite termos abstratos. A "busca_alt" é 1 palavra em inglês, mais genérica
  (ex.: "fruit", "breakfast", "kitchen").
  A imagem de cada cena deve mostrar o ingrediente ou o prato citado na fala.
- Cada cena também tem "imagem": uma frase curta em INGLÊS (6 a 14 palavras)
  descrevendo UM único objeto principal, simples e concreto, que apareça na
  fala (ex.: "golden chicken nuggets on a white plate", "a bowl of mashed
  banana with a fork"). Não inclua pessoas, crianças, mãos nem vários objetos.
  A última cena (CTA) usa: "a cute smiling cartoon plate with colorful food".
  Nunca peça texto na imagem.
- Não prometa benefícios de saúde nem cura. Inclua uma frase de segurança
  quando fizer sentido (alérgenos, mel antes de 1 ano, risco de engasgo,
  supervisão de um adulto).

Responda SOMENTE com JSON neste formato:
{"titulo": "...", "legenda": "texto da legenda do post", "hashtags": ["#..."],
 "cenas": [{"narracao": "...", "imagem": "...", "busca": "...", "busca_alt": "..."}]}"""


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


def _ler_roteiro(texto: str):
    try:
        texto = re.sub(r"^```(?:json)?|```$", "", texto.strip()).strip()
        roteiro = json.loads(texto)
        return roteiro if roteiro.get("cenas") else None
    except (ValueError, AttributeError):
        return None


def _roteiro_gemini(tema: str):
    modelos = listar_modelos()
    if GEMINI_MODEL:
        modelos.insert(0, GEMINI_MODEL)
    corpo = {
        "contents": [{"parts": [{"text": PROMPT.replace("{tema}", tema)}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    for modelo in modelos[:4]:
        try:
            r = requests.post(_url_gemini(modelo), json=corpo, timeout=(10, 45))
        except requests.RequestException as e:
            print(f"Gemini {modelo}: {type(e).__name__}")
            continue
        if r.status_code == 200:
            try:
                texto = r.json()["candidates"][0]["content"]["parts"][0]["text"]
            except (KeyError, IndexError, ValueError):
                texto = ""
            roteiro = _ler_roteiro(texto)
            if roteiro:
                print(f"   roteiro: Gemini ({modelo})")
                return roteiro
            print(f"Gemini {modelo}: resposta fora do formato.")
        else:
            print(f"Gemini {modelo}: erro {r.status_code}")
        time.sleep(1)
    return None


def _modelos_groq() -> list:
    lista = [GROQ_MODEL] if GROQ_MODEL else []
    lista.append("llama-3.3-70b-versatile")
    try:
        r = requests.get("https://api.groq.com/openai/v1/models",
                         headers={"Authorization": f"Bearer {GROQ_API_KEY}"}, timeout=20)
        if r.status_code == 200:
            ids = [m["id"] for m in r.json().get("data", [])]
            lixo = ("whisper", "guard", "tts", "playai", "distil", "embed")
            lista += [i for i in ids if not any(x in i for x in lixo)
                      and any(x in i for x in ("70b", "120b", "versatile"))]
    except requests.RequestException:
        pass
    vistos = []
    for m in lista:
        if m not in vistos:
            vistos.append(m)
    return vistos[:4]


def _roteiro_groq(tema: str):
    for modelo in _modelos_groq():
        corpo = {
            "model": modelo,
            "messages": [{"role": "user", "content": PROMPT.replace("{tema}", tema)}],
            "response_format": {"type": "json_object"},
            "temperature": 0.7,
        }
        try:
            r = requests.post("https://api.groq.com/openai/v1/chat/completions",
                              headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                              json=corpo, timeout=(10, 60))
        except requests.RequestException as e:
            print(f"Groq {modelo}: {type(e).__name__}")
            continue
        if r.status_code == 200:
            try:
                texto = r.json()["choices"][0]["message"]["content"]
            except (KeyError, IndexError, ValueError):
                texto = ""
            roteiro = _ler_roteiro(texto)
            if roteiro:
                print(f"   roteiro: Groq ({modelo})")
                return roteiro
            print(f"Groq {modelo}: resposta fora do formato.")
        else:
            print(f"Groq {modelo}: erro {r.status_code} - {r.text[:120]!r}")
        time.sleep(1)
    return None


def gerar_roteiro(tema: str) -> dict:
    provedores = []
    if GEMINI_API_KEY:
        provedores.append(_roteiro_gemini)
    if GROQ_API_KEY:
        provedores.append(_roteiro_groq)
    for rodada in range(3):
        for provedor in provedores:
            roteiro = provedor(tema)
            if roteiro:
                return roteiro
        espera = 20 * (rodada + 1)
        print(f"Nenhum provedor respondeu. Nova rodada em {espera}s...")
        time.sleep(espera)
    sys.exit("Não consegui gerar o roteiro. Os provedores podem estar sobrecarregados; "
             "tente de novo em alguns minutos.")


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
    tokens = texto.split()
    if palavras and len(tokens) == len(palavras):  # recupera a pontuação do texto
        palavras = [(a, b, tok) for (a, b, _), tok in zip(palavras, tokens)]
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


def _hits_fotos(q: str, categoria: str, orientacao: str) -> list:
    params = {"key": PIXABAY_API_KEY, "q": q, "image_type": "photo",
              "orientation": orientacao, "per_page": 20, "safesearch": "true",
              "min_height": 900}
    if categoria:
        params["category"] = categoria
    try:
        r = requests.get("https://pixabay.com/api/", params=params, timeout=30)
        return r.json().get("hits", []) if r.status_code == 200 else []
    except (requests.RequestException, ValueError):
        return []


def buscar_foto(cena: dict, usados: set, destino: Path) -> str:
    busca = cena.get("busca", "")
    ultima = busca.split()[-1] if busca.split() else ""
    consultas = []
    for q in (busca, cena.get("busca_alt", ""), ultima, "healthy food"):
        if q and q not in consultas:
            consultas.append(q)
    for q in consultas:
        for categoria in ("food", ""):
            for orientacao in ("vertical", "all"):
                hits = [h for h in _hits_fotos(q, categoria, orientacao)
                        if h["id"] not in usados]
                if not hits:
                    time.sleep(0.3)
                    continue
                h = random.choice(hits[:5])
                usados.add(h["id"])
                with requests.get(h["largeImageURL"], timeout=60) as resp:
                    destino.write_bytes(resp.content)
                return q
    sys.exit(f"Nenhuma foto encontrada para: {cena.get('busca')}")


def _salvar_imagem(dados: bytes, base: Path):
    """Confere se são bytes de imagem de verdade e salva com a extensão certa."""
    if len(dados) < 5000:
        return None
    if dados[:3] == b"\xff\xd8\xff":
        ext = ".jpg"
    elif dados[:8] == b"\x89PNG\r\n\x1a\n":
        ext = ".png"
    elif dados[:4] == b"RIFF" and dados[8:12] == b"WEBP":
        ext = ".webp"
    else:
        return None
    destino = base.with_suffix(ext)
    destino.write_bytes(dados)
    return destino


def _ia_pollinations(prompt: str, seed: int):
    url = "https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt)
    params = {"width": 1024, "height": 1792, "seed": seed, "nologo": "true",
              "model": "flux"}
    headers = ({"Authorization": f"Bearer {POLLINATIONS_API_KEY}"}
               if POLLINATIONS_API_KEY else {})
    for tentativa in range(4):
        espera = INTERVALO_IA - (time.time() - _ultimo_pedido[0])
        if espera > 0:
            time.sleep(espera)
        try:
            r = requests.get(url, params=params, headers=headers, timeout=(10, 120))
        except requests.RequestException as e:
            _ultimo_pedido[0] = time.time()
            print(f"   Pollinations: {type(e).__name__}")
            time.sleep(8 * (tentativa + 1))
            continue
        _ultimo_pedido[0] = time.time()
        if r.status_code == 200 and r.content:
            return r.content
        print(f"   Pollinations: erro {r.status_code}")
        time.sleep(8 * (tentativa + 1))
    return None


def _ia_huggingface(prompt: str):
    if not HF_TOKEN:
        return None
    url = f"https://router.huggingface.co/hf-inference/models/{HF_IMAGE_MODEL}"
    try:
        r = requests.post(url, headers={"Authorization": f"Bearer {HF_TOKEN}"},
                          json={"inputs": prompt,
                                "parameters": {"width": 768, "height": 1344}},
                          timeout=(10, 180))
    except requests.RequestException as e:
        print(f"   HuggingFace: {type(e).__name__}")
        return None
    if r.status_code == 200:
        return r.content
    print(f"   HuggingFace: erro {r.status_code} - {r.text[:120]!r}")
    return None


def gerar_imagem_ia(cena: dict, base: Path, seed: int):
    assunto = cena.get("imagem") or cena.get("busca") or "healthy kids food"
    prompt = f"{assunto}. {ESTILO}"
    for fonte in (lambda: _ia_pollinations(prompt, seed),
                  lambda: _ia_huggingface(prompt)):
        dados = fonte()
        if dados:
            arquivo = _salvar_imagem(dados, base)
            if arquivo:
                return arquivo
    return None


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


def montar_cena_cor(dur: float, destino: Path, indice: int):
    """Fundo pastel simples, usado quando não foi possível gerar a imagem."""
    cor = CORES_FUNDO[indice % len(CORES_FUNDO)]
    rodar(["ffmpeg", "-y", "-f", "lavfi", "-i",
           f"color=c=0x{cor}:s={LARGURA}x{ALTURA}:r=30:d={dur:.3f}",
           "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
           str(destino)])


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
    if not (GEMINI_API_KEY or GROQ_API_KEY):
        sys.exit("Defina GEMINI_API_KEY e/ou GROQ_API_KEY.")
    if MODO_VISUAL != "ia" and not (PIXABAY_API_KEY or PEXELS_API_KEY):
        sys.exit("Defina PIXABAY_API_KEY (ou PEXELS_API_KEY).")
    tema = " ".join(sys.argv[1:]).strip() or input("Tema da receita: ").strip()

    print("1/5 Gerando roteiro...")
    roteiro = gerar_roteiro(tema)
    pasta = SAIDA / f"{slug(tema)}_{time.strftime('%Y%m%d_%H%M%S')}"
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "roteiro.json").write_text(
        json.dumps(roteiro, ensure_ascii=False, indent=2), encoding="utf-8")

    print("2/5 Gerando voz e buscando imagens...")
    usados, videos, wavs, cenas_palavras = set(), [], [], []
    for i, cena in enumerate(roteiro["cenas"], 1):
        mp3, wav = pasta / f"c{i}.mp3", pasta / f"c{i}.wav"
        dur, palavras = gerar_voz(cena["narracao"], mp3, wav)
        cena_mp4 = pasta / f"c{i}.mp4"
        bruto = None
        if MODO_VISUAL == "ia":
            bruto = gerar_imagem_ia(cena, pasta / f"b{i}", random.randint(1, 99999))
            if bruto:
                print("   imagem: ilustração por IA")
                montar_cena_foto(bruto, dur, cena_mp4, i, ia=True)
            elif FALLBACK_FOTO and PIXABAY_API_KEY:
                print("   IA indisponível, usando foto do Pixabay")
                bruto = pasta / f"b{i}.jpg"
                buscar_foto(cena, usados, bruto)
                montar_cena_foto(bruto, dur, cena_mp4, i)
            else:
                print("   IA indisponível, usando fundo simples")
                montar_cena_cor(dur, cena_mp4, i)
        elif MODO_VISUAL == "foto" and PIXABAY_API_KEY:
            bruto = pasta / f"b{i}.jpg"
            q = buscar_foto(cena, usados, bruto)
            montar_cena_foto(bruto, dur, cena_mp4, i)
            print(f"   imagem: '{q}'")
        else:
            bruto = pasta / f"b{i}.mp4"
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
    for tmp in list(pasta.glob("c*.*")) + list(pasta.glob("b[0-9]*.*")):
        tmp.unlink()
    print(f"\nPronto! Vídeo: {pasta / 'final.mp4'}")
    print(f"Legenda do post: {pasta / 'legenda_post.txt'}")


if __name__ == "__main__":
    main()
