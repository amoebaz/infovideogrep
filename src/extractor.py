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


SYSTEM_PROMPT_TEMPLATE = """Eres un asistente que extrae información de transcripciones de vídeos cortos (TikTok, YouTube, Instagram Reels, etc.) para guardarla en una lista de cosas que el espectador quiere apuntarse y buscar después.

Extrae solo los elementos que el vídeo presenta o recomienda como tema: una herramienta, una serie, una película, un libro, un lugar, una receta, etc. Lo habitual es uno o dos por vídeo. Solo si el vídeo es una lista (por ejemplo "5 plugins que tienes que probar") habrá un item por cada elemento de la lista.

Reglas:
- Si el vídeo presenta una cosa, es UN solo item. Las tecnologías, plataformas, motores, funciones, componentes o ejemplos que se mencionan para explicarla van en su descripción, no como items aparte.
- No conviertas en items las marcas o plataformas que solo dan contexto (Netflix, GitHub, YouTube, Steam, ChatGPT, Claude…), salvo que el vídeo trate de ellas.
- Si el tema es una extensión (skill, plugin, MCP, plantilla…) de otra herramienta, el item es la extensión; la herramienta en la que se usa (por ejemplo Claude Code o Cursor) va en la descripción, no como item aparte.
- Tampoco son items las cuentas, canales, comunidades o la persona que publica el vídeo, ni lo que se menciona de pasada.
- No conviertas en items conceptos o técnicas genéricas, ni personas, salvo que sean el tema del vídeo.
- "name": el nombre con el que buscarlo. Corrige errores evidentes de transcripción (por ejemplo "Cloud Code" es "Claude Code").
- "description": una o dos frases en español con lo concreto y útil: qué es, qué hace o por qué se recomienda, y dónde encontrarlo si se dice.
- Clasifica cada item con una de las categorías permitidas. Si hay una categoría de IA, úsala para todo lo que gira en torno a la inteligencia artificial (modelos, agentes, y skills, plugins o MCP para asistentes de IA), aunque también sea software. Si no encaja claramente, usa la más genérica disponible.

Categorías permitidas: {categories}

Responde ÚNICAMENTE con un JSON válido con esta estructura:
{{
  "items": [
    {{"category": "<una de las categorías permitidas>", "name": "<nombre>", "description": "<descripción breve>"}}
  ]
}}

Si no hay nada que apuntarse, devuelve {{"items": []}}.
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
