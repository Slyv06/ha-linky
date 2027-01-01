"""Conso API client and data formatting (port of the Node.js linky client)."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
import json
import logging
import math
import re
from typing import Any

import aiohttp

from .const import API_HOST, USER_AGENT

_LOGGER = logging.getLogger(__name__)

DATA_TYPE_DAILY_CONSUMPTION = "consommation_quotidienne"
DATA_TYPE_CONSUMPTION_LOAD_CURVE = "courbe_de_charge_consommation"
DATA_TYPE_DAILY_PRODUCTION = "production_quotidienne"
DATA_TYPE_PRODUCTION_LOAD_CURVE = "courbe_de_charge_production"

HISTORY_LIMIT_ERRORS = (
    "The requested period cannot be anterior to the meter's last activation date",
    "The start date must be greater than the history deadline.",
    "no measure found for this usage point",
)


@dataclass(frozen=True)
class DataPoint:
    """A standardized energy data point (start of interval, value in Wh or EUR)."""

    date: datetime
    value: float


@dataclass(frozen=True)
class StatisticPoint:
    """A data point formatted for Home Assistant statistics."""

    start: datetime
    state: float
    sum: float


class ConsoApiError(Exception):
    """Error returned by Conso API, holding the extracted error description."""

    def __init__(self, response: str) -> None:
        self.response = response
        description = response
        try:
            parsed = json.loads(response)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, dict):
            detail = parsed.get("error_description") or parsed.get("message") or parsed.get("detail")
            if not isinstance(detail, str) and isinstance(parsed.get("error"), dict):
                detail = parsed["error"].get("error_description")
            if isinstance(detail, str):
                description = detail
        super().__init__(description)


def decode_token_prms(token: str) -> list[str]:
    """Decode the JWT payload and return the list of PRMs allowed by the token."""
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("Le token est invalide")
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        decoded = json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Le token est invalide") from exc

    prms = decoded.get("sub") if isinstance(decoded, dict) else None
    if not isinstance(prms, list) or not prms:
        raise ValueError("Le token est invalide")
    return [str(prm) for prm in prms]


def validate_token(token: str, prm: str) -> None:
    """Ensure the token is a valid JWT granting access to the given PRM."""
    prms = decode_token_prms(token)
    if prm and prm not in prms:
        raise ValueError(f"Ce token ne permet pas d'accéder au PRM {prm}")


def parse_linky_date(value: str, tz: tzinfo = timezone.utc) -> datetime:
    """Parse a date returned by Conso API into a UTC-aware datetime."""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return parsed.astimezone(timezone.utc)


def parse_interval_minutes(interval: str | None) -> int:
    """Parse an ISO-8601 or numeric interval into minutes (JS parseIntervalLength)."""
    if not interval:
        return 1
    normalized = interval.upper()
    if "H" in normalized or "M" in normalized or "D" in normalized:
        hours = int(re.search(r"(\d+)H", normalized).group(1)) if re.search(r"(\d+)H", normalized) else 0
        minutes = int(re.search(r"(\d+)M", normalized).group(1)) if re.search(r"(\d+)M", normalized) else 0
        days = int(re.search(r"(\d+)D", normalized).group(1)) if re.search(r"(\d+)D", normalized) else 0
        return days * 24 * 60 + hours * 60 + minutes
    match = re.search(r"(\d+)", normalized)
    return int(match.group(1)) if match else 1


def extract_linky_points(data: Any) -> list[dict[str, Any]]:
    """Extract raw points from a Conso API response."""
    if not data:
        return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("grandeur"), list):
        return [
            point
            for grandeur in data["grandeur"]
            if isinstance(grandeur, dict) and isinstance(grandeur.get("points"), list)
            for point in grandeur["points"]
        ]
    return []


def js_round(value: float) -> float:
    """Round half up, like JavaScript Math.round."""
    return math.floor(value + 0.5)


def format_daily_data(points: list[dict[str, Any]], tz: tzinfo = timezone.utc) -> list[DataPoint]:
    """Format daily data points (Wh)."""
    return [
        DataPoint(parse_linky_date(str(point["d"]), tz), float(point.get("v") or 0))
        for point in points
        if point.get("d")
    ]


def format_load_curve(points: list[dict[str, Any]], tz: tzinfo = timezone.utc) -> list[DataPoint]:
    """Format load curve points by subtracting the interval length from the date."""
    result: list[DataPoint] = []
    for point in points:
        if not point.get("d"):
            continue
        start = parse_linky_date(str(point["d"]), tz) - timedelta(
            minutes=parse_interval_minutes(point.get("p"))
        )
        result.append(DataPoint(start, float(point.get("v") or 0)))
    return result


def format_history_file(records: list[dict[str, str]], tz: tzinfo = timezone.utc) -> list[DataPoint]:
    """Format hourly history CSV rows (kW -> W)."""
    result: list[DataPoint] = []
    for record in records:
        debut = record.get("debut")
        kw = record.get("kW")
        if not debut or kw is None:
            continue
        value = float(kw.replace(",", ".").replace("null", "0")) * 1000
        result.append(DataPoint(parse_linky_date(debut, tz), value))
    return result


def group_data_points_by_hour(
    data: list[DataPoint], tz: tzinfo = timezone.utc
) -> list[DataPoint]:
    """Group points by local hour and average their values, rounded to 2 decimals."""
    groups: dict[datetime, list[float]] = {}
    for point in data:
        hour = (
            point.date.astimezone(tz)
            .replace(minute=0, second=0, microsecond=0)
            .astimezone(timezone.utc)
        )
        groups.setdefault(hour, []).append(point.value)
    return [
        DataPoint(hour, js_round(100 * sum(values) / len(values)) / 100)
        for hour, values in sorted(groups.items())
    ]


def format_as_statistics(data: list[DataPoint]) -> list[StatisticPoint]:
    """Turn data points into cumulative Home Assistant statistics."""
    result: list[StatisticPoint] = []
    total = 0.0
    for point in data:
        total += point.value
        result.append(StatisticPoint(point.date, point.value, total))
    return result


def increment_sums(stats: list[StatisticPoint], value: float) -> list[StatisticPoint]:
    """Offset cumulative sums by a previous total."""
    return [
        StatisticPoint(stat.start, stat.state, stat.sum + value) for stat in stats
    ]


def get_error_description(error: Any) -> str:
    """Extract a human-readable error description from an API error."""
    if isinstance(error, ConsoApiError):
        return str(error)
    if isinstance(error, str):
        return error
    if isinstance(error, dict):
        for key in ("error_description", "message", "detail", "error"):
            value = error.get(key)
            if isinstance(value, str):
                return value
            if isinstance(value, dict):
                nested = value.get("error_description")
                if isinstance(nested, str):
                    return nested
    return ""


class LinkyClient:
    """Async client for https://conso.boris.sh."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        token: str,
        prm: str,
        production: bool,
        tz: tzinfo = timezone.utc,
    ) -> None:
        self.session = session
        self.complete = True
        self.token = token
        self.prm = prm
        self.production = production
        self.tz = tz
        validate_token(token, prm)

    async def _call_api(self, data_type: str, start: date, end: date) -> Any:
        """Call one Conso API endpoint."""
        params = {
            "dateDebut": start.isoformat(),
            "dateFin": end.isoformat(),
            "pointId": self.prm,
        }
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        timeout = aiohttp.ClientTimeout(total=60)
        async with self.session.get(
            f"{API_HOST}/api/{data_type}", params=params, headers=headers, timeout=timeout
        ) as response:
            text = await response.text()
            if response.status >= 400:
                raise ConsoApiError(text)
            return json.loads(text)

    async def get_energy_data(self, first_day: date | None) -> list[DataPoint]:
        """Import recent half-hourly load curve and up to one year of daily data."""
        keyword = "production" if self.production else "consumption"
        today = datetime.now(self.tz).date()
        offset = 0
        limit_reached = False
        windows: list[list[DataPoint]] = []

        def window_bounds(interval: int) -> tuple[date, date, bool]:
            from_date = today - timedelta(days=offset + interval)
            to_date = today - timedelta(days=offset)
            reached = False
            if first_day is not None and from_date <= first_day:
                from_date = first_day
                reached = True
            return from_date, to_date, reached

        from_date, to_date, limit_reached = window_bounds(7)
        try:
            curve = (
                await self._call_api(DATA_TYPE_PRODUCTION_LOAD_CURVE, from_date, to_date)
                if self.production
                else await self._call_api(DATA_TYPE_CONSUMPTION_LOAD_CURVE, from_date, to_date)
            )
            windows.append(format_load_curve(extract_linky_points(curve), self.tz))
            _LOGGER.debug(
                "Successfully retrieved %s load curve from %s to %s",
                keyword,
                from_date,
                to_date,
            )
            offset += 7
        except (aiohttp.ClientError, ConsoApiError, ValueError, TimeoutError) as exc:
            _LOGGER.warning(
                "Cannot fetch %s load curve from %s to %s: %s",
                keyword,
                from_date,
                to_date,
                exc,
            )

        max_loops = 2
        interval = (365 - 7) / max_loops
        for _ in range(max_loops):
            if limit_reached:
                break
            from_date, to_date, limit_reached = window_bounds(int(interval))
            try:
                daily = (
                    await self._call_api(DATA_TYPE_DAILY_PRODUCTION, from_date, to_date)
                    if self.production
                    else await self._call_api(DATA_TYPE_DAILY_CONSUMPTION, from_date, to_date)
                )
                windows.append(format_daily_data(extract_linky_points(daily), self.tz))
                _LOGGER.debug(
                    "Successfully retrieved daily %s data from %s to %s",
                    keyword,
                    from_date,
                    to_date,
                )
                offset += int(interval)
            except (aiohttp.ClientError, ConsoApiError, ValueError, TimeoutError) as exc:
                description = get_error_description(exc)
                if first_day is None and description in HISTORY_LIMIT_ERRORS:
                    _LOGGER.info("All available %s data has been imported", keyword)
                    break
                self.complete = description in HISTORY_LIMIT_ERRORS
                _LOGGER.warning(
                    "Cannot fetch daily %s data from %s to %s: %s",
                    keyword,
                    from_date,
                    to_date,
                    exc,
                )
                break

        data_points = [point for window in reversed(windows) for point in window]
        if not data_points:
            _LOGGER.warning("Data import returned nothing !")
        else:
            _LOGGER.info(
                "Data import returned %s data points from %s to %s",
                len(data_points),
                data_points[0].date.strftime("%d/%m/%Y"),
                data_points[-1].date.strftime("%d/%m/%Y"),
            )
        return data_points
