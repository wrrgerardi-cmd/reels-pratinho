#!/usr/bin/env python3
"""Gerador de Reels do Pratinho Feliz.

Uso: python gerar_video.py "tema da receita"

Variáveis de ambiente necessárias:
  GEMINI_API_KEY ou GROQ_API_KEY
Opcional:
  POLLINATIONS_API_KEY, HF_TOKEN, PIXABAY_API_KEY
  MODO_VISUAL=ia|foto (padrão: ia)
  FALLBACK_FOTO=1 (permite foto do Pixabay se a IA falhar)
"""
import asyncio
import io
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import edge_tts
import requests
from PIL import Image

# Configurações
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
POLLINATIONS_API_KEY = os.getenv("POLLINATIONS_API_KEY", "")
HF_TOKEN = os.getenv("HF_TOKEN", "")
HF_IMAGE_MODEL = os.getenv("HF_IMAGE_MODEL", "black-forest-labs/FLUX.1-schnell")
PIXABAY_API_KEY = os.getenv("PIXABAY_API_KEY", "")
MODO_VISUAL = os.getenv("MODO_VISUAL", "ia").lower()
FALLBACK_FOTO = os.getenv("FALLBACK_FOTO", "0") == "1"
VOZ = os.getenv("VOZ", "pt-BR-FranciscaNeural")
VELOCIDADE = os.getenv("VELOCIDADE", "+5%")
SAIDA = Path("saida")
MUSICA = Path("musica.mp3")
W, H = 1080, 1920
ULTIMO_PEDIDO_IA = 0.0
POLLINATIONS_MODELO = os.getenv("POLLINATIONS_MODEL", "flux")
POLLINATIONS_INDISPONIVEL = False

ESTILO = (
    "cute children's picture-book illustration, flat pastel colors, soft rounded "
    "shapes, warm friendly kitchen, clean background, vertical 9:16 composition, "
    "one single main subject centered, no people, no hands, no text, no letters"
)

PROMPT = """Crie um roteiro de Reel para @guiapratinhofeliz, perfil brasileiro
de receitas para pais e cuidadores. Tema: {tema}

Regras:
- Português do Brasil, acolhedor, direto e natural.
- 45 a 65 palavras de narração no total, em 5 ou 6 cenas.
- O vídeo deve ficar próximo de 20 a 30 segundos; frases curtas, sem repetição.
- Primeira cena: gancho de até 8 palavras.
- Última cena: convite curto para salvar e seguir o perfil.
- Cada cena deve ter os campos "narracao", "imagem", "busca" e "busca_alt".
- "imagem": descrição em inglês de 6 a 14 palavras, concreta, de um único prato
  ou ingrediente que apareça na fala. Sem pessoas, mãos ou texto.
- "busca": 3 a 6 palavras em inglês, incluindo o alimento ou prato específico.
- "busca_alt": 3 a 6 palavras em inglês, sinônimos específicos do mesmo assunto.
- Nunca use buscas genéricas como healthy food, meal ou food.
- Para gancho e encerramento, descreva o prato final da receita; mantém os ingredientes coerentes.
- Não prometa benefícios de saúde ou cura. Inclua avisos de segurança quando
  forem pertinentes (idade, alergênicos, risco de engasgo e supervisão).
- Não invente recomendações nutricionais nem indique alimentos inadequados
  para bebês sem ressalvas.

Responda somente JSON:
{{"titulo":"...","legenda":"...","hashtags":["#..."],
 "cenas":[{{"narracao":"...","imagem":"...","busca":"...","busca_alt":"..."}}]}}
"""


def rodar(cmd, cwd=None):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(p.stderr[-2000:] or "Falha ao executar comando externo.")
    return p.stdout


def slug(texto):
    import unicodedata
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", texto.lower()).strip("-")[:40] or "reel"


def validar_roteiro(r):
    if not isinstance(r, dict) or not isinstance(r.get("cenas"), list):
        return False, "estrutura JSON inválida"
    cenas = r["cenas"]
    if not 5 <= len(cenas) <= 6:
        return False, "o roteiro precisa ter 5 ou 6 cenas"
    campos = ("narracao", "imagem", "busca", "busca_alt")
    for i, cena in enumerate(cenas, 1):
        if not isinstance(cena, dict) or any(
            not isinstance(cena.get(k), str) or not cena[k].strip() for k in campos
        ):
            return False, f"a cena {i} está incompleta"
    texto = " ".join(c["narracao"] for c in cenas)
    palavras = re.findall(r"\b[\wÀ-ÿ'-]+\b", texto, flags=re.UNICODE)
    if not 40 <= len(palavras) <= 70:
        return False, f"roteiro com {len(palavras)} palavras; esperado de 40 a 70"
    return True, f"{len(palavras)} palavras, {len(cenas)} cenas"


def extrair_json(texto):
    texto = re.sub(r"^```(?:json)?\s*|\s*```$", "", texto.strip())
    try:
        return json.loads(texto)
    except json.JSONDecodeError:
        return None


def gerar_roteiro(tema):
    prompt = PROMPT.format(tema=tema)
    candidatos = []

    if GEMINI_API_KEY:
        try:
            url = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"{GEMINI_MODEL}:generateContent"
            )
            resp = requests.post(
                url, params={"key": GEMINI_API_KEY},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json"},
                }, timeout=90,
            )
            if resp.ok:
                txt = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                candidatos.append(("Gemini", extrair_json(txt)))
            else:
                print(
                    f"Gemini respondeu com HTTP {resp.status_code}: "
                    f"{resp.text[:1000]}"
                )
        except (requests.RequestException, KeyError, IndexError, ValueError) as e:
            print(f"Falha no Gemini: {type(e).__name__}")

    if GROQ_API_KEY:
        try:
            resp = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                json={
                    "model": GROQ_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.6,
                }, timeout=90,
            )
            if resp.ok:
                txt = resp.json()["choices"][0]["message"]["content"]
                candidatos.append(("Groq", extrair_json(txt)))
            else:
                print(
                    f"Groq respondeu com HTTP {resp.status_code}: "
                    f"{resp.text[:1000]}"
                )
        except (requests.RequestException, KeyError, IndexError, ValueError) as e:
            print(f"Falha no Groq: {type(e).__name__}")

    for nome, roteiro in candidatos:
        ok, motivo = validar_roteiro(roteiro)
        if ok:
            print(f"Roteiro aprovado estruturalmente por {nome}: {motivo}.")
            return roteiro
        print(f"Resposta de {nome} rejeitada: {motivo}.")

    raise RuntimeError(
        "Nenhum provedor gerou um roteiro válido. Tente novamente ou ajuste o tema."
    )


async def sintetizar(texto, destino):
    comunicacao = edge_tts.Communicate(texto, VOZ, rate=VELOCIDADE)
    await comunicacao.save(str(destino))


def gerar_voz(texto, pasta, indice):
    mp3 = pasta / f"voz_{indice}.mp3"
    wav = pasta / f"voz_{indice}.wav"
    asyncio.run(sintetizar(texto, mp3))
    rodar(["ffmpeg", "-y", "-i", str(mp3), "-ar", "44100", "-ac", "2", str(wav)])
    dur = float(rodar([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "csv=p=0", str(wav)
    ]).strip())
    return wav, dur


def salvar_imagem(dados, destino_base):
    if not dados or len(dados) < 5000:
        return None
    if dados.startswith(b"\xff\xd8\xff"):
        ext = ".jpg"
    elif dados.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = ".png"
    elif dados[:4] == b"RIFF" and dados[8:12] == b"WEBP":
        ext = ".webp"
    else:
        return None
    try:
        with Image.open(io.BytesIO(dados)) as img:
            img.verify()
        with Image.open(io.BytesIO(dados)) as img:
            img.load()
            if min(img.size) < 256:
                return None
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    destino = destino_base.with_suffix(ext)
    destino.write_bytes(dados)
    return destino


def imagem_ia(cena, destino_base, seed):
    global ULTIMO_PEDIDO_IA, POLLINATIONS_INDISPONIVEL
    assunto = cena["imagem"]
    prompt = f"{assunto}. {ESTILO}"
    url = "https://gen.pollinations.ai/image/" + urllib.parse.quote(prompt, safe="")
    if not POLLINATIONS_INDISPONIVEL:
        espera = max(0, 5 - (time.time() - ULTIMO_PEDIDO_IA))
        if espera:
            time.sleep(espera)
        try:
            r = requests.get(
                url,
                params={"width": 1024, "height": 1792, "seed": seed,
                        "model": POLLINATIONS_MODELO},
                headers=({"Authorization": f"Bearer {POLLINATIONS_API_KEY}"}
                         if POLLINATIONS_API_KEY else {}),
                timeout=(15, 150),
            )
            ULTIMO_PEDIDO_IA = time.time()
            if r.ok:
                imagem = salvar_imagem(r.content, destino_base)
                if imagem:
                    print("   Provedor: Pollinations.")
                    return imagem
            print(f"Pollinations não entregou imagem válida (HTTP {r.status_code}).")
            if r.status_code in (401, 402, 403):
                POLLINATIONS_INDISPONIVEL = True
                print("   Pollinations indisponível nesta execução; confira autenticação e créditos.")
        except requests.RequestException as e:
            ULTIMO_PEDIDO_IA = time.time()
            print(f"Falha no Pollinations: {type(e).__name__}")

    if HF_TOKEN:
        try:
            r = requests.post(
                f"https://router.huggingface.co/hf-inference/models/{HF_IMAGE_MODEL}",
                headers={"Authorization": f"Bearer {HF_TOKEN}"},
                json={"inputs": prompt, "parameters": {"width": 768, "height": 1344}},
                timeout=(15, 180),
            )
            if r.ok:
                imagem = salvar_imagem(r.content, destino_base)
                if imagem:
                    print("   Provedor: Hugging Face.")
                    return imagem
            print(f"Hugging Face não entregou imagem válida (HTTP {r.status_code}).")
        except requests.RequestException as e:
            print(f"Falha no Hugging Face: {type(e).__name__}")
    return None


# Termos genéricos não contam como evidência de relevância.
TERMOS_GENERICOS = set("""
a an the of and with on in at for to from is are photo photograph image picture
food foods healthy fresh delicious tasty meal meals snack snacks breakfast lunch
dinner recipe recipes kitchen table plate bowl serving background close up
homemade simple easy colorful organic natural sweet cooked baked raw ripe
""".split())


def palavras_relevantes(texto):
    """Normaliza termos em inglês; ignora palavras genéricas e plurais comuns."""
    termos = set()
    for palavra in re.findall(r"[a-z]+", texto.lower()):
        if palavra in TERMOS_GENERICOS or len(palavra) < 3:
            continue
        if palavra.endswith("ies") and len(palavra) > 4:
            palavra = palavra[:-3] + "y"
        elif palavra.endswith("s") and not palavra.endswith(("ss", "us", "is")):
            palavra = palavra[:-1]
        if palavra not in TERMOS_GENERICOS:
            termos.add(palavra)
    return termos


def foto_pixabay(cena, destino):
    if not PIXABAY_API_KEY:
        return None
    # A consulta alternativa não pode abandonar o assunto da descrição visual.
    referencia = palavras_relevantes(cena["imagem"])
    principal = palavras_relevantes(cena["busca"])
    if not referencia or not principal:
        return None
    candidatos = {}
    consultas = dict.fromkeys((cena["busca"], cena["busca_alt"]))
    for consulta in consultas:
        termos = palavras_relevantes(consulta)
        if not termos or not (termos & referencia) or not (termos & principal):
            continue
        try:
            r = requests.get(
                "https://pixabay.com/api/",
                params={
                    "key": PIXABAY_API_KEY, "q": consulta, "image_type": "photo",
                    "orientation": "vertical", "per_page": 30, "safesearch": "true",
                }, timeout=30,
            )
            if not r.ok:
                print(f"   Pixabay: HTTP {r.status_code}.")
                continue
            for hit in r.json().get("hits", []):
                tags = palavras_relevantes(hit.get("tags", ""))
                comuns = tags & principal
                if not comuns or not (tags & referencia):
                    continue
                nota = len(comuns) / len(principal)
                # Exige ao menos dois termos quando a busca tem dois ou mais.
                if nota < 0.30 or len(comuns) < min(2, len(principal)):
                    continue
                url = hit.get("largeImageURL")
                if not url:
                    continue
                pontos = (nota, len(tags & referencia))
                if url not in candidatos or pontos > candidatos[url][0]:
                    candidatos[url] = (pontos, hit)
        except (requests.RequestException, ValueError, KeyError):
            continue

    for url, (pontos, hit) in sorted(
        candidatos.items(), key=lambda item: item[1][0], reverse=True
    ):
        try:
            img = requests.get(url, timeout=60)
            if img.ok:
                salvo = salvar_imagem(img.content, destino)
                if salvo:
                    print(f"   Pixabay: correspondência {pontos[0]:.0%}; ID {hit.get('id', '?')}.")
                    return salvo
        except requests.RequestException:
            continue
    print("   Pixabay: nenhuma fotografia suficientemente relevante.")
    return None


def montar_imagem(imagem, dur, destino, indice):
    frames = max(2, int(dur * 30))
    zoom = f"1+0.20*on/{frames}" if indice % 2 == 0 else f"1.20-0.20*on/{frames}"
    filtro = (
        "scale=1350:2400:force_original_aspect_ratio=increase,"
        "crop=1350:2400,"
        f"zoompan=z='{zoom}':x='iw/2-(iw/zoom/2)':"
        f"y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps=30,"
        "setsar=1,format=yuv420p"
    )
    rodar([
        "ffmpeg", "-y", "-loop", "1", "-i", str(imagem), "-vf", filtro,
        "-t", f"{dur:.3f}", "-an", "-c:v", "libx264", "-preset", "veryfast",
        str(destino),
    ])


def criar_legendas(roteiro, duracoes, destino):
    # Legendas simples por cena: legíveis e sincronizadas com a duração da narração.
    linhas = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}",
        "", "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,"
        "BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,"
        "BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding",
        "Style: Default,Arial,78,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,"
        "-1,0,0,0,100,100,0,0,1,5,2,2,60,60,520,1",
        "", "[Events]",
        "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
    ]

    def ts(seg):
        h = int(seg // 3600)
        m = int(seg % 3600 // 60)
        s = seg % 60
        return f"{h}:{m:02d}:{s:05.2f}"

    offset = 0.0
    for cena, dur in zip(roteiro["cenas"], duracoes):
        frase = cena["narracao"].replace("{", "").replace("}", "")
        palavras = frase.split()
        grupos = [" ".join(palavras[i:i + 5]) for i in range(0, len(palavras), 5)]
        for i, grupo in enumerate(grupos):
            ini = offset + dur * i / len(grupos)
            fim = offset + dur * (i + 1) / len(grupos)
            texto = grupo.upper().replace(",", "").replace(".", "")
            linhas.append(
                f"Dialogue: 0,{ts(ini)},{ts(fim)},Default,,0,0,0,,{texto}"
            )
        offset += dur
    destino.write_text("\n".join(linhas) + "\n", encoding="utf-8")



def montar_final(pasta, quantidade):
    lista = pasta / "lista.txt"
    lista.write_text(
        "".join(f"file 'cena_{i}.mp4'\n" for i in range(1, quantidade + 1)),
        encoding="utf-8",
    )

    # Como o FFmpeg já executa dentro da pasta do vídeo,
    # usamos apenas os nomes dos arquivos, sem repetir o caminho.
    rodar([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lista.name,
        "-c", "copy", "video_sem_legenda.mp4",
    ], cwd=pasta)

    cmd = [
        "ffmpeg", "-y", "-i", "video_sem_legenda.mp4",
        "-i", "narracao.wav",
    ]

    if MUSICA.exists():
        cmd += ["-stream_loop", "-1", "-i", str(MUSICA.resolve())]
        filtro = (
            "[0:v]ass=legenda.ass[v];[1:a]volume=1.0[n];"
            "[2:a]volume=0.08[m];[n][m]amix=inputs=2:duration=first[a]"
        )
    else:
        filtro = "[0:v]ass=legenda.ass[v];[1:a]anull[a]"

    cmd += [
        "-filter_complex", filtro, "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
        "-shortest", "final.mp4",
    ]

    rodar(cmd, cwd=pasta)



def main():
    if not (GEMINI_API_KEY or GROQ_API_KEY):
        raise SystemExit("Configure GEMINI_API_KEY ou GROQ_API_KEY nos Secrets do GitHub.")
    if MODO_VISUAL not in ("ia", "foto"):
        raise SystemExit("MODO_VISUAL deve ser 'ia' ou 'foto'.")
    tema = " ".join(sys.argv[1:]).strip()
    if not tema:
        raise SystemExit('Informe o tema: python gerar_video.py "tema da receita"')

    print("1/5 Gerando e validando roteiro...")
    roteiro = gerar_roteiro(tema)
    pasta = SAIDA / f"{slug(tema)}_{time.strftime('%Y%m%d_%H%M%S')}"
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "roteiro.json").write_text(
        json.dumps(roteiro, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("2/5 Gerando narração e imagens...")
    wavs, duracoes, videos = [], [], []
    for i, cena in enumerate(roteiro["cenas"], 1):
        wav, dur = gerar_voz(cena["narracao"], pasta, i)
        wavs.append(wav)
        duracoes.append(dur)
        bruto = None
        if MODO_VISUAL == "ia":
            bruto = imagem_ia(cena, pasta / f"imagem_{i}", random.randint(1, 999999))
            if bruto:
                print(f"   Cena {i}: imagem gerada por IA.")
            elif FALLBACK_FOTO:
                bruto = foto_pixabay(cena, pasta / f"imagem_{i}.jpg")
                if bruto:
                    print(f"   Cena {i}: usando foto alternativa do Pixabay.")
        else:
            bruto = foto_pixabay(cena, pasta / f"imagem_{i}.jpg")

        # Não criar fundo genérico: sem imagem real, interrompe para evitar vídeo ruim.
        if not bruto:
            raise RuntimeError(
                f"Não foi possível obter imagem para a cena {i}. "
                "A montagem foi interrompida. Verifique a IA ou configure "
                "PIXABAY_API_KEY e FALLBACK_FOTO=1."
            )

        cena_mp4 = pasta / f"cena_{i}.mp4"
        montar_imagem(bruto, dur, cena_mp4, i)
        videos.append(cena_mp4)
        print(f"   Cena {i}/{len(roteiro['cenas'])} pronta ({dur:.1f}s).")

    print("3/5 Criando legendas...")
    criar_legendas(roteiro, duracoes, pasta / "legenda.ass")

    print("4/5 Juntando narração...")
    lista_audio = pasta / "audios.txt"
    lista_audio.write_text(
        "".join(f"file '{wav.name}'\n" for wav in wavs), encoding="utf-8"
    )
    rodar([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lista_audio.name,
        "-c", "copy", "narracao.wav",
    ], cwd=pasta)

    print("5/5 Renderizando vídeo...")
    montar_final(pasta, len(videos))
    post = (
        f"{roteiro.get('legenda', '')}\n\n"
        f"{' '.join(roteiro.get('hashtags', []))}\n"
    )
    (pasta / "legenda_post.txt").write_text(post, encoding="utf-8")
    print(f"\nConcluído: {pasta / 'final.mp4'}")
    print(f"Legenda: {pasta / 'legenda_post.txt'}")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError) as erro:
        print(f"\nERRO: {erro}", file=sys.stderr)
        raise SystemExit(1)
