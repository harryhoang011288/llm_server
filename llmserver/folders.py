"""Watched folders: keeps a collection of the knowledge base in step with a folder on this machine.

New and changed files are added, and files that are gone are taken out of the collection. The folder itself is only
read. If it can't be read in full, or is suddenly empty (a drive that isn't there), nothing is taken out."""
import asyncio
import os
import time

from .raw_files import MAX_FILE_BYTES

CHECK_SECONDS = 60
SETTLED = 5        # seconds since the last change before a file is read: it may still be written
MOST = 5000        # files of one folder


def document_name(rel):
    """A file in a folder below gets that folder's name too: "2026 - Contract.docx"."""
    return " - ".join(rel.split(os.sep))


def listing(folder, supported):
    """({file: (size, time of change)}, files left out, what went wrong)"""
    found, skipped, problems = {}, [], []
    if not os.path.isdir(folder):
        return found, skipped, ["The folder can't be reached"]
    for root, dirs, files in os.walk(folder, onerror=lambda e: problems.append(f"Can't read {e.filename}")):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not os.path.islink(os.path.join(root, d)))
        for name in sorted(files):
            path = os.path.join(root, name)
            # Hidden files, Office's lock files and what Windows puts into folders.
            if name.startswith((".", "~$")) or name.lower() in ("desktop.ini", "thumbs.db") or os.path.islink(path):
                continue
            rel = os.path.relpath(path, folder)
            try:
                info = os.stat(path)
            except OSError:
                continue   # gone meanwhile
            if not supported(name) or not 0 < info.st_size <= MAX_FILE_BYTES:
                skipped.append(rel)
            elif len(found) >= MOST:
                return found, skipped, [f"Only the first {MOST:,} files are taken"]
            else:
                found[rel] = (info.st_size, info.st_mtime)
    return found, skipped, problems


def check(kb, collection, folder):
    """Looks through the folder once. Returns its state for the page."""
    found, skipped, problems = listing(folder, kb.supported)
    known = kb.watched(collection)
    gone = [] if problems else [rel for rel in known if rel not in found]
    if gone and not found:
        problems, gone = ["The folder is empty now. Its documents are kept"], []
    now, waiting = time.time(), 0
    for rel, stat in found.items():
        if known.get(rel) == stat:
            continue
        if 0 <= now - stat[1] < SETTLED:
            waiting += 1
            continue
        try:
            with open(os.path.join(folder, rel), "rb") as f:
                data = f.read(MAX_FILE_BYTES + 1)
            if not kb.has_file(collection, document_name(rel), data):
                kb.add_file(collection, document_name(rel), data)
        except (OSError, ValueError) as e:
            problems.append(f"{rel}: {e}")
            continue
        kb.watched_file(collection, folder, rel, stat)
    for rel in gone:
        kb.delete_named(collection, document_name(rel))
        kb.watched_file(collection, folder, rel, None)
    return {"checked": time.time(), "files": len(found), "skipped": len(skipped), "skipped_names": skipped[:5],
            "waiting": waiting, "problem": "; ".join(problems[:3]) or None}


class FolderWatch:
    def __init__(self, kb):
        self.kb = kb

    async def run(self):
        waited = False
        while True:
            waiting = False
            for collection, folder in self.kb.folders().items():
                try:
                    state = await asyncio.to_thread(check, self.kb, collection, folder)
                except Exception as e:   # e.g. a full disk, or the collection was deleted meanwhile
                    state = {"checked": time.time(), "files": 0, "skipped": 0, "skipped_names": [], "waiting": 0,
                             "problem": str(e)[:200]}
                self.kb.folder_state[collection] = state
                waiting = waiting or state["waiting"] > 0
            # A file that was just written gets one early second look. A log that never rests doesn't get more.
            pause, waited = SETTLED + 1 if waiting and not waited else CHECK_SECONDS, waiting
            for _ in range(pause):   # a folder that was just chosen is looked at soon
                if self.kb.new_folder:
                    break
                await asyncio.sleep(1)
            self.kb.new_folder = False
