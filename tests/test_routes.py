"""Tests for GPX parsing, export and route progress."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from custom_components.run_with_me.models import TrackPoint
from custom_components.run_with_me.routes import (
    MAX_GPX_BYTES,
    RouteError,
    RouteProgress,
    elevation_gain,
    import_route_file,
    parse_gpx,
    slugify_name,
    write_run_gpx,
)

from .helpers import (
    START_LAT,
    START_LON,
    metres_to_dlat,
    out_and_back_coords,
    write_gpx,
)

T0 = datetime(2026, 1, 1, 8, 0, 0, tzinfo=UTC)


@pytest.fixture(name="out_and_back")
def out_and_back_fixture(tmp_path: Path) -> Path:
    """A 10 km out-and-back GPX route."""
    path = tmp_path / "out_and_back.gpx"
    write_gpx(path, out_and_back_coords(5000, 25), name="Out and back")
    return path


def test_parse_gpx_reports_expected_length(out_and_back: Path) -> None:
    """A 5 km out and 5 km back route measures 10 km."""
    track = parse_gpx(out_and_back)
    assert track.route.name == "Out and back"
    assert track.route.slug == "out_and_back"
    assert track.length_m == pytest.approx(10_000, rel=0.01)
    assert track.route.point_count == len(track.points)


def test_parse_gpx_rejects_a_single_point(tmp_path: Path) -> None:
    """A route needs at least two points to be useful."""
    path = tmp_path / "one.gpx"
    write_gpx(path, [(START_LAT, START_LON, None)])
    with pytest.raises(RouteError):
        parse_gpx(path)


def test_parse_gpx_rejects_malformed_xml(tmp_path: Path) -> None:
    """Unparseable input raises RouteError rather than leaking the parser's."""
    path = tmp_path / "bad.gpx"
    path.write_text("<gpx><trk><trkseg>", encoding="utf-8")
    with pytest.raises(RouteError):
        parse_gpx(path)


def test_parse_gpx_rejects_oversized_input(tmp_path: Path, monkeypatch) -> None:
    """Untrusted uploads are size-capped before the XML parser sees them."""
    path = tmp_path / "huge.gpx"
    write_gpx(path, out_and_back_coords(200, 25))
    monkeypatch.setattr(
        "custom_components.run_with_me.routes.MAX_GPX_BYTES", 10
    )
    with pytest.raises(RouteError, match="over the"):
        parse_gpx(path)
    assert MAX_GPX_BYTES > 0


def test_progress_is_monotonic_on_an_out_and_back(out_and_back: Path) -> None:
    """Returning along the same line keeps advancing, never rewinds."""
    track = parse_gpx(out_and_back)
    progress = RouteProgress(track)

    previous = 0.0
    # Walk the whole route, including the return leg on identical coordinates.
    for lat, lon, _ in track.points:
        current = progress.update(lat, lon)
        assert current >= previous - 1e-6
        previous = current

    assert progress.distance_along_m == pytest.approx(track.length_m, rel=0.02)
    assert progress.remaining_m == pytest.approx(0, abs=track.length_m * 0.02)
    assert progress.progress_pct == pytest.approx(100, abs=2)


def test_progress_survives_gps_noise(out_and_back: Path) -> None:
    """An off-line fix projects back onto the route without losing progress."""
    track = parse_gpx(out_and_back)
    progress = RouteProgress(track)
    for lat, lon, _ in track.points[:40]:
        progress.update(lat, lon)
    before = progress.distance_along_m

    # 15 m sideways, as a poor fix would be.
    noisy_lon = START_LON + 0.0002
    progress.update(track.points[40][0], noisy_lon)
    assert progress.distance_along_m >= before
    assert progress.off_route_m is not None
    assert progress.off_route_m > 5


def test_progress_reports_remaining_distance(out_and_back: Path) -> None:
    """Halfway along the route leaves half of it remaining."""
    track = parse_gpx(out_and_back)
    progress = RouteProgress(track)
    midpoint = len(track.points) // 2
    for lat, lon, _ in track.points[: midpoint + 1]:
        progress.update(lat, lon)
    assert progress.remaining_m == pytest.approx(track.length_m / 2, rel=0.05)


def test_write_run_gpx_round_trips_with_heart_rate(tmp_path: Path) -> None:
    """An exported run reopens with its timestamps, elevation and heart rate."""
    points = [
        TrackPoint(
            timestamp=T0 + timedelta(seconds=index * 5),
            latitude=START_LAT + metres_to_dlat(index * 15),
            longitude=START_LON,
            altitude=50.0 + index,
            heart_rate=150 + index,
            cadence=170,
        )
        for index in range(20)
    ]
    target = tmp_path / "runs" / "run.gpx"
    write_run_gpx(target, points, name="Test run", started_at=T0)

    assert target.exists()
    contents = target.read_text(encoding="utf-8")
    assert "TrackPointExtension" in contents
    assert ">150<" in contents

    reparsed = parse_gpx(target)
    assert reparsed.route.point_count == len(points)
    assert reparsed.length_m == pytest.approx(19 * 15, rel=0.02)


def test_import_route_file_copies_and_avoids_collisions(tmp_path: Path) -> None:
    """Importing the same route twice keeps both, under distinct slugs."""
    source = tmp_path / "loop.gpx"
    write_gpx(source, out_and_back_coords(1000, 25), name="Morning loop")
    routes_dir = tmp_path / "routes"

    first = import_route_file(source, routes_dir)
    second = import_route_file(source, routes_dir)

    assert first.route.slug == "morning_loop"
    assert second.route.slug == "morning_loop_2"
    assert (routes_dir / "morning_loop.gpx").exists()
    assert (routes_dir / "morning_loop_2.gpx").exists()


def test_import_route_file_rejects_invalid_before_copying(tmp_path: Path) -> None:
    """An unusable GPX never lands in the routes directory."""
    source = tmp_path / "bad.gpx"
    source.write_text("not xml at all", encoding="utf-8")
    routes_dir = tmp_path / "routes"
    with pytest.raises(RouteError):
        import_route_file(source, routes_dir)
    assert not routes_dir.exists() or not list(routes_dir.iterdir())


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Morning Loop", "morning_loop"),
        ("  10k  Race!  ", "10k_race"),
        ("///", "route"),
        ("Café run", "caf_run"),
    ],
)
def test_slugify_name(name: str, expected: str) -> None:
    """Route names become filesystem- and entity-safe slugs."""
    assert slugify_name(name) == expected


def test_elevation_gain_applies_hysteresis() -> None:
    """Only climbs larger than the hysteresis are counted."""
    assert elevation_gain([100, 101, 100, 101, 100], hysteresis=3) == 0.0
    assert elevation_gain([100, 110, 120], hysteresis=3) == pytest.approx(20)
    assert elevation_gain([100, 120, 100, 120], hysteresis=3) == pytest.approx(40)
    assert elevation_gain([None, 100, None, 110], hysteresis=3) == pytest.approx(10)
