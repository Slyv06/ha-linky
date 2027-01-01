"""Tests for the Conso API formatting helpers (ported from src/format.test.ts)."""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from custom_components.ha_linky.api import (
    ConsoApiError,
    DataPoint,
    decode_token_prms,
    extract_linky_points,
    format_as_statistics,
    format_daily_data,
    format_history_file,
    format_load_curve,
    get_error_description,
    group_data_points_by_hour,
    increment_sums,
    parse_interval_minutes,
    validate_token,
)

PARIS = ZoneInfo("Europe/Paris")


def _jwt(payload: str) -> str:
    import base64

    encoded = base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
    return f"hdr.{encoded}.sig"


def test_jwt_prm_validation():
    token = _jwt('{"sub": ["18435095771264", "11111222223333"]}')
    assert decode_token_prms(token) == ["18435095771264", "11111222223333"]
    validate_token(token, "18435095771264")
    with pytest.raises(ValueError, match="PRM"):
        validate_token(token, "99999999999999")
    with pytest.raises(ValueError, match="invalide"):
        validate_token("not-a-jwt", "18435095771264")


@pytest.mark.parametrize(
    ("interval", "expected"),
    [("PT60M", 60), ("PT30M", 30), ("PT20M", 20), ("1H", 60), ("1D", 1440), ("", 1), (None, 1)],
)
def test_parse_interval_minutes(interval, expected):
    assert parse_interval_minutes(interval) == expected


def test_extract_linky_points():
    assert extract_linky_points(None) == []
    assert extract_linky_points([{"v": "1"}]) == [{"v": "1"}]
    assert extract_linky_points({"grandeur": [{"points": [{"v": "1"}]}, {}]}) == [{"v": "1"}]


def test_format_load_curve():
    result = format_load_curve(
        [
            {"d": "2022-07-08T01:00:00+02:00", "v": "10", "p": "PT60M"},
            {"d": "2022-07-08T02:00:00+02:00", "v": "15"},
            {"d": "2022-07-08T03:00:00+02:00", "v": "20", "p": "PT60M"},
            {"d": "2024-01-24T22:20:00+01:00", "v": "100", "p": "PT20M"},
            {"d": "2024-01-24T22:40:00+01:00", "v": "100", "p": "PT20M"},
            {"d": "2024-01-24T23:00:00+01:00", "v": "200", "p": "PT20M"},
            {"d": "2024-01-24T23:30:00+01:00", "v": "500", "p": "PT30M"},
            {"d": "2024-01-25T00:00:00+01:00", "v": "700", "p": "PT30M"},
        ],
        PARIS,
    )
    expected_local = [
        ("2022-07-08T00:00:00+02:00", 10),
        ("2022-07-08T01:59:00+02:00", 15),
        ("2022-07-08T02:00:00+02:00", 20),
        ("2024-01-24T22:00:00+01:00", 100),
        ("2024-01-24T22:20:00+01:00", 100),
        ("2024-01-24T22:40:00+01:00", 200),
        ("2024-01-24T23:00:00+01:00", 500),
        ("2024-01-24T23:30:00+01:00", 700),
    ]
    expected = [
        (datetime.fromisoformat(date).astimezone(timezone.utc).isoformat(), value)
        for date, value in expected_local
    ]
    assert [(p.date.isoformat(), p.value) for p in result] == expected


def test_format_daily_data_and_history_file():
    daily = format_daily_data([{"d": "2023-12-31", "v": "2000"}, {"d": "2024-01-01"}], PARIS)
    assert daily[0].date == datetime(2023, 12, 30, 23, tzinfo=timezone.utc)
    assert daily[0].value == 2000
    assert daily[1].value == 0

    history = format_history_file([{"debut": "2023-12-31 00:00:00", "kW": "1,25"}], PARIS)
    assert history[0].value == 1250
    assert history[0].date == datetime(2023, 12, 30, 23, tzinfo=timezone.utc)


def test_group_by_hour_and_statistics():
    points = [
        DataPoint(datetime(2023, 12, 31, 0, 0, tzinfo=PARIS), 100),
        DataPoint(datetime(2023, 12, 31, 0, 30, tzinfo=PARIS), 300),
        DataPoint(datetime(2023, 12, 31, 1, 0, tzinfo=PARIS), 500),
    ]
    grouped = group_data_points_by_hour(points, PARIS)
    assert [p.date.isoformat() for p in grouped] == [
        "2023-12-30T23:00:00+00:00",
        "2023-12-31T00:00:00+00:00",
    ]
    assert [p.value for p in grouped] == [200, 500]

    stats = format_as_statistics(grouped)
    assert [(s.state, s.sum) for s in stats] == [(200, 200), (500, 700)]
    assert [(s.state, s.sum) for s in increment_sums(stats, 1000)] == [(200, 1200), (500, 1700)]


def test_error_description():
    assert get_error_description(ConsoApiError('{"error_description": "trop tard"}')) == "trop tard"
    assert get_error_description({"error": {"error_description": "no data"}}) == "no data"
    assert get_error_description({"message": "boom"}) == "boom"
    assert get_error_description("plain") == "plain"
