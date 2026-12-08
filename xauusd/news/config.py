"""Loader for config/news.json. Shape errors raise ConfigError, so a typo cannot silently weaken a blackout window."""
from __future__ import annotations

import json
from typing import Dict, NamedTuple

from ..errors import ConfigError
from .events import CLASSES


class ClassRule(NamedTuple):
    title: str
    before_min: int
    after_min: int
    required: bool
    status: str


class NewsConfig(NamedTuple):
    raw: dict
    classes: Dict[str, ClassRule]
    max_age_s: int
    manual_max_age_s: int = 0             # age limit for hand entered coverage, 0 means the same limit as fetched data

    def age_limit(self, source: str) -> int:
        """How old a coverage claim from this source may be. Hand entered claims are only as fresh as the day a
        human last checked them, so they get their own (longer) limit and are never refreshed by a refetch."""
        return self.manual_max_age_s if source == "manual" and self.manual_max_age_s > 0 else self.max_age_s

    def value(self, *path):
        node = self.raw
        for p in path:
            node = node[p]
        return node["value"] if isinstance(node, dict) and "value" in node else node

    def tz(self, source: str):
        t = self.raw["source_timezones"][source]
        return t["value"], t["status"]


def load_news_config(path: str) -> NewsConfig:
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ConfigError("cannot read %s: %s" % (path, exc))
    rules: Dict[str, ClassRule] = {}
    try:
        for name, c in raw["classes"].items():
            if name not in CLASSES:
                raise ConfigError("unknown event class %r in %s" % (name, path))
            b, a = c["before_min"], c["after_min"]
            if not (isinstance(b, int) and isinstance(a, int) and b >= 0 and a >= 0) or not isinstance(c["required"], bool):
                raise ConfigError("class %s needs whole minute windows >= 0 and a true/false 'required'" % name)
            rules[name] = ClassRule(c["title"], b, a, c["required"], c["status"])
        missing = [c for c in CLASSES if c not in rules]
        if missing:
            raise ConfigError("classes missing from %s: %s" % (path, ", ".join(missing)))
        hours = raw["calendar_max_age_hours"]["value"]
        raw["source_timezones"]["fed"]["value"], raw["source_timezones"]["bea"]["value"]
    except (KeyError, TypeError) as exc:
        raise ConfigError("%s is missing or malformed near %s" % (path, exc))
    if not isinstance(hours, (int, float)) or hours <= 0:
        raise ConfigError("calendar_max_age_hours must be a positive number")
    manual_s = 0
    if "manual_calendar_max_age_days" in raw:
        days = raw["manual_calendar_max_age_days"].get("value") if isinstance(raw["manual_calendar_max_age_days"], dict) else None
        if not isinstance(days, (int, float)) or isinstance(days, bool) or days <= 0:
            raise ConfigError("manual_calendar_max_age_days needs a positive number as its value")
        manual_s = int(days * 86400)
    return NewsConfig(raw, rules, int(hours * 3600), manual_s)
