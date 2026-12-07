"""Collector registry. Add a module here and list it in config `modules.enabled`."""
from __future__ import annotations

from .aitech import AiTechCollector
from .gsuite import CalendarCollector, GmailCollector, TasksCollector, api_for
from .host import HostCollector
from .news import NewsCollector
from .opportunities import OpportunitiesCollector
from .prayer import PrayerCollector
from .research import ResearchCollector
from .weather import WeatherCollector

FACTORIES = {
    "host": lambda cfg, http: HostCollector(),
    "prayer": lambda cfg, http: PrayerCollector(cfg),
    "weather": lambda cfg, http: WeatherCollector(cfg, http),
    "news": lambda cfg, http: NewsCollector(cfg, http),
    "aitech": lambda cfg, http: AiTechCollector(cfg, http),
    "research": lambda cfg, http: ResearchCollector(cfg, http),
    "opportunities": lambda cfg, http: OpportunitiesCollector(cfg, http),
    "calendar": lambda cfg, http: CalendarCollector(cfg, api_for(cfg)),
    "gmail": lambda cfg, http: GmailCollector(cfg, api_for(cfg)),
    "gtasks": lambda cfg, http: TasksCollector(cfg, api_for(cfg)),
}


def build(enabled: tuple[str, ...], cfg, http) -> list:
    unknown = [m for m in enabled if m not in FACTORIES]
    if unknown:
        raise ValueError(f"unknown module(s) in config: {', '.join(unknown)}")
    return [FACTORIES[m](cfg, http) for m in enabled]
