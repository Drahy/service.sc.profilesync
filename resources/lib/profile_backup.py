"""Keep validated, device-local copies of the files Kodi can recreate at startup."""

import os
from pathlib import Path
import shutil
import tempfile
import xml.etree.ElementTree as ET


def valid_xml(path, root, required):
    try:
        data = path.read_bytes()
        doc = ET.fromstring(data)
    except (OSError, ET.ParseError):
        return None
    if doc.tag != root or doc.find(required) is None:
        return None
    return data


def write_if_changed(path, data):
    try:
        if path.read_bytes() == data:
            return
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            os.replace(temporary, path)
        finally:
            handle.close()
            temporary.unlink(missing_ok=True)


class ProfileBackup:
    def __init__(self, directory, settings, profiles, logfile):
        self.directory = directory
        self.files = (
            (settings, "settings", "setting[@id='lookandfeel.skin']"),
            (profiles, "profiles", "profile"),
        )
        self.failed_startup_files = self.read_startup_failures(logfile)

    @staticmethod
    def read_startup_failures(logfile):
        try:
            with logfile.open("rb") as source:
                startup = source.read(256_000).decode("utf-8", errors="replace")
        except OSError:
            return None
        if "Starting Kodi " not in startup:
            return None
        return {
            name
            for name, first, last in (
                ("guisettings.xml", "CSettings: unable to load settings", "creating new default settings"),
                ("profiles.xml", "CProfileManager: error loading", "profiles.xml"),
            )
            if any(first in line and last in line and name in line for line in startup.splitlines())
        }

    @staticmethod
    def profile_id(settings):
        return settings.findtext("setting[@id='services.deviceuuid']") or None

    def detect_recreated_settings(self, previous_id):
        live_path, root, required = self.files[0]
        live = valid_xml(live_path, root, required)
        backup = valid_xml(self.directory / live_path.name, root, required)
        actual = self.profile_id(ET.fromstring(live)) if live else None
        if not previous_id and backup:
            previous_id = self.profile_id(ET.fromstring(backup))
        if previous_id and actual and previous_id != actual:
            if self.failed_startup_files is None:
                self.failed_startup_files = set()
            self.failed_startup_files.add(live_path.name)
        return bool(self.failed_startup_files and live_path.name in self.failed_startup_files)

    def ensure_space(self):
        # Kodi rewrites live XML while the backup and the existing sync checkpoint
        # can also need space. Defer our save when that space is not available.
        expected = 1_000_000
        for path in (self.files[0][0], self.files[1][0], self.directory.parent / "state.json"):
            try:
                expected += 2 * path.stat().st_size
            except FileNotFoundError:
                pass
        if shutil.disk_usage(self.files[0][0].parent).free < expected:
            raise OSError("Kodi profile is low on free space")

    def capture(self):
        if self.failed_startup_files is None:
            return
        for live, root, required in self.files:
            backup = self.directory / live.name
            if live.name in self.failed_startup_files:
                data = valid_xml(backup, root, required)
                if data is not None:
                    write_if_changed(self.directory / (live.stem + ".before-reset.xml"), data)
            else:
                data = valid_xml(live, root, required)
                if data is not None:
                    write_if_changed(backup, data)
