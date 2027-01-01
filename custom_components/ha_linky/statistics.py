"""Helpers to read and write Home Assistant recorder statistics."""

from __future__ import annotations

import asyncio
from datetime import datetime
import logging
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.history import state_changes_during_period
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    list_statistic_ids,
)
from homeassistant.const import (
    EntityStateAttribute,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .api import StatisticPoint
from .cost import PricePoint

_LOGGER = logging.getLogger(__name__)

CLEAR_TIMEOUT = 300


def statistic_id(prm: str, production: bool, is_cost: bool = False) -> str:
    """Build the statistic ID, compatible with the HA Linky app."""
    prefix = "linky_prod" if production else "linky"
    return f"{prefix}:{prm}{'_cost' if is_cost else ''}"


async def async_import_statistics(
    hass: HomeAssistant,
    prm: str,
    name: str,
    production: bool,
    is_cost: bool,
    stats: list[StatisticPoint],
) -> None:
    """Import hourly statistics into the recorder."""
    if not stats:
        return
    sid = statistic_id(prm, production, is_cost)
    metadata = {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": f"{name} (costs)" if is_cost else name,
        "source": sid.split(":", 1)[0],
        "statistic_id": sid,
        "unit_of_measurement": "€" if is_cost else "Wh",
        "unit_class": None if is_cost else "energy",
    }
    async_add_external_statistics(
        hass,
        metadata,
        [{"start": point.start, "state": point.state, "sum": point.sum} for point in stats],
    )


async def async_is_new_prm(hass: HomeAssistant, sid: str) -> bool:
    """Return True if the statistic ID does not exist yet in the recorder."""
    ids = await get_instance(hass).async_add_executor_job(
        list_statistic_ids, hass, {sid}
    )
    return not any(item.get("statistic_id") == sid for item in ids)


async def async_find_last_statistic(
    hass: HomeAssistant, sid: str
) -> dict[str, Any] | None:
    """Return the last stored statistic (start datetime and cumulative sum)."""
    result = await get_instance(hass).async_add_executor_job(
        get_last_statistics, hass, 1, sid, False, {"sum"}
    )
    rows = result.get(sid) or []
    if not rows:
        return None
    row = rows[-1]
    raw_start = row.get("start")
    if isinstance(raw_start, (int, float)):
        start = dt_util.utc_from_timestamp(float(raw_start))
    elif isinstance(raw_start, datetime):
        start = dt_util.as_utc(raw_start)
    else:
        return None
    return {"start": start, "sum": float(row.get("sum") or 0)}


async def async_clear_statistics(hass: HomeAssistant, statistic_ids: list[str]) -> None:
    """Delete all statistics for the given IDs."""
    done = asyncio.Event()
    get_instance(hass).async_clear_statistics(
        statistic_ids, on_done=lambda: hass.loop.call_soon_threadsafe(done.set)
    )
    async with asyncio.timeout(CLEAR_TIMEOUT):
        await done.wait()


async def async_get_entity_history(
    hass: HomeAssistant,
    entity_id: str,
    start: datetime,
    end: datetime,
) -> list[PricePoint]:
    """Fetch the numeric states of a price entity over a time window."""
    try:
        states = await get_instance(hass).async_add_executor_job(
            state_changes_during_period,
            hass,
            dt_util.as_utc(start),
            dt_util.as_utc(end),
            entity_id,
            True,
        )
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("Failed to fetch history for entity %s: %s", entity_id, exc)
        return []

    entity = hass.states.get(entity_id)
    unit = entity.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) if entity else None

    result: list[PricePoint] = []
    for state in states.get(entity_id.lower(), []):
        if state.state in (None, STATE_UNKNOWN, STATE_UNAVAILABLE):
            continue
        try:
            value = float(state.state)
        except (TypeError, ValueError):
            continue
        timestamp = state.last_changed or state.last_updated
        if timestamp is not None:
            result.append(PricePoint(dt_util.as_utc(timestamp), value, unit))
    result.sort(key=lambda item: item.timestamp)
    return result
