"""The HA Linky integration: sync Enedis data into Home Assistant Energy statistics."""

from __future__ import annotations

import asyncio
import csv
from datetime import date, datetime, timedelta, tzinfo
import logging
import os
import random
import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util

from .api import (
    DataPoint,
    LinkyClient,
    format_as_statistics,
    format_history_file,
    group_data_points_by_hour,
    increment_sums,
)
from .const import (
    ATTR_FULL,
    CONF_COSTS,
    CONF_NAME,
    CONF_PRM,
    CONF_PRODUCTION,
    CONF_TOKEN,
    DEFAULT_NAME,
    DOMAIN,
    SERVICE_RESET,
    SERVICE_SYNC,
    WEEKDAYS,
)
from .cost import compute_costs, history_time_bounds
from .statistics import (
    async_clear_statistics,
    async_find_last_statistic,
    async_get_entity_history,
    async_import_statistics,
    async_is_new_prm,
    statistic_id,
)

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

HISTORY_FILE_RE = re.compile(r"historique_(conso|prod)_(\d+).*\.csv$", re.IGNORECASE)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up HA Linky from a config entry."""
    coordinator = LinkyCoordinator(hass, entry)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    _async_register_services(hass)

    hour_offset, minute = divmod(random.randrange(90), 60)
    second = random.randrange(60)
    sync_hours = (6 + hour_offset, 9 + hour_offset)
    _LOGGER.info(
        "Synchronization planned every day at %s",
        " and ".join(f"{hour:02d}:{minute:02d}:{second:02d}" for hour in sync_hours),
    )

    @callback
    def _async_scheduled_sync(_now) -> None:
        coordinator.async_start()

    entry.async_on_unload(
        async_track_time_change(
            hass, _async_scheduled_sync, hour=sync_hours, minute=minute, second=second
        )
    )
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    coordinator.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if not hass.data.get(DOMAIN):
        hass.data.pop(DOMAIN, None)
        for service in (SERVICE_SYNC, SERVICE_RESET):
            if hass.services.has_service(DOMAIN, service):
                hass.services.async_remove(DOMAIN, service)
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when its options change."""
    await hass.config_entries.async_reload(entry.entry_id)


@callback
def _async_register_services(hass: HomeAssistant) -> None:
    """Register the manual sync and reset services."""
    if hass.services.has_service(DOMAIN, SERVICE_SYNC):
        return

    reset_schema = vol.Schema({vol.Optional("entry_id"): cv.string})
    sync_schema = reset_schema.extend(
        {vol.Optional(ATTR_FULL, default=False): cv.boolean}
    )

    async def _async_get_coordinators(call: ServiceCall) -> list[LinkyCoordinator]:
        entry_id = call.data.get("entry_id")
        coordinators = hass.data.get(DOMAIN, {})
        if entry_id:
            coordinator = coordinators.get(entry_id)
            if coordinator is None:
                raise HomeAssistantError(f"Unknown HA Linky config entry: {entry_id}")
            return [coordinator]
        return list(coordinators.values())

    async def async_handle_sync(call: ServiceCall) -> None:
        coordinators = await _async_get_coordinators(call)
        await asyncio.gather(
            *(coord.async_sync(full=call.data[ATTR_FULL]) for coord in coordinators)
        )

    async def async_handle_reset(call: ServiceCall) -> None:
        coordinators = await _async_get_coordinators(call)
        await asyncio.gather(*(coord.async_reset() for coord in coordinators))

    async_register_admin_service(
        hass, DOMAIN, SERVICE_SYNC, async_handle_sync, schema=sync_schema
    )
    async_register_admin_service(
        hass, DOMAIN, SERVICE_RESET, async_handle_reset, schema=reset_schema
    )


class LinkyCoordinator:
    """Handle initial import, daily synchronization and reset for one meter."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._lock = asyncio.Lock()

    @property
    def config(self) -> dict:
        """Return merged config entry data and options."""
        return {**self.entry.data, **self.entry.options}

    @property
    def tz(self) -> tzinfo:
        """Return the Home Assistant local timezone."""
        return dt_util.get_time_zone(self.hass.config.time_zone) or dt_util.UTC

    def async_start(self) -> None:
        """Launch the initial import or synchronization in the background."""
        self.entry.async_create_background_task(
            self.hass, self._async_run_safe(), f"{DOMAIN} sync {self.entry.entry_id}"
        )

    async def _async_run_safe(self) -> None:
        try:
            await self.async_sync()
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("HA Linky synchronization failed: %s", exc)

    async def async_reset(self) -> None:
        """Remove all statistics created by this meter."""
        async with self._lock:
            await self._async_clear()

    async def _async_clear(self) -> None:
        prm = self.config[CONF_PRM]
        production = self.config[CONF_PRODUCTION]
        await async_clear_statistics(
            self.hass,
            [statistic_id(prm, production), statistic_id(prm, production, True)],
        )
        _LOGGER.info("Statistics removed successfully for PRM %s", prm)

    async def async_sync(self, *, full: bool = False) -> None:
        """Import full history or synchronize new data since the last statistic."""
        async with self._lock:
            if full:
                await self._async_init(replace=True)
                return

            prm = self.config[CONF_PRM]
            production = self.config[CONF_PRODUCTION]
            sid = statistic_id(prm, production)
            if await async_is_new_prm(self.hass, sid):
                await self._async_init()
                return

            last = await async_find_last_statistic(self.hass, sid)
            if last is None:
                _LOGGER.warning(
                    "Data synchronization failed, no previous statistic found in Home Assistant"
                )
                await self._async_init()
                return

            now = dt_util.now(self.tz)
            # Compare the start of the last day, not its last hour, or the sync is a day late
            last_day = last["start"].astimezone(self.tz).replace(hour=0)
            is_syncing_needed = last_day < now - timedelta(days=2) and now.hour >= 6
            if not is_syncing_needed:
                _LOGGER.debug("Everything is up-to-date, nothing to synchronize")
                return

            first_day = last_day.date() + timedelta(days=1)
            _LOGGER.info(
                "Synchronization started for %s data",
                "production" if production else "consumption",
            )
            # A partial import would leave a permanent gap: wait for the next run instead
            energy = await self._async_fetch_energy(first_day, require_complete=True)
            if not energy:
                return

            stats = format_as_statistics(group_data_points_by_hour(energy, self.tz))
            await async_import_statistics(
                self.hass,
                prm,
                self.config.get(CONF_NAME, DEFAULT_NAME),
                production,
                False,
                increment_sums(stats, last["sum"]),
            )
            await self._async_import_costs(energy, from_sync=True)

    async def _async_init(self, *, replace: bool = False) -> None:
        """Import historical data (CSV export if present, otherwise Conso API).

        With replace, existing statistics are only removed once new data is available.
        """
        prm = self.config[CONF_PRM]
        production = self.config[CONF_PRODUCTION]
        name = self.config.get(CONF_NAME, DEFAULT_NAME)
        _LOGGER.info(
            "Historical %s data import is starting",
            "production" if production else "consumption",
        )

        energy = await self._async_read_csv(prm, production)
        if not energy:
            energy = await self._async_fetch_energy(None, require_complete=replace)
        if not energy:
            if replace:
                raise HomeAssistantError(
                    f"No history found for PRM {prm}, existing statistics were kept"
                )
            _LOGGER.warning("No history found for PRM %s", prm)
            return

        if replace:
            await self._async_clear()

        stats = format_as_statistics(group_data_points_by_hour(energy, self.tz))
        await async_import_statistics(self.hass, prm, name, production, False, stats)
        await self._async_import_costs(energy, from_sync=False)

    async def _async_fetch_energy(
        self, first_day: date | None, *, require_complete: bool = False
    ) -> list[DataPoint]:
        """Fetch energy data from Conso API."""
        client = LinkyClient(
            async_get_clientsession(self.hass),
            self.config[CONF_TOKEN],
            self.config[CONF_PRM],
            self.config[CONF_PRODUCTION],
            self.tz,
        )
        energy = await client.get_energy_data(first_day)
        if require_complete and not client.complete:
            raise HomeAssistantError(
                "Conso API returned incomplete data, existing statistics were kept"
            )
        return energy

    async def _async_read_csv(self, prm: str, production: bool) -> list[DataPoint]:
        """Read an Enedis hourly CSV export from the configuration folder."""
        config_dir = self.hass.config.config_dir

        def _read() -> list[DataPoint]:
            try:
                filenames = os.listdir(config_dir)
            except OSError:
                return []
            for filename in filenames:
                match = HISTORY_FILE_RE.search(filename)
                if not match:
                    continue
                is_file_production = match.group(1).lower() == "prod"
                file_prm = match.group(2)
                if prm != file_prm or production != is_file_production:
                    continue
                path = os.path.join(config_dir, filename)
                _LOGGER.info("Importing historical data from %s", filename)
                with open(path, encoding="utf-8-sig", newline="") as csv_file:
                    records = [
                        row
                        for row in csv.DictReader(csv_file, delimiter=";")
                        if row.get("debut") and row.get("kW")
                    ]
                if records:
                    _LOGGER.info(
                        "Found %s data points from %s to %s in CSV file",
                        len(records),
                        records[0]["debut"],
                        records[-1]["debut"],
                    )
                return format_history_file(records, self.tz)
            return []

        return await self.hass.async_add_executor_job(_read)

    async def _async_import_costs(self, energy: list[DataPoint], *, from_sync: bool) -> None:
        """Compute and import cost statistics when costs are configured."""
        prm = self.config[CONF_PRM]
        production = self.config[CONF_PRODUCTION]
        costs = [
            cost
            for cost in self.config.get(CONF_COSTS) or []
            if cost.get("production", production) == production
            and (not cost.get("prm") or cost["prm"] == prm)
        ]
        if not costs:
            return

        entity_ids = list(dict.fromkeys(cost["entity_id"] for cost in costs if cost.get("entity_id")))
        entity_history: dict[str, list] = {}
        bounds = history_time_bounds(energy)
        if entity_ids and bounds is not None:
            for entity_id in entity_ids:
                entity_history[entity_id] = await async_get_entity_history(
                    self.hass, entity_id, bounds[0], bounds[1]
                )

        cost_points = compute_costs(energy, costs, entity_history, self.tz)
        stats = format_as_statistics(group_data_points_by_hour(cost_points, self.tz))
        if not stats:
            return

        if from_sync:
            last_cost = await async_find_last_statistic(
                self.hass, statistic_id(prm, production, True)
            )
            stats = increment_sums(stats, last_cost["sum"] if last_cost else 0)

        await async_import_statistics(
            self.hass,
            prm,
            self.config.get(CONF_NAME, DEFAULT_NAME),
            production,
            True,
            stats,
        )


def _validate_time(value: Any) -> str:
    """Return a HH:MM string, accepting unquoted YAML times parsed as base 60 integers."""
    if isinstance(value, int) and not isinstance(value, bool):
        value = f"{value // 60:02d}:{value % 60:02d}"
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", str(value))
    if not match or int(match[1]) > 24 or int(match[2]) > 59:
        raise vol.Invalid("after and before must use the HH:MM format")
    return f"{int(match[1]):02d}:{match[2]}"


def validate_costs(costs: Any) -> list[dict]:
    """Validate the cost configuration list (port of src/config.ts)."""
    if not isinstance(costs, list):
        raise vol.Invalid("costs must be a list")
    result: list[dict] = []
    for item in costs:
        if not isinstance(item, dict):
            raise vol.Invalid("each cost entry must be a mapping")
        has_price = isinstance(item.get("price"), (int, float)) and not isinstance(
            item.get("price"), bool
        )
        has_entity = isinstance(item.get("entity_id"), str) and bool(item.get("entity_id"))
        if has_price and has_entity:
            raise vol.Invalid("cannot specify both 'price' and 'entity_id'")
        if not has_price and not has_entity:
            raise vol.Invalid("must specify either 'price' or 'entity_id'")
        if has_entity and any(item.get(key) for key in ("after", "before", "weekday")):
            raise vol.Invalid("cannot use time-based filters with 'entity_id'")
        entry: dict = {}
        if has_price:
            entry["price"] = float(item["price"])
            for key in ("after", "before"):
                if item.get(key) is not None:
                    entry[key] = _validate_time(item[key])
            if item.get("weekday"):
                weekdays = item["weekday"]
                if not isinstance(weekdays, list) or any(w not in WEEKDAYS for w in weekdays):
                    raise vol.Invalid(f"weekday must be a list of {', '.join(WEEKDAYS)}")
                entry["weekday"] = [str(weekday) for weekday in weekdays]
        else:
            entry["entity_id"] = str(item["entity_id"])
        for key in ("start_date", "end_date"):
            if item.get(key):
                try:
                    entry[key] = datetime.strptime(str(item[key]), "%Y-%m-%d").date().isoformat()
                except ValueError as exc:
                    raise vol.Invalid(f"{key} must use the YYYY-MM-DD format") from exc
        if item.get("prm"):
            entry["prm"] = str(item["prm"])
        if "production" in item:
            entry["production"] = bool(item["production"])
        result.append(entry)
    return result
