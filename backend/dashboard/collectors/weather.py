"""Weather from Open-Meteo (free, no key). Values are range-checked before they are shown."""
from __future__ import annotations

import json

from ..config import WIND_UNITS, section_hash
from ..httpclient import FetchError, Http

WMO = {0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog", 48: "Freezing fog",
       51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle", 56: "Freezing drizzle", 57: "Freezing drizzle",
       61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
       71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Light showers", 81: "Showers",
       82: "Heavy showers", 85: "Snow showers", 86: "Heavy snow showers", 95: "Thunderstorm",
       96: "Thunderstorm, hail", 99: "Thunderstorm, heavy hail"}


def _num(v, lo: float, hi: float) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if lo <= v <= hi else None


# Plausible ranges, checked in the unit the values arrive in.
_WIND_MAX = {"kmh": 400.0, "mph": 250.0, "ms": 112.0, "kn": 220.0}


def _temp_range(unit: str, lo_c: float, hi_c: float) -> tuple[float, float]:
    return (lo_c * 9 / 5 + 32, hi_c * 9 / 5 + 32) if unit == "fahrenheit" else (lo_c, hi_c)


def parse_weather(raw: dict, label: str, temperature_unit: str = "celsius", wind_unit: str = "kmh") -> dict:
    cur, daily = raw.get("current"), raw.get("daily")
    if not isinstance(cur, dict) or not isinstance(daily, dict):
        raise FetchError("weather response missing current/daily")
    t_lo, t_hi = _temp_range(temperature_unit, -60, 60)
    f_lo, f_hi = _temp_range(temperature_unit, -80, 70)
    w_max = _WIND_MAX.get(wind_unit, 400.0)
    temp = _num(cur.get("temperature_2m"), t_lo, t_hi)
    if temp is None:
        raise FetchError("weather temperature out of range")
    days = []
    times = daily.get("time", [])
    for i, day in enumerate(times[:5]):
        def g(k):
            arr = daily.get(k, [])
            return arr[i] if i < len(arr) else None
        days.append({
            "date": str(day)[:10],
            "summary": WMO.get(int(g("weather_code")), "Unknown") if isinstance(g("weather_code"), (int, float)) else None,
            "max": _num(g("temperature_2m_max"), t_lo, t_hi),
            "min": _num(g("temperature_2m_min"), t_lo, t_hi),
            "rain_pct": _num(g("precipitation_probability_max"), 0, 100),
            "wind_max": _num(g("wind_speed_10m_max"), 0, w_max),
            "sunrise": str(g("sunrise"))[:16] if g("sunrise") else None,
            "sunset": str(g("sunset"))[:16] if g("sunset") else None,
        })
    code = cur.get("weather_code")
    return {
        "label": label,
        "observed": str(cur.get("time"))[:16],
        "temp": temp,
        "feels": _num(cur.get("apparent_temperature"), f_lo, f_hi),
        "summary": WMO.get(int(code), "Unknown") if isinstance(code, (int, float)) else None,
        "wind": _num(cur.get("wind_speed_10m"), 0, w_max),
        "gust": _num(cur.get("wind_gusts_10m"), 0, w_max * 1.2),
        "units": {"temperature": "°F" if temperature_unit == "fahrenheit" else "°C", "wind": WIND_UNITS.get(wind_unit, wind_unit)},
        "is_day": bool(cur.get("is_day")),
        "days": days,
        "attribution": "Open-Meteo.com",
    }


class WeatherCollector:
    name = "weather"
    interval = 1800.0

    def __init__(self, cfg, http: Http):
        w = cfg.sources.get("weather", {})
        if "latitude" not in w or "longitude" not in w:
            raise ValueError("sources.toml [weather] needs latitude and longitude")
        self.lat, self.lon = float(w["latitude"]), float(w["longitude"])
        self.label = str(w.get("label", ""))
        self.tz = cfg.timezone
        self.temperature_unit, self.wind_unit = cfg.temperature_unit, cfg.wind_unit
        self.http = http
        self.config_hash = section_hash(cfg, "weather")

    async def fetch(self) -> dict:
        body = await self.http.get("https://api.open-meteo.com/v1/forecast", params={
            "latitude": self.lat, "longitude": self.lon, "timezone": self.tz, "forecast_days": 5,
            "wind_speed_unit": self.wind_unit, "temperature_unit": self.temperature_unit,
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,wind_gusts_10m,is_day",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
                     "wind_speed_10m_max,sunrise,sunset",
        })
        try:
            raw = json.loads(body)
        except ValueError:
            raise FetchError("weather response is not JSON") from None
        return parse_weather(raw, self.label, self.temperature_unit, self.wind_unit)
