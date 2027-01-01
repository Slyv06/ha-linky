"""Cost computation (port of src/cost.ts)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
import logging
from typing import Any

from .api import DataPoint, js_round
from .const import WEEKDAYS

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class PricePoint:
    """A price entry from a Home Assistant entity history."""

    timestamp: datetime
    value: float
    unit: str | None = None


def convert_price_unit(price: float, unit: str | None) -> float:
    """Convert a dynamic price to EUR/kWh."""
    if not unit:
        return price
    lower_unit = unit.lower()
    if "cent/mwh" in lower_unit or "c€/mwh" in lower_unit:
        return price / 100000
    if "c€" in lower_unit or "cent" in lower_unit or "¢" in lower_unit:
        return price / 100
    if "eur/mwh" in lower_unit or "€/mwh" in lower_unit:
        return price / 1000
    return price


def find_price_from_entity_history(
    point: DataPoint, entity_id: str, entity_history: dict[str, list[PricePoint]]
) -> float | None:
    """Find the most recent price at or before the data point timestamp."""
    history = entity_history.get(entity_id)
    if not history:
        return None
    last_price: float | None = None
    last_unit: str | None = None
    for entry in history:
        if entry.timestamp > point.date:
            break
        last_price = entry.value
        last_unit = entry.unit
    if last_price is None:
        return None
    return convert_price_unit(last_price, last_unit)


def find_matching_cost_config(
    point: DataPoint,
    configs: list[dict[str, Any]],
    tz: tzinfo,
) -> dict[str, Any] | None:
    """Return the first cost configuration matching the point's timestamp."""
    for config in configs:
        if config.get("price") is None and not config.get("entity_id"):
            continue
        point_local = point.date.astimezone(tz)

        start_date = config.get("start_date")
        if start_date and point_local.date() < _parse_date(start_date):
            continue
        end_date = config.get("end_date")
        if end_date and point_local.date() >= _parse_date(end_date):
            continue

        weekdays = config.get("weekday")
        if weekdays and WEEKDAYS[point_local.weekday()] not in weekdays:
            continue

        after = _parse_hhmm(config.get("after"))
        if after is not None and (point_local.hour, point_local.minute) < after:
            continue
        before = _parse_hhmm(config.get("before"))
        if before is not None and (point_local.hour, point_local.minute) >= before:
            continue

        return config
    return None


def compute_costs(
    energy: list[DataPoint],
    cost_configs: list[dict[str, Any]],
    entity_history: dict[str, list[PricePoint]] | None = None,
    tz: tzinfo = timezone.utc,
) -> list[DataPoint]:
    """Compute cost data points (EUR) from energy data points (Wh)."""
    result: list[DataPoint] = []
    history = entity_history or {}
    for point in energy:
        config = find_matching_cost_config(point, cost_configs, tz)
        if config is None:
            continue
        if config.get("entity_id"):
            price = find_price_from_entity_history(point, config["entity_id"], history)
            if price is None:
                continue
        elif config.get("price") is not None:
            price = float(config["price"])
        else:
            continue
        result.append(DataPoint(point.date, js_round(price * point.value) / 1000))

    if result:
        _LOGGER.info(
            "Successfully computed the cost of %s data points from %s to %s",
            len(result),
            result[0].date.strftime("%d/%m/%Y"),
            result[-1].date.strftime("%d/%m/%Y"),
        )
    else:
        _LOGGER.info(
            "No cost computed for the %s points. No matching cost configuration found (out of %s)",
            len(energy),
            len(cost_configs),
        )
    return result


def _parse_date(value: str) -> Any:
    """Parse a YYYY-MM-DD date string."""
    return datetime.strptime(value[:10], "%Y-%m-%d").date()


def _parse_hhmm(value: str | None) -> tuple[int, int] | None:
    """Parse an HH:MM string into (hour, minute)."""
    if not value:
        return None
    try:
        hour_str, minute_str = value.split(":")
        return int(hour_str), int(minute_str)
    except (ValueError, AttributeError):
        return None


def history_time_bounds(energy: list[DataPoint]) -> tuple[datetime, datetime] | None:
    """Return the time window to query for price entity history."""
    if not energy:
        return None
    return (
        energy[0].date - timedelta(days=1),
        energy[-1].date + timedelta(days=1),
    )
