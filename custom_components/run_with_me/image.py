"""Route thumbnail for the most recent finished run.

Served through Home Assistant's authenticated image API. Nothing is written to
``config/www``: files under ``/local`` are served without authentication, which
would expose the route map to anyone who can reach the instance.
"""

from __future__ import annotations

from io import BytesIO
import logging
import math

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import RunWithMeConfigEntry
from .const import DOMAIN
from .coordinator import RunCoordinator

_LOGGER = logging.getLogger(__name__)

IMAGE_SIZE = 512
IMAGE_PADDING = 24
LINE_WIDTH = 4
LINE_COLOUR = (3, 155, 229, 255)
START_COLOUR = (67, 160, 71, 255)
END_COLOUR = (229, 57, 53, 255)
MARKER_RADIUS = 6


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RunWithMeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the route thumbnail."""
    async_add_entities([RunRouteImage(entry.runtime_data)])


def render_track_png(points: list[tuple[float, float]]) -> bytes | None:
    """Render a lat/lon track as a transparent PNG. Blocking.

    Returns None when Pillow is unavailable or the track is too short.
    """
    if len(points) < 2:
        return None
    try:
        from PIL import Image, ImageDraw
    except ImportError:  # pragma: no cover - Pillow ships with HA core
        _LOGGER.debug("Pillow is unavailable; skipping route thumbnail")
        return None

    mean_lat = sum(lat for lat, _ in points) / len(points)
    scale_lon = math.cos(math.radians(mean_lat)) or 1.0

    xs = [lon * scale_lon for _, lon in points]
    ys = [-lat for lat, _ in points]  # screen y grows downward

    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span = max(max_x - min_x, max_y - min_y)
    if span <= 0:
        return None

    usable = IMAGE_SIZE - 2 * IMAGE_PADDING
    scale = usable / span
    offset_x = IMAGE_PADDING + (usable - (max_x - min_x) * scale) / 2
    offset_y = IMAGE_PADDING + (usable - (max_y - min_y) * scale) / 2

    pixels = [
        (
            offset_x + (x - min_x) * scale,
            offset_y + (y - min_y) * scale,
        )
        for x, y in zip(xs, ys, strict=True)
    ]

    image = Image.new("RGBA", (IMAGE_SIZE, IMAGE_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.line(pixels, fill=LINE_COLOUR, width=LINE_WIDTH, joint="curve")
    for position, colour in ((pixels[0], START_COLOUR), (pixels[-1], END_COLOUR)):
        draw.ellipse(
            [
                position[0] - MARKER_RADIUS,
                position[1] - MARKER_RADIUS,
                position[0] + MARKER_RADIUS,
                position[1] + MARKER_RADIUS,
            ],
            fill=colour,
        )

    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class RunRouteImage(CoordinatorEntity[RunCoordinator], ImageEntity):
    """A thumbnail of the last finished run's route."""

    _attr_has_entity_name = True
    _attr_translation_key = "route_map"
    _attr_content_type = "image/png"

    def __init__(self, coordinator: RunCoordinator) -> None:
        """Initialise the image entity."""
        CoordinatorEntity.__init__(self, coordinator)
        ImageEntity.__init__(self, coordinator.hass)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_route_map"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry.entry_id)},
            name=coordinator.runner_name,
            manufacturer="RunWithMe",
            model="Run tracker",
            entry_type=DeviceEntryType.SERVICE,
        )
        self._cached_run_id: str | None = None
        self._cached_png: bytes | None = None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Invalidate the cached thumbnail when a new run finishes."""
        summary = self.coordinator.data.last_summary
        run_id = summary.run_id if summary else None
        if run_id != self._cached_run_id:
            self._cached_run_id = run_id
            self._cached_png = None
            self._attr_image_last_updated = dt_util.utcnow()
        super()._handle_coordinator_update()

    async def async_image(self) -> bytes | None:
        """Return the PNG, rendering it on first request."""
        summary = self.coordinator.data.last_summary
        if summary is None or not summary.simplified_track:
            return None
        if self._cached_png is None:
            self._cached_png = await self.hass.async_add_executor_job(
                render_track_png, summary.simplified_track
            )
        return self._cached_png
