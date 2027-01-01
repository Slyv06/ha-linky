"""Tests for cost computation (ported from src/cost.test.ts)."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from custom_components.ha_linky import validate_costs
from custom_components.ha_linky.api import DataPoint, format_as_statistics, group_data_points_by_hour
from custom_components.ha_linky.cost import PricePoint, compute_costs, convert_price_unit

PARIS = ZoneInfo("Europe/Paris")


def _points(rows):
    return [DataPoint(datetime.fromisoformat(date), value) for date, value in rows]


def test_cost_start_and_end_dates():
    energy = _points(
        [
            ("2024-01-15T00:00:00+01:00", 1000),
            ("2024-01-16T00:00:00+01:00", 2000),
            ("2024-01-17T00:00:00+01:00", 3000),
            ("2024-01-18T00:00:00+01:00", 4000),
            ("2024-01-19T00:00:00+01:00", 5000),
            ("2024-01-20T00:00:00+01:00", 6000),
        ]
    )
    result = compute_costs(
        energy,
        [
            {"price": 0.1, "end_date": "2024-01-16"},
            {"price": 1, "start_date": "2024-01-17", "end_date": "2024-01-19"},
            {"price": 10, "start_date": "2024-01-19"},
        ],
        tz=PARIS,
    )
    assert [p.value for p in result] == pytest.approx([0.1, 3, 4, 50, 60])
    stats = format_as_statistics(group_data_points_by_hour(result, PARIS))
    assert [s.sum for s in stats] == pytest.approx([0.1, 3.1, 7.1, 57.1, 117.1])


def test_cost_weekdays():
    energy = _points(
        [
            ("2024-01-01T00:00:00+01:00", 1000),
            ("2024-01-02T00:00:00+01:00", 2000),
            ("2024-01-03T00:00:00+01:00", 3000),
            ("2024-01-04T00:00:00+01:00", 4000),
            ("2024-01-05T00:00:00+01:00", 5000),
        ]
    )
    result = compute_costs(
        energy,
        [
            {"price": 2, "weekday": ["mon", "sun"]},
            {"price": 10, "weekday": ["wed", "thu"]},
        ],
        tz=PARIS,
    )
    assert [p.value for p in result] == [2, 30, 40]


def test_cost_hours_and_minutes():
    energy = _points(
        [
            ("2024-01-01T00:00:00+01:00", 500),
            ("2024-01-01T01:00:00+01:00", 1000),
            ("2024-01-01T02:00:00+01:00", 2000),
            ("2024-01-01T03:00:00+01:00", 3000),
            ("2024-01-01T04:00:00+01:00", 4000),
            ("2024-01-01T05:00:00+01:00", 5000),
        ]
    )
    result = compute_costs(
        energy,
        [
            {"price": 0.1, "before": "01:00"},
            {"price": 1, "after": "01:00", "before": "03:00"},
            {"price": 10, "after": "03:00", "before": "04:00"},
            {"price": 100, "after": "05:00"},
        ],
        tz=PARIS,
    )
    assert [p.value for p in result] == pytest.approx([0.05, 1, 2, 30, 500])


def test_cost_from_entity_history():
    history = {
        "sensor.electricity_price": [
            PricePoint(datetime.fromisoformat("2024-01-01T00:00:00+01:00"), 0.1),
            PricePoint(datetime.fromisoformat("2024-01-01T12:00:00+01:00"), 0.2),
            PricePoint(datetime.fromisoformat("2024-01-02T00:00:00+01:00"), 0.15),
        ]
    }
    energy = _points(
        [
            ("2024-01-01T06:00:00+01:00", 1000),
            ("2024-01-01T14:00:00+01:00", 2000),
            ("2024-01-02T06:00:00+01:00", 3000),
        ]
    )
    result = compute_costs(energy, [{"entity_id": "sensor.electricity_price"}], history, PARIS)
    assert [p.value for p in result] == pytest.approx([0.1, 0.4, 0.45])


@pytest.mark.parametrize(
    ("unit", "expected"),
    [("€/kWh", 0.25), (None, 0.25), ("c€/kWh", 0.0025), ("cent/kWh", 0.0025), ("EUR/MWh", 0.00025), ("c€/MWh", 0.0000025)],
)
def test_price_unit_conversion(unit, expected):
    assert convert_price_unit(0.25, unit) == pytest.approx(expected)


def test_validate_costs():
    assert validate_costs([{"price": 0.21, "before": "06:30"}]) == [
        {"price": 0.21, "before": "06:30"}
    ]
    with pytest.raises(Exception):
        validate_costs([{"price": 0.21, "entity_id": "sensor.price"}])
    with pytest.raises(Exception):
        validate_costs([{}])
    with pytest.raises(Exception):
        validate_costs([{"entity_id": "sensor.price", "after": "06:30"}])


def test_validate_cost_times_and_dates():
    assert validate_costs([{"price": 0.2, "after": 1320, "start_date": "2024-01-01"}]) == [
        {"price": 0.2, "after": "22:00", "start_date": "2024-01-01"}
    ]
    for bad in ({"after": "22h"}, {"before": "25:00"}, {"start_date": "01/01/2024"}):
        with pytest.raises(Exception):
            validate_costs([{"price": 0.2, **bad}])
