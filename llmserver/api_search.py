"""The admin's side of the server's own web index: what is in it, and which websites it visits."""
import threading
import time

from fastapi import HTTPException, Request

from . import state as shared
from . import web_settings, web_topics
from .accounts import read_json, update_json
from .web_index import SIZES, WIDE, WIKIPEDIA


def register(app, deps):
    """Adds these endpoints to app."""
    config, lock = deps.auth.config_path, threading.Lock()
    counted = [0.0, {}]     # counting millions of addresses takes a moment
    unsaved = {}            # a server that runs without a settings file

    def index():
        if not shared.OWN_SEARCH:
            raise HTTPException(status_code=409, detail="The web index couldn't be opened. See the server's log")
        return shared.OWN_SEARCH.index

    def settings():
        return web_settings.clean(read_json(config).get("web_index") if config else unsaved)

    @app.get("/api/search")
    def get_search():
        web = index()
        if time.monotonic() - counted[0] > 5 or not counted[0]:
            counted[:] = [time.monotonic(), web.counts()]
        now, sites, wide, wikipedia, files = settings(), {}, {}, [], web.options()
        for site in web.sites():
            read, known = counted[1].get(site["id"], (0, 0))
            if site["size"] == WIKIPEDIA:
                file = files.get(site["url"]) or {}
                if not site["gone"]:
                    wikipedia.append({"language": site["url"].partition(":")[2], "read": read, "note": site["note"],
                                      "share": 1 if file.get("finished") else round(file.get("at", 0) / (file.get("total") or 1), 3)})
                continue
            row = {"url": site["url"], "size": site["size"], "read": read, "known": known, "note": site["note"], "most": SIZES[site["size"]][0]}
            if site["url"] == WIDE:
                wide = row if not site["gone"] else {}
            elif not site["gone"]:
                sites[row["url"]] = row
        read, known = (sum(n[i] for n in counted[1].values()) for i in (0, 1))
        topics = []
        for name, topic in web_topics.TOPICS.items():
            urls, on = topic.websites.split(), name in now["topics"]
            reads = [sites[url]["read"] for url in urls if on and url in sites]
            topics.append({"id": name, "title": topic.title, "about": topic.about, "on": on, "websites": urls, "read": sum(reads), "websites_read": sum(n > 0 for n in reads),
                           "pages": topic.pages, "gb": round(topic.pages * web_topics.PAGE_KB / 1e6, 1)})
        chosen = {s["url"] for s in now["sites"]}
        engine = "brave" if shared.SETTINGS.get("brave_api_key") else "duckduckgo"
        return {**now, "sites": [s for url, s in sites.items() if url in chosen], "topic_lists": topics,
                "wider_web": wide or None, "wikipedia_files": wikipedia, "read": read, "known": known, "bytes": web.bytes(),
                "backup_engine": engine, "backup_week": web.searches(engine)}

    @app.post("/api/search")
    def set_search(body: dict, request: Request):
        """Changes the settings that are given. `add` ({"url", "size"}) and `remove` (an address) change the list of websites."""
        web = index()
        with lock:
            now, about = settings(), []
            wanted = {**now, **{k: v for k, v in body.items() if k not in ("add", "remove")}}
            try:
                if "remove" in body:
                    wanted["sites"] = [s for s in wanted["sites"] if s["url"] != body["remove"]]
                    about.append(f"removed {body['remove']}")
                if "add" in body:
                    before = [s for s in wanted["sites"] if s["url"] != web_settings.clean({"sites": [body["add"]]})["sites"][0]["url"]]
                    wanted["sites"] = [*before, body["add"]]
                wanted = web_settings.clean(wanted)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e)) from None
            if "add" in body:
                about.append(f"added {wanted['sites'][-1]['url']}")
            about += [f"{k.replace('_', ' ')} {', '.join(v) if isinstance(v, list) else v}" for k, v in wanted.items() if k != "sites" and v != now[k]]
            request.state.about = ", ".join(about) or None
            if config:
                update_json(config, lambda cfg: cfg.update(web_index=wanted))
            unsaved.update(wanted)
            web_settings.apply(web, wanted)
            shared.SETTINGS["search_backup"] = wanted["backup"]
            counted[0] = 0.0
        return get_search()
