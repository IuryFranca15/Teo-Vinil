#!/usr/bin/env python3
"""Teo Vinil — crítico musical a partir de prints (Top Artistas e/ou Top Álbuns).

Lê 1 ou 2 imagens (por exemplo, prints do Last.fm, colagens ou Spotify Wrapped)
e pede ao Google Gemini para escrever uma review falada do gosto musical, no tom
definido em persona.md. Só usa a biblioteca padrão do Python.

Uso:
  export GEMINI_API_KEY=...        # https://aistudio.google.com/apikey (grátis)
  python critic.py --artists top_artists.jpg --albums top_albums.jpg --name Iury
  python critic.py top_artists.jpg top_albums.jpg
  python critic.py top_artists.jpg --dry-run
"""
import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
GEMINI_API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

ALLOWED_MIME_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_IMAGE_BYTES = 2_500_000  # 2.5 MB por imagem
SLOT_LABELS = {
    "top_artists": "Top Artistas",
    "top_albums": "Top Álbuns",
}


# ----------------------------------------------------------------- imagens ---
def detect_mime_type(raw_bytes, filename=""):
    """Identifica o tipo MIME real a partir dos magic bytes (com fallback na extensão)."""
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return "image/webp"

    ext = Path(filename).suffix.lower()
    if ext in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if ext == ".png":
        return "image/png"
    if ext == ".webp":
        return "image/webp"
    return None


def load_image_file(path, label):
    """Carrega uma imagem local e devolve o dicionário pronto para envio multimodal."""
    p = Path(path)
    if not p.is_file():
        raise SystemExit(f"Arquivo não encontrado: {p}")
    raw = p.read_bytes()
    if not raw:
        raise SystemExit(f"Arquivo vazio: {p}")
    if len(raw) > MAX_IMAGE_BYTES:
        raise SystemExit(f"Imagem muito grande ({len(raw) / 1_000_000:.2f} MB; limite 2.5 MB): {p}")
    mime = detect_mime_type(raw, p.name)
    if mime not in ALLOWED_MIME_TYPES:
        raise SystemExit(f"Formato não suportado ({p.name}). Use JPG, PNG ou WebP.")
    return {
        "label": label,
        "mime_type": mime,
        "data": base64.b64encode(raw).decode("ascii"),
        "filename": p.name,
        "size": len(raw),
    }


def slot_title(label):
    return SLOT_LABELS.get(label, "Print musical")


# ------------------------------------------------------------------ prompt ---
def load_examples(max_chars=7000):
    out = []
    for p in sorted((HERE / "examples").glob("*.txt")):
        out.append(p.read_text(encoding="utf-8", errors="replace").strip()[:max_chars])
    return out


def build_prompt(images, lang, name=""):
    persona = (HERE / "persona.md").read_text(encoding="utf-8")
    examples = load_examples()
    system = persona + (
        "\n\n# Regra inviolável de nota e postura\n"
        "Você decide a nota final com base no repertório artístico, na curadoria e nos padrões visíveis nos prints. "
        "NUNCA dê notas decimais (proibido 6.5, 7.2, 7.5, 8.3 etc.): use EXCLUSIVAMENTE um número inteiro "
        "de 0 a 10 com qualificador falado (ex: 'um 4 fraco', 'um 6 decente', 'um 9 forte') ou 'NOT GOOD' "
        "em casos extremos. Evite ficar preso entre 6 e 8 por educação: o tom do texto e a nota final "
        "precisam ser totalmente coerentes."
    )

    if examples:
        refs = "\n\n".join(f"<referencia_{i+1}>\n{e}\n</referencia_{i+1}>" for i, e in enumerate(examples))
        system += (
            "\n\n# Textos de referência (só para ritmo, estrutura e contraste de tom)\n"
            "Estude a cadência e a diferença de temperatura entre o entusiasmo real (notas 9–10) e a demolição ácida "
            "(NOT GOOD). Não copie frases, nomes, bordões ou aberturas, e não mencione que esses textos existem.\n\n"
            + refs
        )

    attached = ", ".join(slot_title(img.get("label", "")) for img in images) or "Print musical"
    clean_name = " ".join(str(name or "").split())[:60]
    name_line = (
        f"Nome/apelido informado pela pessoa: {clean_name}.\n"
        if clean_name
        else "A pessoa não informou nome/apelido (cumprimente de forma natural, sem inventar um nome).\n"
    )

    user = (
        "Escreva a review do gosto musical exibido nas imagens anexadas, como se esse recorte fosse um álbum.\n"
        f"Idioma da resposta: {lang}.\n"
        f"{name_line}"
        f"Prints anexados: {attached}.\n"
        "Leia artistas, álbuns, números de plays e o período diretamente das imagens (nunca invente dados que não estejam visíveis). "
        "Quando houver Top Artistas e Top Álbuns juntos, cruze os dois rankings na sua análise. "
        "Defina a nota final com rigor usando EXCLUSIVAMENTE um número inteiro de 0 a 10 com qualificador falado "
        "ou 'NOT GOOD' — NUNCA use notas decimais. "
        "Não fique em cima do muro entre 6 e 8: se o gosto for fraco ou genérico, seja ácido e dê nota baixa; "
        "se for realmente excepcional, elogie sem medo e dê 9 ou 10."
    )
    return system, user


def call_gemini(system, user, images, model, max_tokens=2800):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise SystemExit("Defina GEMINI_API_KEY (grátis em https://aistudio.google.com/apikey) ou use --dry-run.")
    url = GEMINI_API_URL.format(model=urllib.parse.quote(model, safe=""))

    parts = [{"text": user}]
    for img in images:
        parts.append({"text": f"[Imagem: {slot_title(img.get('label', ''))}]"})
        parts.append({
            "inline_data": {
                "mime_type": img["mime_type"],
                "data": img["data"],
            }
        })

    body = json.dumps({
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": 0.8, "maxOutputTokens": max_tokens},
    }).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"x-goog-api-key": key, "content-type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Erro da API do Gemini ({e.code}): {e.read().decode('utf-8', 'replace')}")
    except urllib.error.URLError as e:
        raise SystemExit(f"Sem conexão com a API do Gemini: {e.reason}")
    candidates = data.get("candidates", [])
    if not candidates:
        return ""
    out_parts = candidates[0].get("content", {}).get("parts", [])
    return "".join(p.get("text", "") for p in out_parts).strip()


# -------------------------------------------------------------------- main ---
def _safe_slug(text):
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", (text or "").strip()).strip("_")
    return slug or "review"


def main():
    ap = argparse.ArgumentParser(description="Teo Vinil — crítico musical a partir de prints.")
    ap.add_argument("images", nargs="*", help="1 ou 2 caminhos de imagem (1ª: Top Artistas, 2ª: Top Álbuns)")
    ap.add_argument("--artists", help="caminho do print de Top Artistas")
    ap.add_argument("--albums", help="caminho do print de Top Álbuns")
    ap.add_argument("--name", default="", help="nome ou apelido opcional para citar na abertura")
    ap.add_argument("--lang", default="Português do Brasil")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--dry-run", action="store_true", help="valida imagens e mostra o prompt sem chamar a IA")
    ap.add_argument("--save-prompt", action="store_true",
                    help="grava o prompt em prompt.txt para colar em qualquer chat junto com os prints")
    ap.add_argument("--out", help="arquivo de saída (padrão: reviews/<nome>_<data>.md)")
    args = ap.parse_args()

    selected = []
    if args.artists:
        selected.append(("top_artists", args.artists))
    if args.albums:
        selected.append(("top_albums", args.albums))

    positional = list(args.images)
    if positional:
        if len(selected) + len(positional) > 2:
            ap.error("informe no máximo 2 imagens (Top Artistas e Top Álbuns)")
        used_labels = {lbl for lbl, _ in selected}
        for path in positional:
            lbl = "top_artists" if "top_artists" not in used_labels else "top_albums"
            used_labels.add(lbl)
            selected.append((lbl, path))

    if not selected:
        ap.error("informe pelo menos 1 print (ex: python critic.py --artists artistas.jpg --albums albuns.jpg)")

    loaded = [load_image_file(path, lbl) for lbl, path in selected]
    system, user = build_prompt(loaded, args.lang, args.name)

    if args.save_prompt:
        out = HERE / "prompt.txt"
        out.write_text(
            "### INSTRUÇÕES (siga como persona e regras)\n\n" + system +
            "\n\n### PEDIDO (anexe os prints junto com este texto)\n\n" + user + "\n",
            encoding="utf-8",
        )
        print(f"Prompt salvo em {out}\nCole o texto em qualquer chat (Gemini, ChatGPT, Claude...) junto com os prints.")
        return

    if args.dry_run:
        print("=== IMAGENS CARREGADAS ===")
        for img in loaded:
            print(f"- {slot_title(img['label'])}: {img['filename']} ({img['mime_type']}, {img['size'] / 1024:.1f} KB)")
        print(f"\n=== PROMPT: system={len(system)} chars, user={len(user)} chars ===")
        print("\n--- USER PROMPT ---\n" + user)
        return

    review = call_gemini(system, user, loaded, args.model)
    print(review)

    out = Path(args.out) if args.out else HERE / "reviews" / f"{_safe_slug(args.name)}_{date.today()}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    header = f"# Review: {args.name}\n\n" if args.name.strip() else "# Review — Teo Vinil\n\n"
    out.write_text(header + review + "\n", encoding="utf-8")
    print(f"\n[salvo em {out}]", file=sys.stderr)


if __name__ == "__main__":
    main()
