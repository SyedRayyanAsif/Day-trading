"""Yahoo Finance RSS headlines with plain keyword tags and de duplication. Tags are word matching, not sentiment.
Only headlines not seen before are returned, newest first."""
from __future__ import annotations

import email.utils
import hashlib
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional

from ..errors import DataError
from .config import NewsConfig
from .net import Fetcher
from .store import NewsStore

RSS = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%s&region=US&lang=en-US"


def compile_tags(cfg: NewsConfig) -> Dict[str, "re.Pattern"]:
    tags = cfg.raw["headlines"]["keyword_tags"]
    return {name: re.compile(r"\b(?:%s)\b" % "|".join(re.escape(k) for k in words), re.I)
            for name, words in tags.items() if not name.startswith("_")}


def parse_rss(raw: bytes, symbol: str, tags: Dict[str, "re.Pattern"]) -> List[dict]:
    if b"<!DOCTYPE" in raw[:2000].upper() or b"<!ENTITY" in raw.upper():
        raise DataError("RSS for %s carries a DOCTYPE or entity, refusing to parse it" % symbol)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise DataError("RSS for %s is not valid XML: %s" % (symbol, exc))
    channel = root.find("channel")
    if channel is None:
        raise DataError("RSS for %s has no channel" % symbol)
    items = []
    for it in channel.findall("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        if not title:
            continue
        guid = (it.findtext("guid") or link or title).strip()
        try:
            pub = int(email.utils.parsedate_to_datetime(it.findtext("pubDate") or "").timestamp())
        except (TypeError, ValueError):
            pub = None
        text = title + " " + (it.findtext("description") or "")
        items.append({"uid": hashlib.sha1(guid.encode("utf-8")).hexdigest()[:20], "symbol": symbol, "title": title,
                      "link": link, "published": pub, "tags": [n for n, rx in tags.items() if rx.search(text)]})
    return items


def fetch_new(store: NewsStore, fetcher: Fetcher, cfg: NewsConfig, symbols: List[str], now: int) -> List[dict]:
    """Every symbol is fetched and parsed before anything is stored, so a failure on a later symbol cannot leave
    earlier headlines marked as seen that the user never got to read."""
    tags = compile_tags(cfg)
    items: List[dict] = []
    for sym in symbols:
        items += parse_rss(fetcher.get(RSS % urllib.parse.quote(sym, safe="")), sym, tags)
    return store.add_new_headlines(items, now)               # the store keeps a headline once, whichever symbol listed it
