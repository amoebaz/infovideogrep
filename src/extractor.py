import json
import logging
import re
from openai import OpenAI

logger = logging.getLogger(__name__)


_FENCE_OPEN = re.compile(r"^```[a-zA-Z]*\n?")
_FENCE_CLOSE = re.compile(r"\n?```$")
_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


def _valid_item(item: object) -> bool:
    if not isinstance(item, dict):
        return False
    return all(
        isinstance(item.get(field), str) and item.get(field).strip()
        for field in ("category", "name", "description")
    )


def _parse_items(content: str | None) -> list[dict]:
    """Parse the LLM response into a list of items, tolerating the common
    ways models wrap JSON: markdown code fences and leading/trailing prose.

    Raises ValueError when the response cannot be parsed into a conforming
    ``{"items": [...]}`` object, so callers can retry with another model
    instead of silently treating garbage as "nothing found"."""
    if not content:
        raise ValueError("unparseable LLM response")
    text = content.strip()
    if text.startswith("```"):
        text = _FENCE_CLOSE.sub("", _FENCE_OPEN.sub("", text)).strip()

    parsed = None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        match = _JSON_OBJECT.search(text)
        if match:
            try:
                parsed = json.loads(match.group(0))
            except json.JSONDecodeError:
                parsed = None

    if not isinstance(parsed, dict) or "items" not in parsed:
        raise ValueError("unparseable LLM response")

    items = parsed["items"]
    if not isinstance(items, list):
        raise ValueError("unparseable LLM response")

    valid = [item for item in items if _valid_item(item)]
    if len(valid) < len(items):
        logger.warning(f"Dropped {len(items) - len(valid)} malformed items from LLM response")
    return valid


SYSTEM_PROMPT_TEMPLATE = """Eres un asistente que extrae información relevante de transcripciones de vídeos (TikTok, YouTube, Instagram Reels, etc.).

Extrae los datos concretos mencionados (productos, obras, lugares, recetas, libros, etc.) y clasifícalos usando una de las categorías permitidas. Si un elemento no encaja claramente, usa la categoría más genérica disponible.

Categorías permitidas: {categories}

Responde ÚNICAMENTE con un JSON válido con esta estructura:
{{
  "items": [
    {{"category": "<una de las categorías permitidas>", "name": "<nombre>", "description": "<descripción breve>"}}
  ]
}}

Si no hay datos relevantes, devuelve {{"items": []}}.
No incluyas explicaciones fuera del JSON."""


def build_system_prompt(category_names: list[str]) -> str:
    return SYSTEM_PROMPT_TEMPLATE.format(categories=", ".join(category_names))


def _get_client(llm_config: dict) -> OpenAI:
    return OpenAI(
        base_url=llm_config["base_url"],
        api_key=llm_config.get("api_key") or "not-needed",
        # Sin límite, un modelo colgado retenía cada vídeo ~5 min por intento.
        # Los reintentos ya los hace _extract_with_fallback, modelo a modelo.
        timeout=llm_config.get("timeout", 90),
        max_retries=0,
    )


def extract_data(
    transcription: str,
    llm_config: dict,
    category_names: list[str],
) -> list[dict]:
    client = _get_client(llm_config)
    response = client.chat.completions.create(
        model=llm_config["model"],
        messages=[
            {"role": "system", "content": build_system_prompt(category_names)},
            {"role": "user", "content": transcription},
        ],
        temperature=0.1,
    )
    return _parse_items(response.choices[0].message.content)
