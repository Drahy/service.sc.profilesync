"""Build the two optional Stream Cinema modules for a reviewed installation."""

import argparse
from pathlib import Path


MODULES = {
    'common/resume_browse.py': ('resources/lib/sc_browse.py', (
        'FOCUS_PROPERTY', 'SEASON_ENTRY_PROPERTY', 'current_visit', 'most_recent_episode',
        'focus_request', 'request_focus', 'request_season_entry', 'all_seasons', 'last_seen_item',
        'prepare_local_history', 'history_response', 'combined_history_response', 'remember_playback_metadata',
    )),
    'services/navigation.py': ('integration/sc_navigation.py', ('NavigationRecovery',)),
}

# Keep the reviewed implementation above this footer as an offline fallback.
# Installing the service alone must never change files in another addon.
LINK = '''


def _load_profile_sync():
    import importlib.util
    import xbmcaddon
    import xbmcvfs

    addon = xbmcaddon.Addon('service.sc.profilesync')
    root = xbmcvfs.translatePath(addon.getAddonInfo('path'))
    path = os.path.join(root, 'resources', 'lib', {filename!r})
    spec = importlib.util.spec_from_file_location({module!r}, path)
    if spec is None or spec.loader is None:
        return
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if getattr(module, 'SC_INTEGRATION_API', None) == SC_INTEGRATION_API:
        exports = {{key: getattr(module, key) for key in {symbols!r}}}
        globals().update(exports)


try:
    _load_profile_sync()
except (ImportError, OSError, RuntimeError, AttributeError, SyntaxError):
    pass
'''


def build(root):
    result = {}
    for destination, (relative, symbols) in MODULES.items():
        path = Path(root) / relative
        code = path.read_text(encoding='utf-8').rstrip() + LINK.format(
            filename=path.name, module='_profile_sync_' + path.stem, symbols=symbols)
        compile(code, destination, 'exec')
        result['resources/lib/' + destination] = code.encode('utf-8')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    output = parser.parse_args().output
    for name, data in build(Path(__file__).resolve().parents[1]).items():
        destination = output / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
