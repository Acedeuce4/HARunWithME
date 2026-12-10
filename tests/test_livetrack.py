"""Tests for reading a Garmin LiveTrack session directly."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.run_with_me.livetrack import (
    DEFAULT_POLL_INTERVAL,
    MAX_POLL_INTERVAL,
    MIN_POLL_INTERVAL,
    extract_session,
    invite_is_recent,
    paging_begin,
    parse_session,
    parse_track_point,
    subject_matches,
)

NOW = datetime(2026, 1, 1, 8, 0, 0, tzinfo=UTC)

# Spelled out rather than written literally: the point of the test is that this
# specific character is what mail clients put in the subject.
CURLY = chr(0x2019)

SESSION_ID = "a1b2c3d4e5f6"
TOKEN = "Zy9XwV8u"
LINK = f"https://livetrack.garmin.com/session/{SESSION_ID}/token/{TOKEN}"


# ------------------------------------------------------------------ the subject


@pytest.mark.parametrize(
    "subject",
    [
        "Watch Michael's LiveTrack",
        f"Watch Michael{CURLY}s LiveTrack",  # the curly apostrophe mail sends
        "Watch Michael 's LiveTrack",  # some clients insert a space
        "watch michael's livetrack",
        "Fwd: Watch Michael's LiveTrack",
        "Watch Michael's LiveTrack session",
    ],
)
def test_the_invitation_subject_is_recognised(subject: str) -> None:
    """The apostrophe and the casing are not something to depend on."""
    assert subject_matches(subject, "Michael")


@pytest.mark.parametrize(
    "subject",
    [
        "",
        "Your Garmin Connect weekly summary",
        "Watch Sofie's LiveTrack",  # somebody else
        "Michael shared an activity",  # no LiveTrack
        "LiveTrack is now available",  # no runner
    ],
)
def test_other_mail_is_ignored(subject: str) -> None:
    """Only an invitation for this runner counts."""
    assert not subject_matches(subject, "Michael")


def test_accented_names_match_their_plain_spelling() -> None:
    """Names are compared with accents folded, both ways."""
    assert subject_matches("Watch Michaël's LiveTrack", "Michael")
    assert subject_matches("Watch Michael's LiveTrack", "Michaël")


# --------------------------------------------------------------------- the link


def test_the_session_link_is_found_in_a_plain_body() -> None:
    """The ordinary case: the link sits in the text."""
    body = f"Michael started a run.\n\nFollow along: {LINK}\n\nGarmin"
    assert extract_session(body) == (SESSION_ID, TOKEN)


def test_a_link_split_by_quoted_printable_is_rejoined() -> None:
    """Mail transport wraps long URLs with soft line breaks mid-token."""
    body = (
        "Follow along: https://livetrack.garmin.com/session/a1b2c=\r\n"
        "3d4e5f6/token/Zy9=\r\nXwV8u\r\n"
    )
    assert extract_session(body) == (SESSION_ID, TOKEN)


def test_a_link_in_an_html_body_is_found() -> None:
    """HTML bodies arrive escaped and wrapped in markup."""
    body = f'<p>Follow along: <a href="{LINK}">LiveTrack</a></p>'
    assert extract_session(body) == (SESSION_ID, TOKEN)


@pytest.mark.parametrize(
    "body",
    [
        "",
        "No link here at all.",
        "https://livetrack.garmin.com/session/short/token/x",  # too short
        # The host is what an attacker would want to change, and the pattern
        # is what stops them: anything but Garmin's host simply does not match.
        f"https://evil.example.com/session/{SESSION_ID}/token/{TOKEN}",
        f"https://livetrack.garmin.com.evil.example.com/session/{SESSION_ID}/token/{TOKEN}",
    ],
)
def test_bodies_without_a_usable_garmin_link_yield_nothing(body: str) -> None:
    """An email cannot point this at anything but Garmin's own host."""
    assert extract_session(body) is None


def test_the_session_id_and_token_are_word_characters_only() -> None:
    """Both go into a URL, so the pattern is the thing keeping them clean."""
    body = (
        "https://livetrack.garmin.com/session/abc123def456/token/"
        "tok_en-99?extra=../../etc/passwd"
    )
    found = extract_session(body)
    assert found == ("abc123def456", "tok_en-99")


# ------------------------------------------------------------------- recency


def test_a_fresh_invitation_is_acted_on() -> None:
    """Garmin sends it at the start of the activity."""
    assert invite_is_recent(NOW - timedelta(minutes=2), now=NOW)


def test_a_stale_invitation_is_ignored() -> None:
    """An old message is a previous run, or a replay."""
    assert not invite_is_recent(NOW - timedelta(minutes=30), now=NOW)


def test_a_clock_running_ahead_is_tolerated() -> None:
    """A sender's clock can be a little in the future."""
    assert invite_is_recent(NOW + timedelta(minutes=2), now=NOW)
    assert not invite_is_recent(NOW + timedelta(minutes=30), now=NOW)


@pytest.mark.parametrize("value", [None, "not a date", 12345])
def test_an_unreadable_date_counts_as_recent(value: object) -> None:
    """Refusing over a date header would be worse than acting on a stale one."""
    assert invite_is_recent(value, now=NOW)


def test_an_iso_string_date_is_parsed() -> None:
    """The imap event's date can arrive as a string."""
    assert invite_is_recent("2026-01-01T07:58:00+00:00", now=NOW)
    assert not invite_is_recent("2026-01-01T07:00:00+00:00", now=NOW)


# -------------------------------------------------------------- track points


def test_a_full_track_point_is_parsed() -> None:
    """Every field LiveTrack reports is carried across."""
    point = parse_track_point(
        {
            "dateTime": "2026-01-01T08:05:00.000Z",
            "position": {"lat": 50.8503, "lon": 4.3517},
            "altitude": 42.5,
            "speed": 3.2,
            "heartRateBeatsPerMin": 158,
            "cadenceCyclesPerMin": 86,
            "powerWatts": 290,
            "totalDistanceMeters": 5212.0,
            "totalDurationSecs": 1620.0,
            "activityType": "RUNNING",
            "eventTypes": [],
            "pointStatus": "ACTIVE",
        }
    )

    assert point.has_position
    assert point.latitude == pytest.approx(50.8503)
    assert point.longitude == pytest.approx(4.3517)
    assert point.altitude == pytest.approx(42.5)
    assert point.speed == pytest.approx(3.2)
    assert point.heart_rate == 158
    assert point.cadence == 86
    assert point.power == 290
    assert point.distance_m == pytest.approx(5212.0)
    assert point.duration_s == pytest.approx(1620.0)
    assert point.activity_type == "running"
    assert point.is_end is False
    assert point.raw_time == "2026-01-01T08:05:00.000Z"
    assert point.timestamp == datetime(2026, 1, 1, 8, 5, 0, tzinfo=UTC)


def test_the_end_marker_is_recognised() -> None:
    """The last point of a session carries END in eventTypes."""
    point = parse_track_point(
        {"dateTime": "2026-01-01T08:50:00.000Z", "eventTypes": ["END"]}
    )
    assert point.is_end
    assert not point.has_position


def test_a_sparse_point_degrades_rather_than_raising() -> None:
    """A shape change must not take the run down with it."""
    point = parse_track_point({})
    assert point.timestamp is None
    assert not point.has_position
    assert point.heart_rate is None
    assert point.is_end is False


def test_unparseable_numbers_become_none() -> None:
    """Garmin has been known to send empty strings."""
    point = parse_track_point(
        {
            "position": {"lat": "", "lon": None},
            "heartRateBeatsPerMin": "n/a",
            "totalDistanceMeters": "",
        }
    )
    assert not point.has_position
    assert point.heart_rate is None
    assert point.distance_m is None


# ---------------------------------------------------------------- the session


def test_session_metadata_is_parsed() -> None:
    """The poll interval comes from the server's own posting frequency."""
    info = parse_session(
        {
            "sessionName": "Morning Run",
            "userDisplayName": "Michael",
            "activityType": "RUNNING",
            "postTrackPointFrequency": 10,
            "viewable": True,
        }
    )
    assert info.session_name == "Morning Run"
    assert info.display_name == "Michael"
    assert info.activity_type == "running"
    assert info.poll_interval == 10
    assert info.viewable is True
    assert info.ended is False


def test_a_finished_session_reports_an_end() -> None:
    """An end time means the activity is over."""
    assert parse_session({"end": "2026-01-01T08:50:00.000Z"}).ended


@pytest.mark.parametrize(
    ("frequency", "expected"),
    [
        (None, DEFAULT_POLL_INTERVAL),
        (0, DEFAULT_POLL_INTERVAL),
        (1, MIN_POLL_INTERVAL),
        (600, MAX_POLL_INTERVAL),
        (15, 15),
    ],
)
def test_the_poll_interval_is_clamped(frequency: object, expected: float) -> None:
    """Neither a hammering nor a useless interval, whatever the server says."""
    info = parse_session({"postTrackPointFrequency": frequency})
    assert info.poll_interval == expected


def test_a_session_without_viewable_is_assumed_viewable() -> None:
    """Absent means yes; only an explicit false locks us out."""
    assert parse_session({}).viewable is True
    assert parse_session({"viewable": False}).viewable is False


# --------------------------------------------------------------------- paging


def test_the_paging_timestamp_is_nudged_past_the_last_point() -> None:
    """`begin` is inclusive, so asking from a point's own time repeats it."""
    assert paging_begin("2026-01-01T08:00:06.000Z") == "2026-01-01T08:00:06.001Z"


def test_paging_from_nothing_asks_for_everything() -> None:
    """The first poll of a session has no point to page from."""
    assert paging_begin(None) is None
    assert paging_begin("") is None


def test_a_timestamp_without_whole_milliseconds_is_left_alone() -> None:
    """Only the exact .000Z case needs the nudge; anything else is already past."""
    assert paging_begin("2026-01-01T08:00:06.250Z") == "2026-01-01T08:00:06.250Z"
