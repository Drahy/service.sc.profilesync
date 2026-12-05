from types import SimpleNamespace

import pytest

from resources.lib.profile_backup import ProfileBackup


AMBER = b'<settings><setting id="lookandfeel.skin">skin.amber</setting></settings>'
DEFAULT = b'<settings><setting id="lookandfeel.skin" default="true">skin.estuary</setting></settings>'
PROFILES = b'<profiles><profile><id>0</id><name>Test</name></profile></profiles>'


def test_native_reset_and_incomplete_xml_keep_verified_profile_files(tmp_path):
    settings = tmp_path / "guisettings.xml"
    profiles = tmp_path / "profiles.xml"
    logfile = tmp_path / "kodi.log"
    backup_path = tmp_path / "addon_data" / "profile-backup"
    settings.write_bytes(AMBER)
    profiles.write_bytes(PROFILES)
    logfile.write_text("Starting Kodi (21.3)\n")
    backup = ProfileBackup(backup_path, settings, profiles, logfile)
    backup.capture()

    settings.write_bytes(b"<settings>")
    profiles.write_bytes(b"")
    backup.capture()
    assert (backup_path / settings.name).read_bytes() == AMBER
    assert (backup_path / profiles.name).read_bytes() == PROFILES

    settings.write_bytes(DEFAULT)
    profiles.write_bytes(b"<profiles><profile><id>0</id></profile></profiles>")
    logfile.write_text(
        "Starting Kodi (21.3)\n"
        "CSettings: unable to load settings from special://masterprofile/guisettings.xml, "
        "creating new default settings\n"
        "CProfileManager: error loading special://masterprofile/profiles.xml, Line 0\n"
    )
    recovered = ProfileBackup(backup_path, settings, profiles, logfile)
    recovered.capture()
    assert (backup_path / "guisettings.before-reset.xml").read_bytes() == AMBER
    assert (backup_path / "profiles.before-reset.xml").read_bytes() == PROFILES
    assert (backup_path / settings.name).read_bytes() == AMBER
    assert (backup_path / profiles.name).read_bytes() == PROFILES
    assert settings.read_bytes() == DEFAULT


def test_low_storage_defers_native_save_until_space_is_available(tmp_path, monkeypatch):
    settings = tmp_path / "guisettings.xml"
    settings.write_bytes(AMBER)
    backup = ProfileBackup(tmp_path / "backup", settings, tmp_path / "profiles.xml", tmp_path / "kodi.log")
    monkeypatch.setattr("resources.lib.profile_backup.shutil.disk_usage", lambda _: SimpleNamespace(free=0))
    with pytest.raises(OSError, match="low on free space"):
        backup.ensure_space()

    monkeypatch.setattr("resources.lib.profile_backup.shutil.disk_usage", lambda _: SimpleNamespace(free=5_000_000))
    backup.ensure_space()
    assert settings.read_bytes() == AMBER


def test_changed_local_profile_identity_detects_reset_after_log_rotation(tmp_path):
    settings = tmp_path / "guisettings.xml"
    profiles = tmp_path / "profiles.xml"
    logfile = tmp_path / "kodi.log"
    directory = tmp_path / "backup"
    logfile.write_text("Starting Kodi (21.3)\n")
    previous = AMBER.replace(b"</settings>", b'<setting id="services.deviceuuid">old</setting></settings>')
    current = DEFAULT.replace(b"</settings>", b'<setting id="services.deviceuuid">new</setting></settings>')
    settings.write_bytes(previous)
    ProfileBackup(directory, settings, profiles, logfile).capture()
    settings.write_bytes(current)

    restarted = ProfileBackup(directory, settings, profiles, logfile)
    assert restarted.detect_recreated_settings(None)
    restarted.capture()
    assert (directory / "guisettings.before-reset.xml").read_bytes() == previous
    assert (directory / "guisettings.xml").read_bytes() == previous
    assert not ProfileBackup(directory, settings, profiles, logfile).detect_recreated_settings("new")
