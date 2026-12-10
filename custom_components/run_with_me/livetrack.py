"""Reading a Garmin LiveTrack session directly.

Two halves, both free of Home Assistant plumbing so they can be tested on their
own:

* finding the session in the invitation email Garmin sends when a run starts,
* and reading the session's track points off Garmin's LiveTrack endpoints.

LiveTrack has no public API. The endpoints below are the ones the web viewer
itself calls, and they are not a contract: they can change without notice, they
sit behind Cloudflare, and they want a CSRF token lifted from the viewer's HTML.
Everything here therefore treats a failure as normal and reports it rather than
retrying hard.

On the email side, note what is *not* trusted. Anyone who can post to the
watched mailbox controls the body this code reads, so the session id and token
are taken from a pattern that only admits word characters and the request URL
is then rebuilt from a constant host. No part of a URL found in an email is
ever fetched as-is.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import html
import logging
import re
from typing import Any
import unicodedata

from aiohttp import ClientError, ClientSession
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

LIVETRACK_HOST = "livetrack.garmin.com"
BASE_URL = f"https://{LIVETRACK_HOST}"
VIEWER_URL = f"{BASE_URL}/"
SESSION_URL = f"{BASE_URL}/api/v2/sessions/{{session_id}}"
TRACK_POINTS_URL = f"{BASE_URL}/api/sessions/{{session_id}}/track-points/common"

# Hardcoded while this is a test. Garmin's subject line is
# "Watch <name>'s LiveTrack".
WATCHED_RUNNER = "Michael"

# How old an invitation may be and still be acted on. Garmin sends it when the
# activity starts, so anything older is a previous run or a replayed message.
MAX_INVITE_AGE = timedelta(minutes=5)

# Only word characters, deliberately: these two values are interpolated into a
# URL, and the pattern is what stops an email dictating where we connect.
LIVETRACK_URL_PATTERN = re.compile(
    r"livetrack\.garmin\.com/session/([A-Za-z0-9_-]{6,80})/token/([A-Za-z0-9_-]{4,80})",
    re.IGNORECASE,
)

CSRF_PATTERN = re.compile(r'name="csrf-token"[^>]*content="([0-9a-fA-F-]+)"')

REQUEST_TIMEOUT = 20
DEFAULT_POLL_INTERVAL = 6.0
MIN_POLL_INTERVAL = 3.0
MAX_POLL_INTERVAL = 60.0

# Generic, and carrying nothing about the user: Cloudflare rejects requests with
# no user agent at all.
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko)"
    " Chrome/125.0 Safari/537.36"
)

EVENT_TYPE_END = "END"


# ------------------------------------------------------------------ the email


def _normalise(text: str) -> str:
    """Reduce text to lowercase words, so punctuation cannot break a match."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(re.findall(r"[a-z0-9]+", stripped.lower()))


def subject_matches(subject: str, runner: str = WATCHED_RUNNER) -> bool:
    """Whether an email subject is a LiveTrack invitation for ``runner``.

    Matched on words rather than the exact string. The possessive apostrophe
    arrives as a straight or a curly quote, sometimes with a space in front of
    it, depending on locale
    and sending client, and the subject may be MIME-encoded and re-wrapped on
    the way, so punctuation is not something to depend on.
    """
    if not subject:
        return False
    words = _normalise(subject)
    runner_words = _normalise(runner)
    return (
        "livetrack" in words
        and "watch" in words
        and bool(runner_words)
        and runner_words in words
    )


def extract_session(body: str) -> tuple[str, str] | None:
    """Pull ``(session_id, token)`` out of an email body, if it is in there."""
    if not body:
        return None
    # Quoted-printable soft breaks split the link mid-URL, and HTML bodies
    # arrive with the query escaped.
    cleaned = re.sub(r"=\r?\n", "", body)
    cleaned = html.unescape(cleaned)
    match = LIVETRACK_URL_PATTERN.search(cleaned)
    if match is None:
        return None
    return match.group(1), match.group(2)


def invite_is_recent(sent_at: Any, *, now: datetime | None = None) -> bool:
    """Whether an invitation is new enough to act on.

    An unreadable or missing date counts as recent: the mailbox is watched for
    live invitations, and refusing one over a date header would be worse than
    acting on a stale one, which the session's own state then rejects anyway.
    """
    if sent_at is None:
        return True
    if isinstance(sent_at, str):
        parsed = dt_util.parse_datetime(sent_at)
        if parsed is None:
            return True
        sent_at = parsed
    if not isinstance(sent_at, datetime):
        return True

    moment = now or dt_util.utcnow()
    sent_utc = dt_util.as_utc(sent_at)
    # Tolerated in both directions: a sending clock can run ahead of ours.
    return abs(moment - sent_utc) <= MAX_INVITE_AGE


# ------------------------------------------------------------------ the points


@dataclass(slots=True)
class LiveTrackPoint:
    """One track point, as LiveTrack reports it."""

    timestamp: datetime | None = None
    latitude: float | None = None
    longitude: float | None = None
    altitude: float | None = None
    speed: float | None = None
    """Metres per second."""
    heart_rate: int | None = None
    cadence: int | None = None
    power: int | None = None
    distance_m: float | None = None
    duration_s: float | None = None
    activity_type: str | None = None
    is_end: bool = False
    raw_time: str | None = None
    """The point's ``dateTime`` verbatim, which is what the API pages on."""

    @property
    def has_position(self) -> bool:
        """Whether this point can be used as a position sample."""
        return self.latitude is not None and self.longitude is not None


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> int | None:
    number = _as_float(value)
    return int(number) if number is not None else None


def parse_track_point(raw: dict[str, Any]) -> LiveTrackPoint:
    """Read one track point from the API's JSON.

    Field names are LiveTrack's own. Unknown or missing ones are left as None
    rather than guessed at, so a shape change degrades instead of breaking.
    """
    position = raw.get("position") or {}
    event_types = raw.get("eventTypes") or []
    raw_time = raw.get("dateTime")
    timestamp = (
        dt_util.parse_datetime(str(raw_time)) if raw_time is not None else None
    )

    return LiveTrackPoint(
        timestamp=dt_util.as_utc(timestamp) if timestamp else None,
        latitude=_as_float(position.get("lat")),
        longitude=_as_float(position.get("lon")),
        altitude=_as_float(raw.get("altitude")),
        speed=_as_float(raw.get("speed")),
        heart_rate=_as_int(raw.get("heartRateBeatsPerMin")),
        cadence=_as_int(raw.get("cadenceCyclesPerMin")),
        power=_as_int(raw.get("powerWatts")),
        distance_m=_as_float(raw.get("totalDistanceMeters")),
        duration_s=_as_float(raw.get("totalDurationSecs")),
        activity_type=(str(raw["activityType"]).lower() or None)
        if raw.get("activityType")
        else None,
        is_end=any(str(kind).upper() == EVENT_TYPE_END for kind in event_types),
        raw_time=str(raw_time) if raw_time is not None else None,
    )


@dataclass(slots=True)
class LiveTrackSession:
    """The bits of the session metadata that drive the poll loop."""

    session_name: str | None = None
    display_name: str | None = None
    activity_type: str | None = None
    viewable: bool = True
    ended: bool = False
    poll_interval: float = DEFAULT_POLL_INTERVAL


def parse_session(raw: dict[str, Any]) -> LiveTrackSession:
    """Read session metadata, clamping the server's suggested poll interval."""
    frequency = _as_float(raw.get("postTrackPointFrequency"))
    interval = frequency if frequency and frequency > 0 else DEFAULT_POLL_INTERVAL

    viewable = raw.get("viewable")
    return LiveTrackSession(
        session_name=raw.get("sessionName"),
        display_name=raw.get("userDisplayName"),
        activity_type=(
            str(raw["activityType"]).lower() if raw.get("activityType") else None
        ),
        viewable=True if viewable is None else bool(viewable),
        # A session that reports an end time is over. Absent means in progress.
        ended=bool(raw.get("end")),
        poll_interval=min(max(interval, MIN_POLL_INTERVAL), MAX_POLL_INTERVAL),
    )


def paging_begin(raw_time: str | None) -> str | None:
    """Turn a point's timestamp into the next poll's ``begin`` parameter.

    The API treats ``begin`` as inclusive, so asking from the last point's own
    timestamp returns that point again on every poll. Garmin's own viewer nudges
    the millisecond, and so does this.
    """
    if not raw_time:
        return None
    return raw_time.replace(".000Z", ".001Z")


class LiveTrackError(Exception):
    """A LiveTrack request could not be completed."""


class LiveTrackClient:
    """Minimal client for the endpoints the LiveTrack web viewer uses."""

    def __init__(self, session: ClientSession) -> None:
        """Wrap an aiohttp session, which also carries the cookies."""
        self._http = session
        self._csrf: str | None = None

    async def _async_csrf(self, *, refresh: bool = False) -> str | None:
        """Fetch the viewer's CSRF token, which the API checks against a cookie."""
        if self._csrf is not None and not refresh:
            return self._csrf
        try:
            async with self._http.get(
                VIEWER_URL,
                headers={"user-agent": USER_AGENT},
                timeout=REQUEST_TIMEOUT,
            ) as response:
                body = await response.text()
        except (ClientError, TimeoutError) as err:
            raise LiveTrackError(f"could not reach LiveTrack: {err}") from err

        match = CSRF_PATTERN.search(body)
        self._csrf = match.group(1) if match else None
        if self._csrf is None:
            _LOGGER.debug("No CSRF token in the LiveTrack viewer page")
        return self._csrf

    def _headers(self, csrf: str | None) -> dict[str, str]:
        headers = {
            "accept": "application/json",
            "accept-encoding": "identity",
            "referer": VIEWER_URL,
            "user-agent": USER_AGENT,
        }
        if csrf:
            headers["livetrack-csrf-token"] = csrf
        return headers

    async def _async_get_json(self, url: str, params: dict[str, str]) -> Any:
        """GET JSON, refreshing the CSRF token once if it is rejected."""
        for attempt in (0, 1):
            csrf = await self._async_csrf(refresh=attempt == 1)
            try:
                async with self._http.get(
                    url,
                    params=params,
                    headers=self._headers(csrf),
                    timeout=REQUEST_TIMEOUT,
                ) as response:
                    if response.status in (401, 403) and attempt == 0:
                        _LOGGER.debug(
                            "LiveTrack returned %s; refreshing the CSRF token",
                            response.status,
                        )
                        continue
                    if response.status == 404:
                        raise LiveTrackError("session not found or expired")
                    if response.status != 200:
                        raise LiveTrackError(f"HTTP {response.status}")
                    return await response.json(content_type=None)
            except (ClientError, TimeoutError) as err:
                raise LiveTrackError(str(err)) from err
        raise LiveTrackError("rejected even after refreshing the CSRF token")

    async def async_session(self, session_id: str, token: str) -> LiveTrackSession:
        """Read the session's metadata."""
        raw = await self._async_get_json(
            SESSION_URL.format(session_id=session_id), {"token": token}
        )
        if not isinstance(raw, dict):
            raise LiveTrackError("unexpected session payload")
        return parse_session(raw)

    async def async_track_points(
        self, session_id: str, token: str, begin: str | None = None
    ) -> list[LiveTrackPoint]:
        """Read track points, optionally only those after ``begin``."""
        params = {"token": token}
        if (nudged := paging_begin(begin)) is not None:
            params["begin"] = nudged

        raw = await self._async_get_json(
            TRACK_POINTS_URL.format(session_id=session_id), params
        )
        if isinstance(raw, dict):
            points = raw.get("trackPoints") or []
        elif isinstance(raw, list):
            points = raw
        else:
            raise LiveTrackError("unexpected track point payload")
        return [parse_track_point(item) for item in points if isinstance(item, dict)]
