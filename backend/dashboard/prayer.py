"""Offline prayer-time calculation (no network, no data files).

Method: Moonsighting Committee Worldwide style.
  * Sunrise/sunset: sun centre 0.833 deg below the horizon (refraction + solar radius).
  * Fajr/Isha: seasonal twilight adjustment (Shaukat), defined up to latitude 55 (north or south).
  * Asr: standard (shadow = object length) or Hanafi (2x).
  * Dhuhr is solar transit plus `dhuhr_offset_min`.
Solar position follows the NOAA general solar position formulas.
No Hijri date: a tabular calendar was measured to disagree with Umm al-Qura on most days, so it is not shown.

This is a calculation, not a mosque timetable. The UI says so.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

SUN_ALTITUDE_DEG = 0.833


@dataclass(frozen=True)
class Params:
    lat: float
    lon: float
    tz: str
    asr_factor: int = 1          # 1 standard, 2 Hanafi
    dhuhr_offset_min: float = 1.0
    maghrib_offset_min: float = 0.0


def _rad(d: float) -> float:
    return math.radians(d)


def _deg(r: float) -> float:
    return math.degrees(r)


def _julian_day(d: date, hour_utc: float) -> float:
    y, m = d.year, d.month
    if m <= 2:
        y, m = y - 1, m + 12
    a = y // 100
    b = 2 - a + a // 4
    return int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d.day + b - 1524.5 + hour_utc / 24.0


def solar_position(jd: float) -> tuple[float, float]:
    """Return (declination in degrees, equation of time in minutes)."""
    t = (jd - 2451545.0) / 36525.0
    l0 = (280.46646 + t * (36000.76983 + t * 0.0003032)) % 360
    m = 357.52911 + t * (35999.05029 - 0.0001537 * t)
    e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    c = (math.sin(_rad(m)) * (1.914602 - t * (0.004817 + 0.000014 * t))
         + math.sin(_rad(2 * m)) * (0.019993 - 0.000101 * t) + math.sin(_rad(3 * m)) * 0.000289)
    true_long = l0 + c
    omega = 125.04 - 1934.136 * t
    lam = true_long - 0.00569 - 0.00478 * math.sin(_rad(omega))
    eps0 = 23 + (26 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60) / 60
    eps = eps0 + 0.00256 * math.cos(_rad(omega))
    decl = _deg(math.asin(math.sin(_rad(eps)) * math.sin(_rad(lam))))
    y = math.tan(_rad(eps) / 2) ** 2
    eot = 4 * _deg(y * math.sin(2 * _rad(l0)) - 2 * e * math.sin(_rad(m))
                   + 4 * e * y * math.sin(_rad(m)) * math.cos(2 * _rad(l0))
                   - 0.5 * y * y * math.sin(4 * _rad(l0)) - 1.25 * e * e * math.sin(2 * _rad(m)))
    return decl, eot


def _transit_minutes_utc(d: date, lon: float, hour_guess: float = 12.0) -> tuple[float, float]:
    """Solar noon in minutes after 00:00 UTC, and the declination at that moment."""
    minutes = 720 - 4 * lon
    for _ in range(3):
        decl, eot = solar_position(_julian_day(d, minutes / 60))
        minutes = 720 - 4 * lon - eot
    decl, _ = solar_position(_julian_day(d, minutes / 60))
    return minutes, decl


def _hour_angle(lat: float, decl: float, altitude_deg: float) -> float | None:
    """Hour angle in degrees for the sun at `altitude_deg` (negative = below horizon). None if never reached."""
    cos_h = ((math.sin(_rad(altitude_deg)) - math.sin(_rad(lat)) * math.sin(_rad(decl)))
             / (math.cos(_rad(lat)) * math.cos(_rad(decl))))
    if cos_h < -1 or cos_h > 1:
        return None
    return _deg(math.acos(cos_h))


def _event_minutes(d: date, p: Params, altitude_deg: float, afternoon: bool) -> float | None:
    """Minutes after 00:00 UTC at which the sun is at `altitude_deg`, refining the declination at the event time."""
    noon, decl = _transit_minutes_utc(d, p.lon)
    est = noon
    for _ in range(3):
        h = _hour_angle(p.lat, decl, altitude_deg)
        if h is None:
            return None
        est = noon + (4 * h if afternoon else -4 * h)
        decl, _ = solar_position(_julian_day(d, est / 60))
    return est


def _days_since_solstice(day_of_year: int, year: int, lat: float) -> int:
    leap = (year % 4 == 0 and year % 100 != 0) or year % 400 == 0
    days_in_year = 366 if leap else 365
    if lat >= 0:
        n = day_of_year + 10
        return n - days_in_year if n >= days_in_year else n
    n = day_of_year - (173 if leap else 172)
    return n + days_in_year if n < 0 else n


def _seasonal(lat: float, dyy: int, a: float, b: float, c: float, d: float) -> float:
    """Piecewise-linear interpolation through the four seasonal anchors (minutes)."""
    if dyy < 91:
        return a + (b - a) / 91.0 * dyy
    if dyy < 137:
        return b + (c - b) / 46.0 * (dyy - 91)
    if dyy < 183:
        return c + (d - c) / 46.0 * (dyy - 137)
    if dyy < 229:
        return d + (c - d) / 46.0 * (dyy - 183)
    if dyy < 275:
        return c + (b - c) / 46.0 * (dyy - 229)
    return b + (a - b) / 91.0 * (dyy - 275)


def _morning_adjust_min(lat: float, dyy: int) -> float:
    k = abs(lat) / 55.0
    return _seasonal(lat, dyy, 75 + 28.65 * k, 75 + 19.44 * k, 75 + 32.74 * k, 75 + 48.10 * k)


def _evening_adjust_min(lat: float, dyy: int) -> float:
    k = abs(lat) / 55.0
    return _seasonal(lat, dyy, 75 + 25.60 * k, 75 + 2.050 * k, 75 - 9.210 * k, 75 + 6.140 * k)


def _to_dt(d: date, minutes_utc: float | None, tz: ZoneInfo) -> datetime | None:
    if minutes_utc is None:
        return None
    base = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    return (base + timedelta(minutes=minutes_utc)).astimezone(tz)


def times_for(d: date, p: Params) -> dict[str, datetime | None]:
    """Prayer times for local date `d`, as timezone-aware datetimes. A value is None if it cannot be computed."""
    if abs(p.lat) > 55:
        raise ValueError("Seasonal Moonsighting method is only defined up to latitude 55")
    tz = ZoneInfo(p.tz)
    sunrise_m = _event_minutes(d, p, -SUN_ALTITUDE_DEG, afternoon=False)
    sunset_m = _event_minutes(d, p, -SUN_ALTITUDE_DEG, afternoon=True)
    noon_m, decl = _transit_minutes_utc(d, p.lon)
    dyy = _days_since_solstice(d.timetuple().tm_yday, d.year, p.lat)

    fajr_m = sunrise_m - _morning_adjust_min(p.lat, dyy) if sunrise_m is not None else None
    isha_m = sunset_m + _evening_adjust_min(p.lat, dyy) if sunset_m is not None else None

    asr_alt = _deg(math.atan(1.0 / (p.asr_factor + math.tan(_rad(abs(p.lat - decl))))))
    asr_m = _event_minutes(d, p, asr_alt, afternoon=True)

    return {
        "fajr": _to_dt(d, fajr_m, tz),
        "sunrise": _to_dt(d, sunrise_m, tz),
        "dhuhr": _to_dt(d, noon_m + p.dhuhr_offset_min, tz),
        "asr": _to_dt(d, asr_m, tz),
        "maghrib": _to_dt(d, sunset_m + p.maghrib_offset_min if sunset_m is not None else None, tz),
        "isha": _to_dt(d, isha_m, tz),
    }
