import base64
import binascii
import json
import os
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from critic import (
    ALLOWED_MIME_TYPES,
    MAX_IMAGE_BYTES,
    SLOT_LABELS,
    build_prompt,
    detect_mime_type,
    slot_title,
)

# A função tem maxDuration=60 s na Vercel; paramos de tentar antes disso.
BUDGET_SECONDS = float(os.environ.get("TIME_BUDGET", "54"))
MAX_BODY_BYTES = 4_200_000  # abaixo do limite de 4.5 MB da Vercel Serverless
RETRYABLE = {429, 500, 502, 503, 504}

DEFAULT_GEMINI_MODELS = "gemini-3.8-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite"


class LLMUnavailable(Exception):
    def __init__(self, message, codes):
        super().__init__(message)
        self.codes = codes


class ValidationError(Exception):
    pass


# ------------------------------------------------------------------ validação
def parse_images(raw_images):
    if not isinstance(raw_images, list) or not (1 <= len(raw_images) <= 2):
        raise ValidationError("Envie 1 ou 2 prints (Top Artistas e/ou Top Álbuns).")

    parsed = []
    for idx, item in enumerate(raw_images):
        if not isinstance(item, dict):
            raise ValidationError("Formato de imagem inválido.")
        raw_b64 = str(item.get("data") or "").strip()
        if not raw_b64:
            raise ValidationError("Uma das imagens está vazia.")
        if "," in raw_b64 and raw_b64.startswith("data:"):
            raw_b64 = raw_b64.split(",", 1)[1].strip()
        try:
            raw_bytes = base64.b64decode(raw_b64, validate=True)
        except (binascii.Error, ValueError):
            raise ValidationError("Não foi possível ler os dados de uma das imagens.")

        if not raw_bytes:
            raise ValidationError("Uma das imagens está vazia.")
        if len(raw_bytes) > MAX_IMAGE_BYTES:
            raise ValidationError("Imagem grande demais (máximo de 2,5 MB por print).")

        mime = detect_mime_type(raw_bytes)
        if mime not in ALLOWED_MIME_TYPES:
            raise ValidationError("Formato de imagem não suportado. Use JPG, PNG ou WebP.")

        label = str(item.get("label") or "").strip()
        if label not in SLOT_LABELS:
            label = "top_artists" if idx == 0 else "top_albums"

        parsed.append({
            "label": label,
            "mime_type": mime,
            "data": base64.b64encode(raw_bytes).decode("ascii"),
        })
    return parsed


# ------------------------------------------------------------------ provedores
def _post_json(url, headers, payload, timeout):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", **headers},
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def gemini_text(system_prompt, user_prompt, images, model, api_key, timeout):
    """Interactions API multimodal (texto + imagens em base64)."""
    input_items = [{"type": "text", "text": user_prompt}]
    for img in images:
        input_items.append({"type": "text", "text": f"[Imagem: {slot_title(img['label'])}]"})
        input_items.append({
            "type": "image",
            "data": img["data"],
            "mime_type": img["mime_type"],
        })

    result = _post_json(
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        {"x-goog-api-key": api_key},
        {
            "model": model,
            "system_instruction": system_prompt,
            "input": input_items,
            "generation_config": {"temperature": 0.75, "max_output_tokens": 2800},
            "store": False,
        },
        timeout,
    )
    parts = []
    for step in result.get("steps", []):
        if step.get("type") == "model_output":
            for item in step.get("content", []):
                if item.get("type") == "text" and item.get("text"):
                    parts.append(item["text"])
    if not parts:
        for item in result.get("outputs", []):
            if item.get("type") == "text" and item.get("text"):
                parts.append(item["text"])
    return "\n".join(parts).strip()


def openai_compat_text(system_prompt, user_prompt, images, base_url, api_key, model, timeout):
    """Provedor reserva com API estilo OpenAI multimodal (OpenRouter, etc.)."""
    user_content = [{"type": "text", "text": user_prompt}]
    for img in images:
        user_content.append({"type": "text", "text": f"[Imagem: {slot_title(img['label'])}]"})
        user_content.append({
            "type": "image_url",
            "image_url": {"url": f"data:{img['mime_type']};base64,{img['data']}"},
        })

    result = _post_json(
        base_url.rstrip("/") + "/chat/completions",
        {"Authorization": "Bearer " + api_key},
        {
            "model": model,
            "temperature": 0.8,
            "max_tokens": 2800,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        },
        timeout,
    )
    return (result.get("choices", [{}])[0].get("message", {}).get("content") or "").strip()


def build_attempts(system_prompt, user_prompt, images):
    attempts = []
    gkey = os.environ.get("GEMINI_API_KEY", "").strip()
    models = os.environ.get("GEMINI_MODELS") or os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODELS
    if gkey:
        for m in [x.strip() for x in models.split(",") if x.strip()]:
            attempts.append((
                "gemini:" + m,
                lambda t, m=m: gemini_text(system_prompt, user_prompt, images, m, gkey, t),
            ))

    fb_url = os.environ.get("FALLBACK_BASE_URL", "").strip()
    fb_key = os.environ.get("FALLBACK_API_KEY", "").strip()
    fb_model = os.environ.get("FALLBACK_MODEL", "").strip()
    if fb_url and fb_key and fb_model:
        attempts.append((
            "fallback:" + fb_model,
            lambda t: openai_compat_text(system_prompt, user_prompt, images, fb_url, fb_key, fb_model, t),
        ))
    return attempts


def generate(system_prompt, user_prompt, images, deadline):
    """Tenta cada modelo em ordem; 2 tentativas por modelo em erros temporários."""
    attempts = build_attempts(system_prompt, user_prompt, images)
    if not attempts:
        raise LLMUnavailable("Nenhum provedor de IA configurado (defina GEMINI_API_KEY na Vercel).", set())

    codes = set()
    for label, call in attempts:
        for attempt in range(2):
            remaining = deadline - time.time()
            if remaining < 6:
                raise LLMUnavailable("Tempo esgotado antes de algum modelo responder.", codes)
            try:
                text = call(min(30.0, remaining - 2))
                if text:
                    return text, label
                break  # resposta vazia: próximo modelo
            except urllib.error.HTTPError as exc:
                codes.add(exc.code)
                if exc.code in RETRYABLE and attempt == 0:
                    time.sleep(min(1.5, max(0.0, deadline - time.time() - 8)))
                    continue
                break  # 400/403/404 ou tentativas esgotadas: próximo modelo
            except (urllib.error.URLError, OSError, ValueError):
                codes.add(0)  # timeout/conexão/JSON inválido
                break
    raise LLMUnavailable("Todos os modelos falharam.", codes)


def friendly_llm_error(codes):
    if codes and codes <= {401, 403}:
        return "O Gemini recusou a chave. Confira GEMINI_API_KEY nas variáveis da Vercel."
    if 429 in codes and not (codes & {500, 502, 503, 504}):
        return "A cota gratuita da IA acabou por agora. Tente de novo mais tarde."
    return "Os modelos de IA estão sobrecarregados neste momento (isso costuma passar em minutos)."


# ---------------------------------------------------------------------- handler
class handler(BaseHTTPRequestHandler):
    def _send(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        started = time.time()
        if self.path != "/api/review":
            return self._send(404, {"error": "Rota não encontrada."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return self._send(400, {"error": "Requisição vazia."})
            if length > MAX_BODY_BYTES:
                return self._send(413, {"error": "Imagens grandes demais. Envie prints menores."})
            body = json.loads(self.rfile.read(length) or b"{}")

            name = " ".join(str(body.get("name", "")).split())[:60]
            lang = " ".join(str(body.get("language", "Português do Brasil")).split())[:30] or "Português do Brasil"
            images = parse_images(body.get("images"))

            system_prompt, user_prompt = build_prompt(images, lang, name)

            try:
                review, used = generate(system_prompt, user_prompt, images, started + BUDGET_SECONDS)
            except LLMUnavailable as exc:
                return self._send(503, {
                    "error": friendly_llm_error(exc.codes) if exc.codes else str(exc),
                    "prompt": "### INSTRUÇÕES\n\n" + system_prompt + "\n\n### PEDIDO (anexe os prints junto)\n\n" + user_prompt,
                })

            return self._send(200, {
                "name": name,
                "review": review,
                "model": used,
                "images_count": len(images),
            })
        except ValidationError as exc:
            return self._send(400, {"error": str(exc)})
        except json.JSONDecodeError:
            return self._send(400, {"error": "JSON inválido na requisição."})
        except Exception as exc:
            return self._send(500, {"error": "Falha ao gerar a review: " + str(exc)[:400]})

    def do_GET(self):
        if self.path == "/api/health":
            return self._send(200, {"ok": True, "service": "Teo Vinil"})
        return self._send(404, {"error": "Rota não encontrada."})
