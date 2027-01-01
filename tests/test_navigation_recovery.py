import ast
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from types import ModuleType, SimpleNamespace
from urllib.parse import urlencode

import pytest


from resources.lib import sc_browse
from integration import sc_episode_return

SOURCE = os.environ.get("SC_STORAGE_CANDIDATE")
RUN = Path(SOURCE or ".").parent
ADDON_ID = "plugin.video.stream-cinema"


def uri(route, **args):
    values = dict(args, url=route)
    return "plugin://" + ADDON_ID + "/?" + urlencode({k: str(v).encode().hex() for k, v in values.items()})


class NativeList:
    """Native Kodi controls expose selection messages, not Python vecItems."""

    def __init__(self):
        self.selected = None

    def isVisible(self):
        return True

    def selectItem(self, index):
        self.selected = index

    def size(self):
        raise AssertionError("Native ControlList.size() has no Kodi media items")


@pytest.fixture
def environment(tmp_path, monkeypatch):
    context = SimpleNamespace(
        window=10025,
        folder=uri("/Catalogue/123/36"),
        key=uri("/Play/123/36/8"),
        current="9",
        items=["..", uri("/Play/123/36/7"), uri("/Play/123/36/8")],
        modal=False,
        updating=False,
        commands=[],
        now=0,
        pid=10,
        focused=55,
        notifications=[],
        gui_queries=[],
        gui_unavailable=False,
        focus_id=55,
    )
    context.properties = {}
    control = NativeList()
    window = SimpleNamespace(
        getFocusId=lambda: context.focus_id,
        getControl=lambda number: control,
        setFocusId=lambda number: setattr(context, "focused", number),
        getProperty=lambda key: context.properties.get(key, ""),
        clearProperty=lambda key: context.properties.pop(key, None),
        setProperty=lambda key, value: context.properties.__setitem__(key, value),
    )

    def label(name):
        if name == "Container.FolderPath":
            return context.folder
        if name == "ListItem.FileNameAndPath":
            return context.key
        if name.endswith(".CurrentItem"):
            return context.current
        if name.endswith((".NumAllItems", ".NumItems")):
            return str(len(context.items))
        match = re.search(r"ListItemAbsolute\((\d+)\)", name)
        if match:
            index = int(match.group(1))
            return context.items[index] if index < len(context.items) else ""
        return ""

    def gui_rpc(raw):
        request = json.loads(raw)
        context.gui_queries.append(request)
        if context.gui_unavailable:
            return json.dumps({"id": request["id"], "error": {"code": -32100}})
        params = request["params"]
        if request["method"] == "XBMC.GetInfoLabels":
            result = {name: label(name) for name in params["labels"]}
        elif request["method"] == "XBMC.GetInfoBooleans":
            values = {"System.HasModalDialog": context.modal,
                      "Container.IsUpdating": context.updating,
                      "Control.IsVisible(55)": True}
            result = {name: values.get(name, False) for name in params["booleans"]}
        else:
            raise AssertionError(request)
        return json.dumps({"id": request["id"], "result": result})

    xbmc = ModuleType("xbmc")
    xbmc.executeJSONRPC = gui_rpc
    xbmc.executebuiltin = context.commands.append
    xbmc.log = lambda *args: None
    xbmc.LOGINFO = 1
    gui = ModuleType("xbmcgui")
    gui.getCurrentWindowId = lambda: context.window
    gui.Window = lambda identifier: window
    gui.Dialog = lambda: SimpleNamespace(notification=lambda *args: context.notifications.append(args))
    vfs = ModuleType("xbmcvfs")
    vfs.translatePath = lambda path: path
    constants = ModuleType("resources.lib.constants")
    constants.ADDON_ID = ADDON_ID
    constants.ADDON = SimpleNamespace(getAddonInfo=lambda name: str(tmp_path))
    common = ModuleType("resources.lib.common")
    common.resume_browse = sc_browse
    common.episode_return = sc_episode_return
    monkeypatch.setitem(sys.modules, "resources.lib.common", common)
    logger = ModuleType("resources.lib.common.logger")
    logger.debug = lambda *args: None
    for name, value in [
        ("xbmc", xbmc),
        ("xbmcaddon", SimpleNamespace(Addon=lambda _: SimpleNamespace(getLocalizedString=lambda key: {
            30009: "Connection is still unavailable. Please try again later.",
            30010: "Connection unavailable. Retrying the last episode list.",
        }[key]))),
        ("xbmcgui", gui),
        ("xbmcvfs", vfs),
        ("resources.lib.constants", constants),
        ("resources.lib.common.logger", logger),
    ]:
        monkeypatch.setitem(sys.modules, name, value)
    spec = importlib.util.spec_from_file_location("navigation_under_test", Path(__file__).parents[1] / "integration/sc_navigation.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.os = SimpleNamespace(
        getpid=lambda: context.pid,
        makedirs=module.os.makedirs,
        path=module.os.path,
        fsync=module.os.fsync,
        replace=module.os.replace,
    )
    module.time = SimpleNamespace(monotonic=lambda: context.now, time=lambda: context.now)
    monitor = SimpleNamespace(is_DPMS=False, is_screensaver=False, abortRequested=lambda: True)
    player = SimpleNamespace(is_my_plugin=False, isPlayback=lambda: False, item={}, my_id=None)

    def make():
        return module.NavigationRecovery(monitor, player)

    return SimpleNamespace(
        module=module,
        context=context,
        control=control,
        monitor=monitor,
        player=player,
        make=make,
        state_file=tmp_path / "navigation-state.json",
    )


def interrupted_session(env):
    worker = env.make()
    worker.capture()
    env.context.pid += 1
    env.context.window = 10000
    env.context.folder = ""
    worker = env.make()
    assert worker.pending
    env.context.now += 4
    return worker


def finish_menu(env, worker):
    """Kodi commits the marked home directory before the child can be pushed."""
    assert env.context.commands[-1] == 'ActivateWindow(videos,"%s",return)' % env.module.MENU_URI
    env.context.window, env.context.folder = 10025, env.module.MENU_URI
    worker.restore()
    assert env.context.commands[-1] == 'Container.Update("%s")' % env.module.restoring_uri(
        worker.state['checkpoint']['folder'])
    assert worker.pending


def test_captures_exact_folder_and_item_durably(environment):
    env = environment
    worker = env.make()
    worker.capture()
    saved = json.loads(env.state_file.read_text())
    assert saved["checkpoint"]["item"] == "/Play/123/36/8"
    assert saved["checkpoint"]["folder"] == env.module.canonical_uri(env.context.folder)
    assert saved["checkpoint"]["active"]
    assert not Path(str(env.state_file) + ".tmp").exists()


def test_unchanged_selection_does_not_rewrite_file(environment, monkeypatch):
    worker = environment.make()
    worker.capture()
    monkeypatch.setattr(worker, "_save", lambda: pytest.fail("Unchanged selection rewritten"))
    worker.capture()


def test_capture_clears_recovery_when_leaving_addon(environment):
    env = environment
    worker = env.make()
    worker.capture()
    env.context.window = 10000
    env.context.folder = ""
    worker.capture()
    assert worker.state["checkpoint"]["active"] is False


def test_sleep_keeps_last_context(environment):
    env = environment
    worker = env.make()
    worker.capture()
    env.monitor.is_DPMS = True
    env.context.window = 10000
    worker.capture()
    assert worker.state["checkpoint"]["active"] is True


def test_same_process_service_restart_does_not_steal_ui(environment):
    worker = environment.make()
    worker.capture()
    assert environment.make().pending is False


def test_normal_shutdown_restores_the_exact_episode_without_playing(environment):
    env = environment
    worker = env.make()
    worker.capture()
    worker.run()
    env.context.pid += 1
    env.context.window, env.context.folder = 10000, ""
    worker = env.make()
    assert worker.pending
    env.context.now += 4
    worker.restore()
    assert len(env.context.commands) == 1
    assert env.context.commands[0].startswith("ActivateWindow(videos,")
    assert "PlayMedia" not in env.context.commands[0]
    finish_menu(env, worker)
    env.context.folder = env.module.restoring_uri(worker.state["checkpoint"]["folder"])
    worker.restore()
    assert env.control.selected == 2
    assert not worker.pending


def test_normal_exit_through_home_retains_the_last_episode(environment):
    env = environment
    worker = env.make()
    worker.capture()
    env.context.window, env.context.folder = 10000, ""
    worker.capture()
    assert not worker.state["checkpoint"]["active"]
    worker.run()
    env.context.pid += 1
    assert env.make().pending


def test_crash_after_leaving_the_addon_still_restores_last_episode(environment):
    env = environment
    worker = env.make()
    worker.capture()
    env.context.window, env.context.folder = 10000, ""
    worker.capture()
    env.context.pid += 1
    assert env.make().pending is True


def test_normal_shutdown_does_not_restore_non_episode_folders(environment):
    env = environment
    worker = env.make()
    env.context.key = uri("/FGet/123")
    worker.capture()
    worker.run()
    env.context.pid += 1
    assert env.make().pending is False


def test_failed_recovery_does_not_create_crash_loop(environment):
    env = environment
    worker = interrupted_session(env)
    worker.restore()
    assert worker.state["session"]["restoring"] is True
    env.context.pid += 1
    assert env.make().pending is False


def test_crash_restores_identity_after_rows_move_without_playing(environment):
    env = environment
    worker = interrupted_session(env)
    worker.restore()
    assert len(env.context.commands) == 1
    assert env.context.commands[0].startswith("ActivateWindow(videos,")
    assert "navigation_restore=31" in env.context.commands[0]
    assert not any("PlayMedia" in command for command in env.context.commands)
    finish_menu(env, worker)
    env.context.folder = env.module.restoring_uri(worker.state["checkpoint"]["folder"])
    env.context.items.insert(1, uri("/Play/123/36/0"))
    worker.restore()
    assert env.control.selected == 3
    assert worker.pending is False


def test_restore_waits_for_native_items(environment):
    env = environment
    worker = interrupted_session(env)
    worker.restore()
    finish_menu(env, worker)
    env.context.folder = env.module.restoring_uri(worker.state["checkpoint"]["folder"])
    env.context.items = []
    worker.restore()
    assert worker.pending
    env.context.items = [uri("/Play/123/36/8")]
    worker.restore()
    assert env.control.selected == 0
    assert not worker.pending


def test_restore_waits_through_initial_root_window(environment):
    env = environment
    worker = interrupted_session(env)
    worker.restore()
    env.context.window = 10025
    env.context.folder = uri("/")
    worker.restore()
    assert worker.pending
    assert len(env.context.commands) == 1


@pytest.mark.parametrize("route, extra", [("/FGet/123/36", {"resume_episode": "8"}),
                                            ("/", {"action": "last", "id": "last-all"}),
                                            ("/Movies", {})])
def test_automatic_entry_builds_a_real_sc_menu_and_never_redirects_back(environment, route, extra):
    env = environment
    worker = interrupted_session(env)
    worker.state["checkpoint"]["folder"] = env.module.canonical_uri(uri(route, **extra))
    if "resume_episode" not in extra:
        worker.state["checkpoint"]["item"] = "/Play/456"
        env.context.items = ["..", uri("/Play/456")]
    worker.restore()
    assert env.module.is_menu(env.module.MENU_URI)
    assert sc_episode_return.prepare_entry(env.module.route_args(env.module.MENU_URI)) is None
    env.context.updating = True
    env.context.window, env.context.folder = 10025, env.module.MENU_URI
    worker.restore()
    assert len(env.context.commands) == 1
    env.context.updating = False
    finish_menu(env, worker)
    env.context.folder = env.module.restoring_uri(worker.state["checkpoint"]["folder"])
    worker.restore()
    assert not worker.pending
    assert env.control.selected == (2 if "resume_episode" in extra else 1)
    env.context.folder, env.context.key = env.module.MENU_URI, uri("/", action="last", id="last-all")
    assert not worker._after_import()
    worker.capture()
    assert not worker.entry_requested() and not worker.pending
    assert len(env.context.commands) == 2


@pytest.mark.parametrize("window,folder,playing", [(10025, uri("/Movies"), False),
                                                   (10025, "plugin://other/", False),
                                                   (10004, "", False), (10025, "", True)])
def test_opening_the_menu_does_not_override_a_new_user_choice(environment, window, folder, playing):
    env = environment
    worker = interrupted_session(env)
    worker.restore()
    env.context.window, env.context.folder = window, folder
    env.player.isPlayback = lambda: playing
    worker.restore()
    assert not worker.pending and worker.menu_origin is None
    assert len(env.context.commands) == 1


def test_menu_checkpoint_is_not_added_twice(environment):
    worker = interrupted_session(environment)
    worker.state["checkpoint"]["folder"] = uri("/")
    worker.restore()
    assert worker.menu_origin is None
    assert len(environment.context.commands) == 1


@pytest.mark.parametrize("available", [True, False])
def test_optional_sc_adapters_use_the_released_modules_or_their_local_fallback(
        environment, monkeypatch, tmp_path, available):
    from tools.build_sc_links import build

    root = Path(__file__).parents[1]
    package = tmp_path / "resources/lib"
    package.mkdir(parents=True)
    if available:
        for path in (root / 'resources/lib/sc_browse.py', root / 'integration/sc_navigation.py'):
            (package / path.name).write_bytes(path.read_bytes())
    else:
        (package / "sc_navigation.py").write_text("SC_INTEGRATION_API = 0\nNavigationRecovery = None\n")
    monkeypatch.setitem(sys.modules, 'xbmcaddon', SimpleNamespace(
        Addon=lambda _: SimpleNamespace(getAddonInfo=lambda _: str(tmp_path))))
    for path, code in build(root).items():
        scope = {"__name__": "local_fallback"}
        exec(compile(code, path, "exec"), scope)
        name = "NavigationRecovery" if path.endswith("navigation.py") else "combined_history_response"
        assert scope[name].__module__ == (("_profile_sync_sc_navigation" if name == "NavigationRecovery"
                                           else "_profile_sync_sc_browse") if available else "local_fallback")


def test_missing_item_does_not_select_a_different_episode(environment):
    env = environment
    worker = interrupted_session(env)
    worker.restore()
    finish_menu(env, worker)
    env.context.folder = worker.state["checkpoint"]["folder"]
    env.context.items = [uri("/Play/123/36/9")]
    worker.restore()
    assert env.control.selected is None
    assert not worker.pending


@pytest.mark.parametrize(
    "window,folder,playing", [(10004, "", False), (10025, uri("/Other/456"), False), (12005, "", True)]
)
def test_restore_respects_user_activity(environment, window, folder, playing):
    env = environment
    worker = interrupted_session(env)
    env.context.window, env.context.folder = window, folder
    env.player.isPlayback = lambda: playing
    worker.restore()
    assert not worker.pending
    assert env.context.commands == []


def test_restore_waits_for_dialogs_and_times_out(environment):
    env = environment
    worker = interrupted_session(env)
    env.context.modal = True
    worker.restore()
    assert worker.pending and not env.context.commands
    env.context.now += 100
    worker.restore()
    assert not worker.pending


def test_restore_expires_after_directory_timeout(environment):
    env = environment
    worker = interrupted_session(env)
    worker.restore()
    env.context.now += 100
    worker.restore()
    assert not worker.pending


def test_own_playback_tracks_episode_changes(environment):
    env = environment
    worker = env.make()
    worker.capture()
    env.context.window, env.context.folder = 12005, ""
    env.player.is_my_plugin = True
    env.player.isPlayback = lambda: True
    env.player.my_id = 123
    env.player.item = {"info": {"season": 36, "episode": 9}}
    worker.capture()
    assert worker.state["checkpoint"]["item"] == "/Play/123/36/9"
    assert worker.state["checkpoint"]["active"]
    env.player.item["info"].update(season=37, episode=1)
    worker.capture()
    assert worker.state["checkpoint"]["item"] == "/Play/123/37/1"
    assert env.module.route_args(worker.state["checkpoint"]["folder"])["url"] == "/Catalogue/123/37"


@pytest.mark.parametrize("moved", [False, True])
def test_late_import_updates_only_untouched_automatic_selection(environment, monkeypatch, moved):
    env = environment
    latest = {'id': '123', 'url': '/FGet/123/36', 'resume_episode': '8', 'navigation_restore': '1'}
    monkeypatch.setattr(sc_episode_return, 'load_target', lambda state: dict(latest))
    env.context.folder = ''
    env.context.window = 10000
    worker = env.make()
    env.context.now = 4
    worker.restore()
    finish_menu(env, worker)
    env.context.folder = env.module.restoring_uri(worker.state['checkpoint']['folder'])
    worker.restore()
    assert env.control.selected == 2
    if moved:
        env.context.key = uri('/Play/123/36/7')
    latest.update(url='/FGet/123/37', resume_episode='2')
    env.context.properties['sc.profile.sync.episodes'] = 'updated'
    assert worker._after_import() is (not moved)
    assert len(env.context.commands) == (2 if moved else 3)
    if not moved:
        assert worker.state['checkpoint']['item'] == '/Play/123/37/2'
        assert env.context.commands[-1].endswith(',replace)')
        assert 'PlayMedia' not in env.context.commands[-1]


def test_replayed_resume_link_refreshes_only_the_same_season(monkeypatch):
    monkeypatch.setattr(sc_browse, 'current_visit', lambda show: (77, '2x7'))
    assert sc_browse.current_focus('/FGet/42/2', '3')['item'] == '/Play/42/2/7'
    assert sc_browse.current_focus('/FGet/42/1', '3')['item'] == '/Play/42/1/3'
    monkeypatch.setattr(sc_browse, 'current_visit', lambda show: (0, '2x1'))
    assert sc_browse.current_focus('/FGet/42/2', '3')['item'] == '/Play/42/2/3'


def test_fresh_visit_beats_rank_and_higher_episode():
    visits = {'1': (8, '4x14'), '2': (9, '2x3')}
    target = sc_episode_return.recent_target(['1', '2'], visits.get, {})
    assert target['id'] == '2' and target['resume_episode'] == '3'


@pytest.mark.parametrize("still_playing", [False, True])
def test_return_to_episode_list_after_automatic_playback(environment, still_playing):
    env = environment
    worker = env.make()
    worker.capture()
    original_folder = env.context.folder
    env.context.window, env.context.folder = 12005, ""
    env.player.is_my_plugin = True
    env.player.isPlayback = lambda: True
    env.player.my_id = 123
    env.player.item = {"info": {"season": 36}}
    for episode in (8, 9, 10):
        env.player.item["info"]["episode"] = episode
        worker.capture()

    env.context.window, env.context.folder = 10025, original_folder
    env.context.items = ["..", uri("/Play/123/36/10"), uri("/Play/123/36/8")]
    env.player.isPlayback = lambda: still_playing
    worker.capture()
    assert env.control.selected == 1
    assert worker.state["checkpoint"]["item"] == "/Play/123/36/10"
    assert not env.context.commands

    env.control.selected = None
    worker.capture()
    assert env.control.selected is None


@pytest.mark.parametrize("changed_folder", [False, True])
def test_playback_return_respects_new_navigation(environment, changed_folder):
    env = environment
    worker = env.make()
    worker.capture()
    original_folder = env.context.folder
    env.context.window, env.context.folder = 12005, ""
    env.player.is_my_plugin = True
    env.player.isPlayback = lambda: True
    env.player.my_id = 123
    env.player.item = {"info": {"season": 36, "episode": 10}}
    worker.capture()
    env.player.isPlayback = lambda: False

    env.context.window = 10025
    env.context.folder = uri("/FGet/123") if changed_folder else original_folder
    env.context.key = uri("/Play/123/36/8" if changed_folder else "/Play/123/36/7")
    env.context.items.append(uri("/Play/123/36/10"))
    worker.capture()
    assert env.control.selected is None
    assert not env.context.commands


def test_playback_return_replaces_an_old_season_without_autoplay(environment):
    env = environment
    worker = env.make()
    original_folder = uri("/FGet/123/36")
    env.context.folder = original_folder
    worker.capture()
    env.context.window, env.context.folder = 12005, ""
    env.player.is_my_plugin = True
    env.player.isPlayback = lambda: True
    env.player.my_id = 123
    env.player.item = {"info": {"season": 36, "episode": 8}}
    worker.capture()
    env.player.item["info"].update(season=37, episode=1)
    worker.capture()

    env.context.window, env.context.folder = 10025, original_folder
    worker.capture()
    assert not env.context.commands
    env.player.isPlayback = lambda: False
    worker.capture()
    command, = env.context.commands
    assert command.startswith('Container.Update("') and command.endswith('",replace)')
    assert env.module.route_args(command.split('"')[1]) == {
        "url": "/FGet/123/37", "resume_episode": "1", "navigation_restore": "1",
    }
    worker.capture()
    assert len(env.context.commands) == 1


def test_corrupt_state_does_not_prevent_addon_startup(environment):
    env = environment
    env.state_file.write_text("{broken")
    assert env.make().pending is False


@pytest.mark.parametrize(
    "folder",
    [
        "https://example.com/video",
        "plugin://other.addon/?url=2f",
        uri("/Play/123/36/8"),
        uri("/", action="cmd"),
        uri("/", action="play_url"),
    ],
)
def test_actionable_or_foreign_folder_is_not_restored(environment, folder):
    assert environment.module.safe_folder(folder) == ""


def test_restore_marker_does_not_contaminate_normal_folder(environment):
    module = environment.module
    original = uri("/Catalogue/123/36", title="Some show")
    restored = module.restoring_uri(original)
    assert module.route_args(restored)["navigation_restore"] == "1"
    assert module.canonical_uri(restored) == module.canonical_uri(original)


@pytest.mark.parametrize("restore,enabled,expected", [(True, True, False), (False, True, True), (False, False, False)])
@pytest.mark.skipif(not SOURCE, reason="Set SC_STORAGE_CANDIDATE to the matching SC common directory")
def test_existing_autoplay_is_only_suppressed_for_recovery(restore, enabled, expected):
    tree = ast.parse((RUN / "streamcinema.py").read_text(encoding="utf-8"))
    conditions = [
        node.test
        for node in ast.walk(tree)
        if isinstance(node, ast.If) and "navigation_restore" in ast.unparse(node.test)
        and "stream.autoplay.episode" in ast.unparse(node.test)
    ]
    assert len(conditions) == 1
    scope = {
        "get_setting_as_bool": lambda name: enabled,
        "xbmc": SimpleNamespace(Player=lambda: SimpleNamespace(isPlaying=lambda: False)),
        "self": SimpleNamespace(args={"navigation_restore": "1"} if restore else {}),
    }
    assert eval(compile(ast.Expression(conditions[0]), "<autoplay-condition>", "eval"), scope) is expected


def test_last_seen_focus_uses_exact_episode_and_preserves_parent_offset(environment):
    env = environment
    worker = env.make()
    env.context.folder = uri("/FGet/123/36", resume_episode="8")
    request = dict(route="/FGet/123/36", item="/Play/123/36/8", expires=15)
    env.context.properties[sc_browse.FOCUS_PROPERTY] = json.dumps(request)
    assert worker.focus_requested()
    assert env.control.selected == 2
    assert not env.context.commands
    assert sc_browse.FOCUS_PROPERTY not in env.context.properties


def test_last_seen_creates_parent_once_and_focuses_season(environment):
    env = environment
    worker = env.make()
    token = 'a' * 32
    window = sys.modules['xbmcgui'].Window(10000)
    args = {'resume_season': '36', 'resume_episode': '8', 'resume_token': token}
    assert sc_browse.request_season_entry('/FGet/123', args, window, now=env.context.now)
    env.context.folder = uri('/FGet/123', **args)
    assert worker.season_entry_requested()
    assert len(env.context.commands) == 1
    assert 'Container.Update(' in env.context.commands[0]
    assert sc_browse.SEASON_ENTRY_PROPERTY not in env.context.properties
    # Returning to exactly the same parent must not send Kodi back to the episode.
    assert not sc_browse.request_season_entry('/FGet/123', args, window, now=env.context.now)
    assert not worker.season_entry_requested()
    assert len(env.context.commands) == 1


def test_season_entry_waits_for_matching_parent_and_cancels_on_playback(environment):
    env = environment
    worker = env.make()
    token = 'b' * 32
    window = sys.modules['xbmcgui'].Window(10000)
    args = {'resume_season': '0', 'resume_episode': '2', 'resume_token': token}
    assert sc_browse.request_season_entry('/FGet/123', args, window, now=env.context.now)
    assert worker.season_entry_requested()
    assert not env.context.commands
    env.player.isPlayback = lambda: True
    assert not worker.season_entry_requested()
    assert sc_browse.SEASON_ENTRY_PROPERTY not in env.context.properties


def test_season_entry_cancels_if_user_leaves_before_transition(environment):
    env = environment
    worker = env.make()
    window = sys.modules['xbmcgui'].Window(10000)
    args = {'resume_season': '2', 'resume_episode': '3', 'resume_token': 'c' * 32}
    assert sc_browse.request_season_entry('/FGet/123', args, window, now=env.context.now)
    env.context.now += 4
    assert not worker.season_entry_requested()
    assert not env.context.commands
    assert sc_browse.SEASON_ENTRY_PROPERTY not in env.context.properties


def test_focus_never_navigates_to_another_folder_or_starts_playback(environment):
    env = environment
    worker = env.make()
    request = dict(route="/FGet/123/36", item="/Play/123/36/8", expires=15)
    env.context.properties[sc_browse.FOCUS_PROPERTY] = json.dumps(request)
    assert not worker.focus_requested()
    assert env.control.selected is None
    env.context.now = 16
    assert not worker.focus_requested()
    assert not env.context.commands
    assert sc_browse.FOCUS_PROPERTY not in env.context.properties


def test_focus_request_cannot_interrupt_video(environment):
    env = environment
    worker = env.make()
    env.player.isPlayback = lambda: True
    env.context.properties[sc_browse.FOCUS_PROPERTY] = json.dumps(
        dict(route="/FGet/123/36", item="/Play/123/36/8", expires=15)
    )
    assert not worker.focus_requested()
    assert env.control.selected is None
    assert not env.context.commands


def test_catalog_playback_alias_uses_the_stable_history_id(environment):
    uri_alias = uri("/Play/m_example/36/8", id="123")
    assert environment.module.item_key(uri_alias) == "/Play/123/36/8"


def test_last_seen_focus_recognizes_catalog_alias_and_parent_offset(environment):
    env = environment
    worker = env.make()
    env.context.folder = uri("/FGet/123/36", resume_episode="8")
    env.context.items[2] = uri("/Play/m_example/36/8", id="123")
    env.context.properties[sc_browse.FOCUS_PROPERTY] = json.dumps(
        dict(route="/FGet/123/36", item="/Play/123/36/8", expires=15)
    )
    assert worker.focus_requested()
    assert env.control.selected == 2
    assert not env.context.commands


def test_main_menu_does_not_replace_durable_episode_target(environment):
    env = environment
    worker = env.make()
    worker.capture()
    env.context.folder, env.context.key = uri('/'), uri('/Catalogue')
    worker.capture()
    assert worker.state['episode']['item'] == '/Play/123/36/8'
    worker.run()
    env.context.pid += 1
    assert env.make().pending


def test_wake_reopens_the_last_episode_from_another_addon_page(environment):
    env = environment
    worker = env.make()
    worker.capture()
    env.context.folder, env.context.key = uri('/Other/456'), uri('/FGet/456')
    worker.capture()
    env.monitor.navigation_wake = 1
    worker.lifecycle()
    worker.restore()
    assert worker.pending and len(env.context.commands) == 1
    assert 'PlayMedia' not in env.context.commands[0]


def test_wake_does_not_interrupt_an_active_player(environment):
    env = environment
    worker = env.make()
    worker.capture()
    env.player.isPlayback = lambda: True
    env.monitor.navigation_wake = 1
    worker.lifecycle()
    assert not worker.pending and not env.context.commands


def test_android_interpreter_resume_rearms_episode_return(environment):
    env = environment
    worker = env.make()
    worker.capture()
    env.context.now += 25
    worker.lifecycle()
    assert worker.pending


def test_leaving_addon_rearms_fresh_entry_without_changing_episode(environment):
    env = environment
    worker = env.make()
    worker.capture()
    env.context.properties[sc_episode_return.INSIDE_PROPERTY] = '1'
    assert env.context.properties[sc_episode_return.INSIDE_PROPERTY] == '1'
    env.context.window, env.context.folder = 10000, ''
    worker.capture()
    assert sc_episode_return.INSIDE_PROPERTY not in env.context.properties
    assert worker.state['episode']['item'] == '/Play/123/36/8'


def test_capture_does_not_consume_a_fresh_root_entry_before_the_plugin(environment):
    env = environment
    worker = env.make()
    env.context.folder, env.context.key = uri('/'), uri('/Catalogue')
    worker.capture()
    assert sc_episode_return.INSIDE_PROPERTY not in env.context.properties


def test_stale_season_labels_during_window_activation_do_not_consume_entry(environment):
    env = environment
    worker = env.make()
    worker.capture()
    assert sc_episode_return.INSIDE_PROPERTY not in env.context.properties


def test_fresh_entry_waits_for_directory_completion_before_navigation(environment):
    env = environment
    worker = env.make()
    env.context.folder = uri('/')
    env.context.properties[sc_episode_return.REQUEST_PROPERTY] = json.dumps({'target': {'id': '123', 'url': '/FGet/123/36', 'resume_episode': '8'}, 'expires': 90})
    env.context.updating = True
    assert worker.entry_requested() and not worker.pending
    env.context.updating = False
    assert worker.entry_requested() and worker.pending
    assert not env.context.commands
    worker.restore()
    assert len(env.context.commands) == 1
    assert env.context.commands[0] == 'Container.Update("%s")' % env.module.restoring_uri(
        worker.state['checkpoint']['folder'])
    assert env.context.properties[sc_episode_return.INSIDE_PROPERTY] == '1'
    assert worker.menu_origin is None


@pytest.mark.parametrize('playing,expires', [(True, 90), (False, -1)])
def test_entry_request_cannot_interrupt_video_or_run_after_expiry(environment, playing, expires):
    env = environment
    worker = env.make()
    env.player.isPlayback = lambda: playing
    env.context.properties[sc_episode_return.REQUEST_PROPERTY] = json.dumps({'target': {'id': '123', 'url': '/FGet/123/36', 'resume_episode': '8'}, 'expires': expires})
    assert not worker.entry_requested() and not worker.pending
    assert not env.context.commands


def test_transient_failure_retries_same_folder_then_selects_episode(environment):
    env = environment
    worker = interrupted_session(env)
    worker.restore()
    finish_menu(env, worker)
    env.context.folder = worker.state["checkpoint"]["folder"]
    env.context.items = []
    env.context.properties[env.module.RETRY_PROPERTY] = env.module.route_args(worker.state["checkpoint"]["folder"])["url"]
    worker.restore()
    assert worker.pending and len(env.context.commands) == 2
    assert len(env.context.notifications) == 1
    env.context.now += 14
    worker.restore()
    assert len(env.context.commands) == 2
    env.context.now += 1
    worker.restore()
    assert env.context.commands[-1] == "Container.Refresh"
    env.context.items = [uri("/Play/123/36/8")]
    worker.restore()
    assert env.control.selected == 0 and not worker.pending


@pytest.mark.parametrize("playing,folder", [(True, None), (False, uri("/Other/456"))])
def test_transient_retry_stops_for_playback_or_navigation(environment, playing, folder):
    env = environment
    worker = interrupted_session(env)
    worker.restore()
    finish_menu(env, worker)
    env.context.folder = worker.state["checkpoint"]["folder"]
    env.context.properties[env.module.RETRY_PROPERTY] = env.module.route_args(worker.state["checkpoint"]["folder"])["url"]
    worker.restore()
    env.player.isPlayback = lambda: playing
    if folder is not None:
        env.context.folder = folder
    env.context.now += 60
    worker.restore()
    assert not worker.pending
    assert len(env.context.commands) == 2
    assert env.module.RETRY_PROPERTY not in env.context.properties


def test_transient_retries_are_bounded_and_notify_once(environment):
    env = environment
    worker = interrupted_session(env)
    worker.restore()
    finish_menu(env, worker)
    env.context.folder = worker.state["checkpoint"]["folder"]
    env.context.items = []
    for delay in worker.RETRY_DELAYS:
        env.context.properties[env.module.RETRY_PROPERTY] = env.module.route_args(worker.state["checkpoint"]["folder"])["url"]
        worker.restore()
        env.context.now += delay
        worker.restore()
    env.context.properties[env.module.RETRY_PROPERTY] = env.module.route_args(worker.state["checkpoint"]["folder"])["url"]
    worker.restore()
    assert not worker.pending
    assert len(env.context.commands) == 2 + len(worker.RETRY_DELAYS)
    assert len(env.context.notifications) == 2


def test_webshare_stop_returns_only_from_its_own_result_folder(environment):
    env = environment
    worker = env.make()
    origin = 'plugin://plugin.video.sc.websharebridge/?action=episode&show=Example'
    env.context.folder = origin
    env.context.properties['sc.webshare.origin'] = origin
    env.context.properties['SC:selected'] = json.dumps({'provider':'webshare'})
    assert sc_episode_return.request_webshare_stop(env.module.xbmcgui.Window(10000),
        {'info':{'season':36,'episode':8}}, '123', now=env.context.now)
    assert worker.entry_requested() and not worker.pending
    env.context.now += 2
    assert worker.entry_requested() and worker.pending
    worker.restore()
    assert len(env.context.commands)==1 and 'Container.Update(' in env.context.commands[0]
    env.context.folder = env.module.restoring_uri(worker.state['checkpoint']['folder'])
    env.context.items = [uri('/Play/123/36/8')]
    worker.restore()
    assert env.control.selected == 0 and not worker.pending


def test_webshare_stop_does_not_steal_user_navigation(environment):
    env = environment
    worker = env.make()
    origin = 'plugin://plugin.video.sc.websharebridge/?action=episode&show=Example'
    env.context.properties['sc.webshare.origin'] = origin
    env.context.properties['SC:selected'] = json.dumps({'provider':'webshare'})
    sc_episode_return.request_webshare_stop(env.module.xbmcgui.Window(10000),
        {'info':{'season':36,'episode':8}}, '123', now=env.context.now)
    env.context.folder = uri('/Other/456')
    env.context.now += 2
    assert not worker.entry_requested()
    assert not worker.pending and not env.context.commands


def test_missing_episode_returns_to_the_selected_webshare_result(environment):
    env = environment
    worker = env.make()
    origin = 'plugin://plugin.video.sc.websharebridge/?action=episode&show=Example&season=36&episode=19&sc_id=123'
    selected = 'plugin://plugin.video.sc.websharebridge/?action=play&ident=abc123&name=Example.mkv&size=100&sc_id=123&show=Example&season=36&episode=19'
    env.context.folder = origin
    env.context.properties.update({'sc.webshare.origin':origin, 'sc.webshare.item':selected,
                                   'SC:selected':json.dumps({'provider':'webshare'})})
    assert sc_episode_return.request_webshare_stop(env.module.xbmcgui.Window(10000),
        {'info':{'season':36,'episode':19}}, '123', now=env.context.now)
    env.context.now += 2
    assert worker.entry_requested()
    worker.restore()
    env.context.folder = env.module.restoring_uri(worker.state['checkpoint']['folder'])
    env.context.items = ['..', uri('/Play/123/36/18')]
    worker.restore()
    assert worker.webshare_fallback_active and origin in env.context.commands[-1]
    env.context.folder = origin
    env.context.items = ['..', 'other', selected]
    worker.restore()
    assert env.control.selected == 2 and not worker.pending


def test_webshare_fallback_rejects_wrong_episode_or_unsafe_uri():
    origin = 'plugin://plugin.video.sc.websharebridge/?action=episode&show=Example&season=36&episode=19&sc_id=123'
    selected = 'plugin://plugin.video.sc.websharebridge/?action=play&ident=abc&sc_id=123&show=Example&season=36&episode=19'
    assert sc_episode_return.valid_webshare_result(origin, selected, '123', 36, 19)
    assert not sc_episode_return.valid_webshare_result(origin, selected.replace('episode=19', 'episode=20'), '123', 36, 19)
    assert not sc_episode_return.valid_webshare_result(origin + '\")', selected, '123', 36, 19)


def test_background_navigation_uses_queued_gui_queries_and_skips_control_zero(environment):
    env = environment
    worker = env.make()
    env.context.focus_id = 0
    worker.capture()
    assert not any("Control.IsVisible(0)" in str(q) for q in env.context.gui_queries)
    env.context.focus_id = 55
    worker.capture()
    assert worker.state["checkpoint"]["item"] == "/Play/123/36/8"
    assert any("ListItem.FileNameAndPath" in q["params"].get("labels", [])
               for q in env.context.gui_queries)


def test_gui_shutdown_does_not_fall_back_to_direct_list_reads(environment):
    env = environment
    worker = env.make()
    worker.capture()
    snapshot = json.dumps(worker.state)
    env.context.gui_unavailable = True
    with pytest.raises(RuntimeError, match="temporarily unavailable"):
        worker.capture()
    assert json.dumps(worker.state) == snapshot
