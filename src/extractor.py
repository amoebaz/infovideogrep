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

La transcripción puede incluir una sección «Texto en pantalla» con lo que aparece escrito en el vídeo: lo que se nombra ahí cuenta igual que lo que se dice.

Extrae TODAS las cosas con nombre propio que alguien podría querer apuntarse: libros, películas, series, música, herramientas, apps, productos, lugares, recetas, etc. Cada una es un item separado: si el vídeo menciona cinco libros, son cinco items. Incluye también las que se citan como comparación o referencia (por ejemplo, en "tiene mucho de Seven y Zodiac", Seven y Zodiac son dos items).

No son items, y van en la descripción del item al que acompañan:
- Las plataformas o servicios que solo hacen de medio: dónde se estrena, se publica, se descarga o se compra algo (Netflix, YouTube, GitHub, Steam, Amazon…), salvo que el vídeo trate de ellos.
- La herramienta en la que funciona una extensión: si el tema es una skill, plugin, MCP o plantilla para Claude Code, Cursor, etc., el item es la extensión.
- Lo que forma parte de un producto o es compatible con él: sus funciones, componentes, motores o plataformas soportadas.
- Las personas (autores, actores, directores, creadores): van en la descripción de su obra, no como items propios, salvo que el vídeo trate de la persona. Excepción: en música, el grupo o artista SÍ es un item (con su canción o disco en la descripción), porque es lo que se busca para escucharlo.
- Las cuentas, canales o comunidades de quien publica el vídeo, y los conceptos genéricos (TDD, inteligencia artificial, thriller…).

Ejemplos:
- "Este pack de 80 skills para Claude Code te hace videojuegos en Godot, Unity o Roblox y te ayuda a publicarlos en Steam" → UN item: el pack de skills. Claude Code, Godot, Unity, Roblox y Steam van en su descripción.
- "Si te gustó Seven, esta te va a encantar: Psycho Killer, de 2026, en Prime Video" → DOS items: Psycho Killer y Seven. Prime Video va en la descripción.
- Si el vídeo cuenta el argumento de una película sin decir el título hasta la última frase ("…películas tan buenas como Susurran tu nombre"), el item es esa película con ese título.

Para cada item:
- "name": el nombre con el que buscarlo. Si el vídeo describe una obra y da su título en algún momento, usa ese título. Corrige errores evidentes de transcripción (por ejemplo "Cloud Code" es "Claude Code").
- "description": una o dos frases en español con lo concreto y útil: qué es, de quién es, por qué se recomienda o en qué contexto se menciona, y dónde encontrarlo si se dice.
- "category": una de las categorías permitidas. Si hay una categoría de IA, úsala para todo lo que gira en torno a la inteligencia artificial (modelos, agentes, y skills, plugins o MCP para asistentes de IA), aunque también sea software. Si no encaja claramente, usa la más genérica disponible.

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
