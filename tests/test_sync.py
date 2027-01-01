"""End-to-end tests against a real recorder database and a mocked Conso API."""

import base64
from datetime import date, datetime, timedelta
import json
import re
from zoneinfo import ZoneInfo

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.ha_linky.const import DOMAIN

PARIS = ZoneInfo("Europe/Paris")
PRM = "18435095771264"
SID = f"linky:{PRM}"
COST_SID = f"{SID}_cost"
TOKEN = f"h.{base64.urlsafe_b64encode(json.dumps({'sub': [PRM]}).encode()).decode().rstrip('=')}.s"


class FakeApi:
    """Serve 24 kWh per day: 1000 W half-hourly or 24000 Wh daily."""

    def __init__(self):
        self.calls = []
        self.fail_daily = False

    async def handle(self, method, url, data):
        from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

        kind = url.path.rsplit("/", 1)[1]
        start = date.fromisoformat(url.query["dateDebut"])
        end = date.fromisoformat(url.query["dateFin"])
        assert url.query["pointId"] == PRM
        self.calls.append((kind, start, end))
        if kind.startswith("courbe"):
            first = datetime(start.year, start.month, start.day)
            points = [
                {"d": (first + timedelta(minutes=30 * i)).isoformat(sep=" "), "v": "1000", "p": "PT30M"}
                for i in range(1, (end - start).days * 48 + 1)
            ]
        elif self.fail_daily:
            return AiohttpClientMockResponse(method, url, status=500, text="boom")
        else:
            points = [
                {"d": (start + timedelta(days=i)).isoformat(), "v": "24000"}
                for i in range((end - start).days)
            ]
        return AiohttpClientMockResponse(method, url, json={"grandeur": [{"points": points}]})


@pytest.fixture
async def api(hass, aioclient_mock, freezer):
    await hass.config.async_set_time_zone("Europe/Paris")
    freezer.move_to(datetime(2026, 2, 10, 8, tzinfo=PARIS))
    fake = FakeApi()
    aioclient_mock.get(re.compile(r"https://conso\.boris\.sh/api/.*"), side_effect=fake.handle)
    return fake


async def _setup(hass, **options):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"token": TOKEN, "prm": PRM, "name": "Maison", "production": False},
        options=options,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await _settle(hass)
    return entry


async def _settle(hass):
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)


async def _rows(hass, sid=SID):
    result = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        {sid},
        "hour",
        None,
        {"state", "sum"},
    )
    return result.get(sid, [])


async def test_initial_import_with_costs(hass, api):
    await _setup(hass, costs=[{"price": 0.25}])
    rows = await _rows(hass)
    assert len([c for c in api.calls if c[0] == "courbe_de_charge_consommation"]) == 1
    assert len(rows) == 7 * 24 + 358
    assert rows[-1]["sum"] == pytest.approx(7 * 24 * 1000 + 358 * 24000)
    costs = await _rows(hass, COST_SID)
    assert costs[-1]["sum"] == pytest.approx(rows[-1]["sum"] * 0.25 / 1000)


async def test_daily_sync_continues_the_sum(hass, api, freezer):
    await _setup(hass, costs=[{"price": 0.25}])
    before = (await _rows(hass))[-1]
    api.calls.clear()

    await hass.services.async_call(DOMAIN, "sync", {}, blocking=True)
    assert api.calls == []

    freezer.move_to(datetime(2026, 2, 11, 7, tzinfo=PARIS))
    await hass.services.async_call(DOMAIN, "sync", {}, blocking=True)
    await _settle(hass)
    assert api.calls == [("courbe_de_charge_consommation", date(2026, 2, 10), date(2026, 2, 11))]
    rows = await _rows(hass)
    assert rows[-1]["sum"] == pytest.approx(before["sum"] + 24000)
    assert all(b["sum"] >= a["sum"] for a, b in zip(rows, rows[1:]))
    costs = await _rows(hass, COST_SID)
    assert costs[-1]["sum"] == pytest.approx(rows[-1]["sum"] * 0.25 / 1000)


async def test_full_import_replaces_or_keeps(hass, api, freezer):
    await _setup(hass)
    before = await _rows(hass)
    freezer.move_to(datetime(2026, 3, 10, 8, tzinfo=PARIS))

    api.fail_daily = True
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(DOMAIN, "sync", {"full": True}, blocking=True)
    await _settle(hass)
    assert await _rows(hass) == before

    api.fail_daily = False
    await hass.services.async_call(DOMAIN, "sync", {"full": True}, blocking=True)
    await _settle(hass)
    rows = await _rows(hass)
    assert len(rows) == len(before)
    assert all(b["sum"] > a["sum"] for a, b in zip(rows, rows[1:]))


async def test_reset(hass, api):
    await _setup(hass, costs=[{"price": 0.25}])
    await hass.services.async_call(DOMAIN, "reset", {}, blocking=True)
    await _settle(hass)
    assert await _rows(hass) == []
    assert await _rows(hass, COST_SID) == []


async def test_csv_import(hass, api, tmp_path):
    (tmp_path / f"historique_conso_{PRM}.csv").write_text(
        "debut;kW\n2026-02-01T00:00:00+01:00;1,5\n2026-02-01T00:30:00+01:00;0,5\n", encoding="utf-8-sig"
    )
    hass.config.config_dir = str(tmp_path)
    await _setup(hass)
    rows = await _rows(hass)
    assert api.calls == []
    assert [row["state"] for row in rows] == [1000]


async def test_config_and_options_flow(hass, api):
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    bad = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"token": "nope", "prm": PRM}
    )
    assert bad["errors"] == {"base": "invalid_token"}
    created = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"token": TOKEN, "prm": PRM, "name": "Maison"}
    )
    assert created["type"] == "create_entry"
    await _settle(hass)
    entry = created["result"]

    options = await hass.config_entries.options.async_init(entry.entry_id)
    done = await hass.config_entries.options.async_configure(
        options["flow_id"],
        {"name": "Maison", "token": TOKEN, "costs": "- price: 0.2\n  after: 22:00\n  weekday: [mon, tue]\n"},
    )
    assert done["type"] == "create_entry"
    await _settle(hass)
    expected = [{"price": 0.2, "after": "22:00", "weekday": ["mon", "tue"]}]
    assert entry.options["costs"] == expected

    # The YAML shown in the form must survive being saved unchanged
    options = await hass.config_entries.options.async_init(entry.entry_id)
    defaults = options["data_schema"]({"token": TOKEN})
    again = await hass.config_entries.options.async_configure(options["flow_id"], defaults)
    assert again["data"]["costs"] == expected
    await _settle(hass)
