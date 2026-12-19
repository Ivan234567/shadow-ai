"""Simple {parameter} placeholders in structured instructions and goals."""

from __future__ import annotations

import re

PARAM_RE = re.compile(r"\{([a-zA-Zа-яА-ЯёЁ0-9_ -]{1,40})\}")


def extract_params(*texts: str) -> list[str]:
    """Unique placeholder names in first-seen order, respecting case-insensitively."""
    seen: dict[str, int] = {}
    names: list[str] = []
    for text in texts:
        for match in PARAM_RE.findall(text or ""):
            name = match.strip()
            if not name:
                continue
            key = name.lower()
            if key not in seen:
                seen[key] = 0
                names.append(name)
            seen[key] += 1
    return sorted(names, key=lambda item: (-seen[item.lower()], names.index(item)))


def substitute(text: str, values: dict[str, str]) -> str:
    if not text or not values:
        return text or ""
    normalized = {str(key).strip().lower(): value for key, value in values.items()}

    def replace(match: re.Match) -> str:
        key = match.group(1).strip().lower()
        value = normalized.get(key)
        return str(value) if value not in (None, "") else match.group(0)

    return PARAM_RE.sub(replace, text)


def parameter_schema(content: dict) -> list[dict[str, str]]:
    texts = [str(content.get("goal") or "")]
    for step in content.get("steps") or []:
        texts.extend(str(step.get(key) or "") for key in ("title", "instruction", "expected"))
    definitions = {
        str(item.get("name") or "").strip().lower(): item
        for item in (content.get("parameters") or [])
        if isinstance(item, dict)
    }
    defaults = content.get("defaults") or {}
    result = []
    for name in extract_params(*texts):
        definition = definitions.get(name.lower()) or {}
        default = defaults.get(name, definition.get("default", ""))
        result.append({
            "name": name,
            "description": str(definition.get("description") or ""),
            "default": str(default or ""),
        })
    return result


def render_content(content: dict, values: dict[str, str]) -> dict:
    """Return a copy of the structured steps with placeholders substituted."""
    result = dict(content)
    result["goal"] = substitute(str(content.get("goal") or ""), values)
    steps = []
    for step in content.get("steps") or []:
        rendered = dict(step)
        for key in ("title", "instruction", "expected"):
            rendered[key] = substitute(str(step.get(key) or ""), values)
        steps.append(rendered)
    result["steps"] = steps
    result["parameters"] = parameter_schema(content)
    return result
