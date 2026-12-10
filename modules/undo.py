"""The undo store: the old state of every file a tool is about to change.

Design: docs/REGISTRY.md section 4. Before a write, a move or a delete, the broker snapshots
each path it will touch: a copy of the old bytes, or a note that the path did not exist, which
makes "undo a create" mean "remove the file". A delete is therefore reversible without a
separate trash: the copy taken before it is the trash.

Rules that are easy to get wrong, and why they are as they are:
- A snapshot that cannot be completed raises, and the broker then does not make the change.
  A change with no way back is worse than a refused change.
- The store has a size cap. When it is full the oldest entry is dropped and `on_drop` is told,
  so the user hears that an old change can no longer be undone instead of finding out later.
  A single file bigger than the whole cap is refused, never stored in part.
- Entries are built in a temporary folder and renamed into place, so a crash cannot leave a
  half-written entry that restores wrong bytes.
- Ids come from a counter file and are never reused, because they appear in the audit log.
- Restoring removes the entry, so the next undo goes one step further back. It can also be
  given a `check` function, so the caller can re-run the path guard: a grant may have changed
  since the snapshot was taken, and an undo must not write where a normal write would not.
"""

import json
import os
import shutil
from datetime import datetime


class UndoError(Exception):
    pass


class UndoStore:
    def __init__(self, root, max_bytes=50 * 1024 * 1024, on_drop=None):
        self.root = root
        self.max_bytes = max_bytes
        self.on_drop = on_drop or (lambda message: None)
        os.makedirs(root, exist_ok=True)

    # ------------------------------------------------------------------ reading

    def _entry_dir(self, entry_id):
        return os.path.join(self.root, entry_id)

    def _meta(self, entry_id):
        try:
            with open(os.path.join(self._entry_dir(entry_id), "meta.json"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            raise UndoError(f"no undo entry '{entry_id}'")

    def entries(self):
        """Stored entries, oldest first."""
        out = []
        for name in sorted(os.listdir(self.root)):
            if name.startswith("u-") and os.path.isfile(os.path.join(self.root, name, "meta.json")):
                out.append(self._meta(name))
        return out

    # ------------------------------------------------------------------ writing

    def _next_id(self):
        counter = os.path.join(self.root, "counter")
        try:
            with open(counter, encoding="utf-8") as f:
                n = int(f.read().strip() or 0)
        except (OSError, ValueError):
            n = 0
        existing = [int(e["id"][2:]) for e in self.entries()]
        n = max([n] + existing) + 1
        with open(counter, "w", encoding="utf-8") as f:
            f.write(str(n))
        return f"u-{n:04d}"

    def snapshot(self, paths, label=""):
        seen, items, total = set(), [], 0
        for raw in paths:
            path = os.path.realpath(raw)
            key = os.path.normcase(path)
            if key in seen:
                continue
            seen.add(key)
            if os.path.lexists(path):
                if not os.path.isfile(path):
                    raise UndoError(f"'{raw}' exists and is not a regular file, so it cannot be undone")
                size = os.path.getsize(path)
                total += size
                items.append({"path": path, "existed": True, "bytes": size})
            else:
                items.append({"path": path, "existed": False, "bytes": 0})
        if total > self.max_bytes:
            raise UndoError(f"{total} bytes is more than the whole undo store allows ({self.max_bytes})")

        entry_id = self._next_id()
        tmp = os.path.join(self.root, f".tmp-{entry_id}")
        try:
            os.makedirs(tmp)
            for i, item in enumerate(items):
                if item["existed"]:
                    item["blob"] = f"{i}.bin"
                    shutil.copy2(item["path"], os.path.join(tmp, item["blob"]))
            meta = {"id": entry_id, "label": label, "time": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "bytes": total, "items": items}
            with open(os.path.join(tmp, "meta.json"), "w", encoding="utf-8") as f:
                json.dump(meta, f)
            os.replace(tmp, self._entry_dir(entry_id))
        except Exception as e:
            shutil.rmtree(tmp, ignore_errors=True)
            raise UndoError(f"could not store the old state: {e}")
        self._enforce_cap()
        return entry_id

    def _enforce_cap(self):
        entries = self.entries()
        total = sum(e["bytes"] for e in entries)
        while total > self.max_bytes and len(entries) > 1:   # the newest is never the one dropped
            oldest = entries.pop(0)
            total -= oldest["bytes"]
            shutil.rmtree(self._entry_dir(oldest["id"]), ignore_errors=True)
            self.on_drop(f"Undo store is full: {oldest['id']} ({oldest['label'] or 'change'}) was dropped "
                         "and can no longer be undone.")

    # ------------------------------------------------------------------ undoing

    def restore(self, entry_id, check=None):
        meta = self._meta(entry_id)
        if check is not None:
            for item in meta["items"]:
                if not check(item["path"]):
                    raise UndoError(f"refusing to restore '{item['path']}': it is no longer a path that may be written")
        done = []
        for item in meta["items"]:
            path = item["path"]
            if item["existed"]:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                shutil.copy2(os.path.join(self._entry_dir(entry_id), item["blob"]), path)
                done.append(f"restored {path}")
            elif os.path.isfile(path):
                os.remove(path)
                done.append(f"removed {path}")
            elif os.path.lexists(path):
                done.append(f"left {path} alone: it is not a file any more")
        shutil.rmtree(self._entry_dir(entry_id), ignore_errors=True)
        return done

    def restore_last(self, check=None):
        entries = self.entries()
        if not entries:
            return None
        last = entries[-1]["id"]
        return last, self.restore(last, check=check)
