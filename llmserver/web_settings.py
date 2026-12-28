"""The settings of the server's own web index: "web_index" in config.json, the same on Settings > Tools and web search."""
import re
from typing import Optional

from . import web_topics, web_wikipedia
from .web_crawler import SPEEDS
from .web_index import WebIndex, address

MOST_SITES = 500
DEFAULTS = {
    "wide": False,          # read the wider web, starting with the most visited websites
    "sites": [],            # [{"url", "size"}]: websites to read deeply
    "topics": [],           # ready lists of such websites, by their names in web_topics.TOPICS
    "wikipedia": [],        # languages of Wikipedia to have here, as in its addresses: "vi", "en", "simple"
    "backup": True,         # ask Brave or DuckDuckGo when the index finds too little
    "languages": [],        # of the wider web, as "vi" and "en"; empty: all
    "max_gb": 5,
    "speed": "normal",
    "contact": "",          # an e-mail or web address that visited websites see
    "paused": False,        # answers go on, visits stop
}


def clean(settings: Optional[dict]) -> dict:
    """All settings, checked. Raises ValueError with what to correct."""
    given = settings or {}
    if not isinstance(given, dict) or given.keys() - DEFAULTS.keys():
        raise ValueError(f"The web index has the settings {', '.join(DEFAULTS)}")
    out = {**DEFAULTS, **given}
    for name in ("wide", "backup", "paused"):
        if type(out[name]) is not bool:
            raise ValueError(f"{name} must be true or false")
    if out["speed"] not in SPEEDS:
        raise ValueError("The speed is slow, normal or fast")
    if type(out["max_gb"]) not in (int, float) or not 1 <= out["max_gb"] <= 2000:
        raise ValueError("The disk space must be between 1 and 2000 GB")
    languages = out["languages"]
    if not isinstance(languages, list) or len(languages) > 20 or not all(isinstance(x, str) and re.fullmatch(r"[A-Za-z]{2,3}", x) for x in languages):
        raise ValueError("Give languages by their two letters, such as vi and en")
    out["languages"] = list(dict.fromkeys(x.lower() for x in languages))
    if not isinstance(out["topics"], list) or not all(isinstance(x, str) and x in web_topics.TOPICS for x in out["topics"]):
        raise ValueError(f"The topics are {' and '.join(web_topics.TOPICS)}")
    out["topics"] = list(dict.fromkeys(out["topics"]))
    if not isinstance(out["wikipedia"], list) or len(out["wikipedia"]) > 10:
        raise ValueError("Give at most 10 languages of Wikipedia")
    out["wikipedia"] = list(dict.fromkeys(web_wikipedia.language(x) for x in out["wikipedia"]))
    contact = str(out["contact"] or "").strip()
    if contact and not re.fullmatch(r"https?://[^\s;()]{4,150}|[^\s;()@]{1,60}@[^\s;()@]{3,90}", contact):
        raise ValueError("The contact is an e-mail address, or a web address that starts with https://")
    out["contact"] = contact
    if not isinstance(out["sites"], list) or len(out["sites"]) > MOST_SITES:
        raise ValueError(f"Give at most {MOST_SITES} websites")
    sites = {}
    for site in out["sites"]:
        site = {"url": site} if isinstance(site, str) else site
        if not isinstance(site, dict) or (size := site.get("size") or "medium") not in ("small", "medium", "large"):
            raise ValueError("A website has an address and a size: small, medium or large")
        sites[address(site.get("url"))] = size
    out["sites"] = [{"url": url, "size": size} for url, size in sites.items()]
    return out


def apply(index: WebIndex, settings: dict):
    """Tells the crawler, which reads them from the index within seconds."""
    index.set_options(**{k: settings[k] for k in ("contact", "paused", "max_gb", "speed", "languages")})
    # A website that an admin chose keeps the size that was chosen, also when a topic has it.
    index.set_sites([*web_topics.websites(settings["topics"]), *settings["sites"]], settings["wide"], settings["wikipedia"])
