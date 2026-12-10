"""Generate a ready-to-paste dashboard for one runner.

Entity IDs are read from the entity registry rather than guessed from the
runner's name, so the result is correct whatever the runner is called and stays
correct if individual entities are renamed later.
"""

from __future__ import annotations

import logging
from pathlib import Path
import re

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

_LOGGER = logging.getLogger(__name__)

TEMPLATE_FILENAME = "dashboard_template.yaml"
PLACEHOLDER = re.compile(r"<<([a-z0-9_]+)>>")
RUNNER_NAME_KEY = "runner_name"


def entity_id_map(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, str]:
    """Map each entity's key to its current entity ID.

    Keys are the unique-id suffixes the platforms build their entities with,
    for example ``distance`` or ``start_run``.
    """
    registry = er.async_get(hass)
    prefix = f"{entry.entry_id}_"
    mapping: dict[str, str] = {}
    for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if not registry_entry.unique_id.startswith(prefix):
            continue
        key = registry_entry.unique_id.removeprefix(prefix)
        mapping[key] = registry_entry.entity_id
    return mapping


def render_template(
    template: str, mapping: dict[str, str], runner_name: str
) -> tuple[str, list[str]]:
    """Substitute placeholders, returning the YAML and any unresolved keys.

    An unresolved placeholder is left in place and reported rather than
    silently producing a dashboard with a broken card.
    """
    # Strip the template's explanatory header before substituting: it is not
    # useful once the placeholders are gone, and it mentions the placeholder
    # syntax itself, which would otherwise be reported as unresolved.
    lines = template.splitlines()
    while lines and (lines[0].startswith("#") or not lines[0].strip()):
        lines.pop(0)
    body = "\n".join(lines)

    unresolved: list[str] = []

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key == RUNNER_NAME_KEY:
            return runner_name
        entity_id = mapping.get(key)
        if entity_id is None:
            unresolved.append(key)
            return match.group(0)
        return entity_id

    rendered = PLACEHOLDER.sub(replace, body).rstrip() + "\n"
    return rendered, sorted(set(unresolved))


def _read_template() -> str:
    """Read the packaged template. Blocking."""
    return (Path(__file__).parent / TEMPLATE_FILENAME).read_text(encoding="utf-8")


def _write_output(path: Path, content: str) -> None:
    """Write the generated dashboard. Blocking."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


async def async_generate_dashboard(
    hass: HomeAssistant,
    entry: ConfigEntry,
    runner_name: str,
    *,
    path: Path | None = None,
) -> dict[str, object]:
    """Build this runner's dashboard YAML, optionally writing it to a file."""
    template = await hass.async_add_executor_job(_read_template)
    mapping = entity_id_map(hass, entry)
    yaml_text, unresolved = render_template(template, mapping, runner_name)

    if unresolved:
        _LOGGER.warning(
            "Dashboard for %s has unresolved entities: %s."
            " They are probably disabled; enable them or remove those cards",
            runner_name,
            ", ".join(unresolved),
        )

    written: str | None = None
    if path is not None:
        await hass.async_add_executor_job(_write_output, path, yaml_text)
        written = str(path)

    return {
        "runner": runner_name,
        "yaml": yaml_text,
        "entity_count": len(mapping),
        "unresolved": unresolved,
        "written_to": written,
    }
