"""Prayer times, computed locally and offline. Three days are provided so the UI never runs out at midnight."""
from __future__ import annotations

from ..config import section_hash

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ..prayer import Params, times_for

ORDER = ("fajr", "sunrise", "dhuhr", "asr", "maghrib", "isha")


class PrayerCollector:
    name = "prayer"
    interval = 3600.0

    def __init__(self, cfg):
        p = cfg.sources.get("prayer", {})
        if "latitude" not in p or "longitude" not in p:
            raise ValueError("sources.toml [prayer] needs latitude and longitude")
        self.config_hash = section_hash(cfg, "prayer")
        self.params = Params(
            lat=float(p["latitude"]), lon=float(p["longitude"]),
            tz=str(p.get("timezone", cfg.timezone)),
            asr_factor=2 if str(p.get("asr", "standard")).lower() == "hanafi" else 1,
            dhuhr_offset_min=float(p.get("dhuhr_offset_min", 1)),
        )

    async def fetch(self) -> dict:
        tz = ZoneInfo(self.params.tz)
        today = datetime.now(tz).date()
        days = []
        for i in range(3):
            d = today + timedelta(days=i)
            t = times_for(d, self.params)
            if any(t[k] is None for k in ORDER):
                raise ValueError(f"prayer time could not be computed for {d}")
            days.append({"date": d.isoformat(), **{k: int(t[k].timestamp()) for k in ORDER}})
        return {
            "days": days,
            "method": "Moonsighting Committee (seasonal Fajr/Isha), "
                      + ("Hanafi" if self.params.asr_factor == 2 else "standard") + " Asr",
            "note": "Calculated locally. Not a mosque timetable; the mosque's published times take precedence.",
            "dhuhr_offset_min": self.params.dhuhr_offset_min,
        }
