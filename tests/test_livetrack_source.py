"""End-to-end tests for the built-in LiveTrack source.

The HTTP client is replaced; everything from the IMAP event to the finished run
is the real code path.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.util import dt as dt_util

from custom_components.run_with_me.const import (
    CONF_LIVETRACK_AUTO_START,
    CONF_LIVETRACK_ENABLED,
    RunStatus,
)
from custom_components.run_with_me.livetrack import LiveTrackSession, parse_track_point

from .helpers import START_LAT, START_LON, metres_to_dlat
from .test_coordinator import build_entry, setup_entry

SESSION_ID = "a1b2c3d4e5f6"
TOKEN = "Zy9XwV8u"
SUBJECT = "Watch Michael's LiveTrack"
BODY = (
    "Michael started a run.\n\nFollow along: "
    f"https://livetrack.garmin.com/session/{SESSION_ID}/token/{TOKEN}\n"
)


def _point(
    index: int, *, offset_m: float, end: bool = False, hr: int = 150
) -> dict[str, Any]:
    """One LiveTrack track point, as the API would send it."""
    moment = datetime(2026, 1, 1, 8, 0, 0, tzinfo=UTC) + timedelta(seconds=index * 6)
    return {
        "dateTime": moment.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "position": {"lat": START_LAT + metres_to_dlat(offset_m), "lon": START_LON},
        "altitude": 40.0,
        "speed": 3.3,
        "heartRateBeatsPerMin": hr,
        "cadenceCyclesPerMin": 86,
        "powerWatts": 280,
        "totalDistanceMeters": offset_m,
        "totalDurationSecs": index * 6,
        "activityType": "RUNNING",
        "eventTypes": ["END"] if end else [],
    }


class FakeClient:
    """Serves prepared batches of track points, then parks.

    Parking matters: the poll loop's sleep is patched out, so a fake that kept
    returning empty batches would spin without yielding and the test would
    never get control back. Parking leaves the task waiting, exactly as a real
    session between points would, until the entry is unloaded.
    """

    def __init__(self, batches: list[list[dict[str, Any]]]) -> None:
        """Prepare the batches to serve, oldest first."""
        self.batches = list(batches)
        self.session_calls: list[tuple[str, str]] = []
        self.point_calls: list[str | None] = []
        self.exhausted = asyncio.Event()
        self._park = asyncio.Event()
        self.session = LiveTrackSession(
            activity_type="running", viewable=True, poll_interval=3.0
        )

    def __call__(self, _http: Any) -> FakeClient:
        """Stand in for the constructor the source calls."""
        return self

    async def async_session(self, session_id: str, token: str) -> LiveTrackSession:
        """Record the lookup and return the prepared metadata."""
        self.session_calls.append((session_id, token))
        return self.session

    async def async_track_points(
        self, _session_id: str, _token: str, begin: str | None = None
    ) -> list[Any]:
        """Serve the next batch, then wait rather than spin."""
        self.point_calls.append(begin)
        if not self.batches:
            self.exhausted.set()
            await self._park.wait()
            return []
        return [parse_track_point(raw) for raw in self.batches.pop(0)]


def fire_invite(
    hass: HomeAssistant,
    *,
    subject: str = SUBJECT,
    body: str | None = BODY,
    date: datetime | None = None,
    uid: str = "42",
) -> None:
    """Fire the imap integration's event for an invitation email."""
    data: dict[str, Any] = {
        "entry_id": "imap_entry",
        "server": "imap.example.com",
        "username": "someone@example.com",
        "search": "UnSeen UnDeleted",
        "folder": "INBOX",
        "initial": True,
        "date": date or dt_util.utcnow(),
        "sender": "noreply@garmin.com",
        "subject": subject,
        "uid": uid,
    }
    if body is not None:
        data["text"] = body
    hass.bus.async_fire("imap_content", data)


async def drive(hass: HomeAssistant, rounds: int = 60) -> None:
    """Let the poll loop run; its sleeps are patched out."""
    for _ in range(rounds):
        await hass.async_block_till_done()


async def drive_until(
    hass: HomeAssistant, predicate, rounds: int = 200
) -> None:
    """Pump the event loop until ``predicate`` holds, or give up.

    The poll loop is a background task, which async_block_till_done
    deliberately does not wait for, so progress has to be pumped.
    """
    for _ in range(rounds):
        if predicate():
            return
        await hass.async_block_till_done()


# Patching the source module's `asyncio.sleep` mutates the shared asyncio
# module, so the real one has to be captured first or the replacement calls
# itself.
_REAL_SLEEP = asyncio.sleep


async def _yield_only(_seconds: float) -> None:
    """Replace the poll interval with a bare yield to the event loop."""
    await _REAL_SLEEP(0)


def patched(client: FakeClient):
    """Patch out the network: the fake client, its session, and the sleeps."""
    return (
        patch(
            "custom_components.run_with_me.sources.livetrack.LiveTrackClient", client
        ),
        patch(
            "custom_components.run_with_me.sources.livetrack."
            "async_get_clientsession",
            return_value=None,
        ),
        patch(
            "custom_components.run_with_me.sources.livetrack.asyncio.sleep",
            _yield_only,
        ),
    )


def register_fetch(
    hass: HomeAssistant, body: str | None, calls: list[dict[str, Any]]
) -> None:
    """Stand in for the imap integration's fetch action."""

    async def _fetch(call: ServiceCall) -> dict[str, Any]:
        calls.append(dict(call.data))
        return {"text": body or "", "subject": SUBJECT, "uid": call.data["uid"]}

    hass.services.async_register(
        "imap", "fetch", _fetch, supports_response=SupportsResponse.ONLY
    )


def livetrack_entry(**options):
    """A config entry with the built-in LiveTrack source on."""
    return build_entry(**{CONF_LIVETRACK_ENABLED: True, **options})


async def test_an_invitation_starts_a_run_and_feeds_it(hass: HomeAssistant) -> None:
    """The whole chain: email in, run tracked, run finished on the END point."""
    client = FakeClient(
        [
            [_point(0, offset_m=0), _point(1, offset_m=20)],
            [_point(2, offset_m=40), _point(3, offset_m=60)],
            [_point(4, offset_m=80, end=True)],
        ]
    )

    with contextlib.ExitStack() as stack:
        for cm in patched(client):
            stack.enter_context(cm)

        coordinator = await setup_entry(hass, livetrack_entry())
        assert "livetrack" in coordinator.data.active_sources

        fire_invite(hass)
        await drive_until(
            hass, lambda: coordinator.data.status is RunStatus.FINISHED
        )

    assert client.session_calls == [(SESSION_ID, TOKEN)]
    # The run started on the first batch and finished on the END marker.
    assert coordinator.data.status is RunStatus.FINISHED
    summary = coordinator.data.last_summary
    assert summary is not None
    assert summary.distance_m == pytest.approx(80, rel=0.1)
    # Heart-rate averages are sampled on the run tick, not per point, so that
    # they are time-weighted rather than hostage to the point rate. No tick
    # fires here; the live value is asserted in its own test below.
    assert summary.finished_at is not None


async def test_each_poll_asks_only_for_what_is_new(hass: HomeAssistant) -> None:
    """The last point's own timestamp is what the next poll pages from."""
    client = FakeClient(
        [
            [_point(0, offset_m=0), _point(1, offset_m=20)],
            [_point(2, offset_m=40, end=True)],
        ]
    )

    with contextlib.ExitStack() as stack:
        for cm in patched(client):
            stack.enter_context(cm)

        await setup_entry(hass, livetrack_entry())
        fire_invite(hass)
        await drive_until(hass, lambda: len(client.point_calls) >= 2)

    assert client.point_calls[0] is None
    # Paged from the last point of the previous batch. The inclusive-`begin`
    # nudge itself belongs to the client, and is tested there.
    assert client.point_calls[1] == "2026-01-01T08:00:06.000Z"


async def test_watch_data_reaches_the_entities(hass: HomeAssistant) -> None:
    """Heart rate, cadence and power from the watch show up as our sensors."""
    client = FakeClient([[_point(0, offset_m=0, hr=162)]])

    with contextlib.ExitStack() as stack:
        for cm in patched(client):
            stack.enter_context(cm)

        coordinator = await setup_entry(hass, livetrack_entry())
        fire_invite(hass)
        await drive_until(hass, client.exhausted.is_set)

        assert coordinator.data.status is RunStatus.ACTIVE
        assert coordinator.data.heart_rate == 162
        assert coordinator.data.cadence == 86
        assert coordinator.data.power == 280
        assert hass.states.get("sensor.tester_power").state == "280"
        assert hass.states.get("sensor.tester_heart_rate").state == "162"

        await coordinator.async_stop_run(reason="test")
        await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("subject", "body", "age_minutes"),
    [
        ("Watch Sofie's LiveTrack", BODY, 0),  # another runner
        ("Garmin Connect weekly summary", BODY, 0),  # unrelated mail
        (SUBJECT, "No link in here.", 0),  # nothing to follow
        (SUBJECT, BODY, 45),  # yesterday's invitation
    ],
)
async def test_mail_that_should_be_ignored_is(
    hass: HomeAssistant, subject: str, body: str, age_minutes: int
) -> None:
    """Only a fresh invitation for this runner, carrying a link, is followed."""
    client = FakeClient([[_point(0, offset_m=0)]])
    fetched: list[dict[str, Any]] = []

    with contextlib.ExitStack() as stack:
        for cm in patched(client):
            stack.enter_context(cm)

        coordinator = await setup_entry(hass, livetrack_entry())
        register_fetch(hass, body, fetched)
        fire_invite(
            hass,
            subject=subject,
            body=body,
            date=dt_util.utcnow() - timedelta(minutes=age_minutes),
        )
        await drive(hass, rounds=6)

    assert client.session_calls == []
    assert coordinator.data.status is RunStatus.IDLE


async def test_the_same_message_is_only_followed_once(hass: HomeAssistant) -> None:
    """The imap integration re-fires for the last message; once is enough."""
    client = FakeClient([[_point(0, offset_m=0)], [_point(1, offset_m=20, end=True)]])

    with contextlib.ExitStack() as stack:
        for cm in patched(client):
            stack.enter_context(cm)

        await setup_entry(hass, livetrack_entry())
        fire_invite(hass, uid="42")
        fire_invite(hass, uid="42")
        await drive_until(hass, lambda: not client.batches)

    assert len(client.session_calls) == 1


async def test_the_full_body_is_fetched_when_the_event_is_clipped(
    hass: HomeAssistant,
) -> None:
    """The event's body is capped at 2 kB, and may be absent altogether."""
    client = FakeClient([[_point(0, offset_m=0, end=True)]])
    fetched: list[dict[str, Any]] = []

    with contextlib.ExitStack() as stack:
        for cm in patched(client):
            stack.enter_context(cm)

        await setup_entry(hass, livetrack_entry())
        register_fetch(hass, BODY, fetched)
        # No "text" key at all, which is the imap default.
        fire_invite(hass, body=None)
        await drive_until(hass, lambda: bool(client.session_calls))

    assert fetched == [{"entry": "imap_entry", "uid": "42"}]
    assert client.session_calls == [(SESSION_ID, TOKEN)]


async def test_auto_start_can_be_turned_off(hass: HomeAssistant) -> None:
    """With auto-start off the session is still read, but starts no run."""
    client = FakeClient([[_point(0, offset_m=0)], [_point(1, offset_m=20, end=True)]])

    with contextlib.ExitStack() as stack:
        for cm in patched(client):
            stack.enter_context(cm)

        coordinator = await setup_entry(
            hass, livetrack_entry(**{CONF_LIVETRACK_AUTO_START: False})
        )
        fire_invite(hass)
        await drive_until(hass, lambda: not client.batches)

    assert client.session_calls == [(SESSION_ID, TOKEN)]
    assert coordinator.data.status is RunStatus.IDLE


async def test_a_session_that_is_not_viewable_is_dropped(hass: HomeAssistant) -> None:
    """A passcode-protected session cannot be read; say so and stop."""
    client = FakeClient([[_point(0, offset_m=0)]])
    client.session = LiveTrackSession(viewable=False)

    with contextlib.ExitStack() as stack:
        for cm in patched(client):
            stack.enter_context(cm)

        coordinator = await setup_entry(hass, livetrack_entry())
        fire_invite(hass)
        await drive(hass, rounds=6)

    assert client.point_calls == []
    assert coordinator.data.status is RunStatus.IDLE
