"""The network worker has no player callbacks or playback controls."""

import time
from .engine import decode, encode
from .kra import NAME, PREFIX, KraError
from .local import write
from .policy import is_skin_fallback
from .season_reset import MARKER
from .webshare_history import valid_entry


class Worker:
    def __init__(self, engine, adapter, backend, checkpoint, playing=None, status=None, check_running=None,
                 native_settings=None, webshare=None):
        self.engine, self.adapter, self.backend = engine, adapter, backend
        self.checkpoint = checkpoint
        self.playing = playing or (lambda: False)
        self.status = status or (lambda value: None)
        self.check_running = check_running or (lambda: None)
        self.native_settings = native_settings
        self.webshare = webshare
        self.share_files = False
        self.downloaded = set()
        self.last_saved = None

    def save(self):
        state = self.engine.state()
        if state != self.last_saved:
            write(self.checkpoint, state)
            import copy

            self.last_saved = copy.deepcopy(state)

    def capture(self):
        self.check_running()
        local = self.webshare() if self.webshare else None
        if self.share_files != (local is not None):
            self.share_files = local is not None
            self.downloaded.clear()
        if self.share_files:
            added = False
            for ident, entry in local.items():
                if not valid_entry(ident, entry):
                    continue
                key = "webshare|" + ident
                previous = self.engine.records.get(key)
                if previous and previous["v"][0] >= entry["played"]:
                    continue
                # Import time is not playback time. A stale native bookmark
                # must never supersede a later watch on another device.
                self.engine.records[key] = {"v": [entry["played"], 0, self.engine.device], "value": entry}
                self.engine.dirty = True
                added = True
            if added:
                self.save()
        snapshot, clocks = self.adapter.snapshot()
        profile_id, withheld = self.native_settings(snapshot) if self.native_settings else (None, ())
        profile_changed = profile_id is not None and profile_id != self.engine.native_profile_id
        if not self.engine.initialized or snapshot != self.engine.observed or profile_changed:
            self.engine.capture(snapshot, clocks, withheld)
            if profile_changed:
                self.engine.native_profile_id = profile_id
            self.save()
        return snapshot

    def sync(self):
        self.capture()
        files = self.backend.list()
        pending = []
        reset_markers = {}
        for file in sorted(files, key=lambda f: f["name"], reverse=True):
            self.check_running()
            if file["ident"] in self.downloaded:
                continue
            try:
                data = decode(self.backend.download(file))
                match = NAME.fullmatch(file["name"])
                if data["device"] != match.group(1) or data["generation"] != int(match.group(2)):
                    continue
            except (ValueError, KeyError, KraError):
                continue
            # Fresh devices and newly supported preferences restore cloud values first.
            for key, record in data["records"].items():
                if is_skin_fallback(key, record["value"]):
                    continue  # Keep a local skin candidate when an older peer sent the Kodi default.
                old = self.engine.records.get(key)
                if key.startswith("setting|") and old and old["v"][0] == 0 and old["v"][2] == self.engine.device:
                    self.engine.records.pop(key)
            pending.append(self._visible_records(data["records"]))
            for key, record in data["records"].items():
                if MARKER.fullmatch(key) and (key not in reset_markers or record["v"] > reset_markers[key]["v"]):
                    reset_markers[key] = record
            self.downloaded.add(file["ident"])
        # Learn reset boundaries before choosing between competing episode records.
        # An offline device may have captured an older watch with a newer version.
        if reset_markers:
            self.engine.merge(reset_markers)
        for records in pending:
            self.engine.merge(records)
        # Local viewing may have changed while a transfer was in flight.
        latest = self.capture()
        if self.engine.apply_season_resets():
            self.save()
        self.check_running()
        applied = self.adapter.apply(self.engine.records, latest, playing=self.playing())
        if applied:
            after, _ = self.adapter.snapshot()
            # Only acknowledge imported values. Concurrent local writes are captured next cycle.
            for key, value in after.items():
                if key not in self.adapter.imported_keys:
                    continue
                if key.startswith("list|"):
                    self.engine.observed[key] = value
                elif key in self.engine.records and value == self.engine.records[key]["value"]:
                    self.engine.observed[key] = value
            for key in set(self.engine.observed) - set(after):
                if key in self.adapter.imported_keys and self.engine.records[key]["value"] is None:
                    self.engine.observed.pop(key, None)
        if self.engine.dirty:
            self.check_running()
            # Publish initial values once, including preferences added by an upgrade.
            for key, record in self.engine.records.items():
                if key.startswith("setting|") and record["v"][0] == 0 and record["v"][2] == self.engine.device:
                    record["v"] = self.engine.version()
            self.engine.generation += 1
            self.save()  # Reserve the name before network I/O; interrupted uploads are not reused.
            raw = encode(self.engine.device, self.engine.generation, self._visible_records(self.engine.records))
            name = PREFIX + self.engine.device + "-" + ("%012d" % self.engine.generation) + ".json"
            self.backend.upload(name, raw)
            self.check_running()
            self.engine.dirty = False
            self.save()
            self.backend.prune(self.engine.device)
        self.save()
        self.status({"ok": True, "last_success": time.time(), "records": len(self.engine.records), "applied": applied})
        return applied

    def _visible_records(self, records):
        if self.share_files:
            return records
        return {key: value for key, value in records.items() if not key.startswith("webshare|")}
