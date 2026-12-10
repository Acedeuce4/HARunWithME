"""Garmin LiveTrack read directly, with no second integration in between.

The chain is: the watch starts an activity, Garmin emails a LiveTrack
invitation, Home Assistant's ``imap`` integration fires ``imap_content``, this
source recognises the subject, pulls the session out of the body and then polls
the session for track points until it ends.

That makes the watch's start button a run trigger and gives the run the watch's
own heart rate, cadence, power and distance.

What it needs from Home Assistant is the ``imap`` integration pointed at the
mailbox the invitation arrives in. Nothing else: the IMAP credentials stay with
that integration, and the config entry it came from is read off the event, so
there is nothing here to configure per mailbox.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime
import logging
from typing import Any

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from ..livetrack import (
    DEFAULT_POLL_INTERVAL,
    LiveTrackClient,
    LiveTrackError,
    LiveTrackPoint,
    extract_session,
    invite_is_recent,
    subject_matches,
)
from ..models import TrackPoint
from . import RunSource, SourceSink

_LOGGER = logging.getLogger(__name__)

IMAP_EVENT = "imap_content"
IMAP_DOMAIN = "imap"
IMAP_FETCH_SERVICE = "fetch"

# A session that produces nothing for this long has stopped in a way that did
# not reach us as an END marker.
SILENCE_TIMEOUT = 300.0

# How long to keep trying after a request fails before giving the session up.
MAX_CONSECUTIVE_ERRORS = 10


class LiveTrackSource(RunSource):
    """Position and vitals read off a Garmin LiveTrack session."""

    name = "livetrack"

    def __init__(
        self,
        hass: HomeAssistant,
        sink: SourceSink,
        *,
        runner: str,
        auto_start: bool = True,
        auto_stop: bool = True,
    ) -> None:
        """Initialise for one runner's invitations."""
        super().__init__(hass, sink)
        self.runner = runner
        self.auto_start = auto_start
        self.auto_stop = auto_stop

        self._client: LiveTrackClient | None = None
        self._task: asyncio.Task[None] | None = None
        self._session_id: str | None = None
        self._seen_uids: set[str] = set()
        self._last_point_time: str | None = None
        self._receiving = False

    def _get_client(self) -> LiveTrackClient:
        """Build the client on first use.

        Deliberately not in the constructor: this runs during config entry
        setup, and an instance that never sees a LiveTrack session should not
        have caused an HTTP session to be created at all.
        """
        if self._client is None:
            self._client = LiveTrackClient(async_get_clientsession(self.hass))
        return self._client

    # ------------------------------------------------------------------ setup

    async def async_setup(self) -> None:
        """Start watching for invitation emails."""
        if self._unsubscribers:
            return
        self._unsubscribers.append(
            self.hass.bus.async_listen(IMAP_EVENT, self._handle_mail)
        )
        _LOGGER.debug(
            "Watching %s for LiveTrack invitations for %s", IMAP_EVENT, self.runner
        )

    async def async_shutdown(self) -> None:
        """Stop polling and stop listening."""
        await self._async_cancel_task()
        await super().async_shutdown()

    @property
    def available(self) -> bool:
        """Available once listening; the session itself may come and go."""
        return bool(self._unsubscribers)

    @property
    def receiving(self) -> bool:
        """Whether a session is currently being polled."""
        return self._receiving

    # ------------------------------------------------------------------- mail

    @callback
    def _handle_mail(self, event: Event) -> None:
        """Pick LiveTrack invitations out of the mailbox's events."""
        data = event.data
        subject = str(data.get("subject") or "")
        if not subject_matches(subject, self.runner):
            return

        uid = str(data.get("uid") or "")
        if uid and uid in self._seen_uids:
            # The imap integration re-fires for the last message when another
            # one is removed from its search scope.
            return

        if not invite_is_recent(data.get("date")):
            _LOGGER.debug("Ignoring a LiveTrack invitation that is not recent")
            return

        if uid:
            self._seen_uids.add(uid)
        _LOGGER.info("LiveTrack invitation for %s: %s", self.runner, subject)
        self.hass.async_create_task(self._async_follow_invitation(dict(data)))

    async def _async_follow_invitation(self, data: dict[str, Any]) -> None:
        """Find the session in the email and start following it."""
        session = extract_session(str(data.get("text") or ""))
        if session is None:
            # The event's body is clipped to 2 kB by default, and is only
            # included at all if the mailbox is configured to send it, so the
            # full message has to be fetched before giving up.
            body = await self._async_fetch_body(data)
            session = extract_session(body or "")

        if session is None:
            _LOGGER.warning(
                "A LiveTrack invitation for %s had no session link in it."
                " Turn on debug logging for details",
                self.runner,
            )
            return

        session_id, token = session
        await self._async_cancel_task()
        self._session_id = session_id
        self._last_point_time = None
        # A background task, not a tracked one: this runs for the length of the
        # activity, and anything waiting for Home Assistant's tasks to settle
        # would otherwise wait for the whole run.
        self._task = self.hass.async_create_background_task(
            self._async_follow_session(session_id, token),
            name=f"run_with_me livetrack {session_id}",
        )

    async def _async_fetch_body(self, data: dict[str, Any]) -> str | None:
        """Ask the imap integration for the whole message."""
        entry_id = data.get("entry_id")
        uid = data.get("uid")
        if not entry_id or not uid:
            return None
        try:
            response = await self.hass.services.async_call(
                IMAP_DOMAIN,
                IMAP_FETCH_SERVICE,
                {"entry": entry_id, "uid": str(uid)},
                blocking=True,
                return_response=True,
            )
        except Exception as err:
            _LOGGER.warning("Could not fetch the LiveTrack email: %s", err)
            return None
        if isinstance(response, dict):
            return str(response.get("text") or "")
        return None

    # ---------------------------------------------------------------- session

    async def _async_follow_session(self, session_id: str, token: str) -> None:
        """Poll one session until it ends."""
        client = self._get_client()
        interval = DEFAULT_POLL_INTERVAL
        try:
            info = await client.async_session(session_id, token)
            interval = info.poll_interval
            if not info.viewable:
                _LOGGER.warning(
                    "LiveTrack session %s is not viewable (passcode protected?)",
                    session_id,
                )
                return
            _LOGGER.info(
                "Following LiveTrack session %s (%s), polling every %.0fs",
                session_id,
                info.activity_type or "activity",
                interval,
            )
        except LiveTrackError as err:
            _LOGGER.error("Could not open LiveTrack session %s: %s", session_id, err)
            return

        self._receiving = True
        errors = 0
        last_data_at = dt_util.utcnow()
        started = False

        try:
            while True:
                try:
                    points = await client.async_track_points(
                        session_id, token, self._last_point_time
                    )
                    errors = 0
                except LiveTrackError as err:
                    errors += 1
                    _LOGGER.debug(
                        "LiveTrack poll %s failed (%d/%d): %s",
                        session_id,
                        errors,
                        MAX_CONSECUTIVE_ERRORS,
                        err,
                    )
                    if errors >= MAX_CONSECUTIVE_ERRORS:
                        _LOGGER.error(
                            "Giving up on LiveTrack session %s after %d failures:"
                            " %s",
                            session_id,
                            errors,
                            err,
                        )
                        break
                    await asyncio.sleep(interval)
                    continue

                if points:
                    last_data_at = dt_util.utcnow()
                    if not started:
                        started = True
                        await self._async_request_start(session_id)
                    ended = await self._async_consume(points)
                    if ended:
                        _LOGGER.info("LiveTrack session %s ended", session_id)
                        break
                elif (dt_util.utcnow() - last_data_at).total_seconds() > (
                    SILENCE_TIMEOUT
                ):
                    _LOGGER.info(
                        "LiveTrack session %s went quiet for %.0fs; stopping",
                        session_id,
                        SILENCE_TIMEOUT,
                    )
                    break

                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            raise
        finally:
            self._receiving = False
            self._session_id = None

        if started and self.auto_stop:
            await self.sink.async_source_stop_request(self.name)

    async def _async_request_start(self, session_id: str) -> None:
        """Ask for a run, now that the session is actually producing data."""
        if not self.auto_start:
            return
        await self.sink.async_source_start_request(
            self.name, {"reason": "livetrack_session", "session_id": session_id}
        )

    async def _async_consume(self, points: list[LiveTrackPoint]) -> bool:
        """Feed a batch of points to the coordinator. Returns True at the end.

        Every point is forwarded, not just the latest: the run's distance and
        splits are built from the track, so dropping the points in between
        would lose shape on a slow poll or a reconnect.
        """
        ended = False
        for point in points:
            if point.raw_time:
                self._last_point_time = point.raw_time
            if point.is_end:
                ended = True
            if point.has_position:
                self.sink.handle_point(self._to_track_point(point))

        latest = points[-1]
        if (
            latest.heart_rate is not None
            or latest.cadence is not None
            or latest.power is not None
        ):
            self.sink.handle_vitals(
                heart_rate=latest.heart_rate,
                cadence=latest.cadence,
                power=latest.power,
            )
        return ended

    def _to_track_point(self, point: LiveTrackPoint) -> TrackPoint:
        """Convert to the integration's own sample type."""
        return TrackPoint(
            timestamp=point.timestamp or dt_util.utcnow(),
            latitude=float(point.latitude),  # type: ignore[arg-type]
            longitude=float(point.longitude),  # type: ignore[arg-type]
            altitude=point.altitude,
            # The watch's own fix, not a phone's: there is no accuracy figure
            # to report, and leaving it unset keeps the accuracy filter out of
            # the way rather than having it reject every watch point.
            accuracy=None,
            heart_rate=point.heart_rate,
            cadence=point.cadence,
            power=point.power,
            speed=point.speed,
            source_distance=point.distance_m,
            source=self.name,
        )

    async def _async_cancel_task(self) -> None:
        """Stop following the current session, if any."""
        task = self._task
        self._task = None
        if task is None or task.done():
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    # ------------------------------------------------------------ diagnostics

    @property
    def session_id(self) -> str | None:
        """The session being followed, for diagnostics."""
        return self._session_id

    @property
    def last_point_at(self) -> datetime | None:
        """Timestamp of the last point taken, for diagnostics."""
        return dt_util.parse_datetime(self._last_point_time or "")
