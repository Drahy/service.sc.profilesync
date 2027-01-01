# -*- coding: utf-8 -*-
"""Restore Stream Cinema episode selection on startup, reentry and wake."""

import json
import os
import re
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import xbmc
import xbmcgui
import xbmcvfs

from resources.lib.constants import ADDON, ADDON_ID
from resources.lib.common.logger import debug
from resources.lib.common import resume_browse
from resources.lib.common import episode_return


RESTORE_PARAMETER = 'navigation_restore'
SC_INTEGRATION_API = 1
VIDEO_WINDOW = 10025
FULLSCREEN_VIDEO = 12005
RETRY_PROPERTY = 'SC.navigation.restore.transient'


def gui_info(method, argument, names):
    # Kodi's application messenger resolves these on its GUI thread. Direct
    # getInfoLabel calls from this worker can race with the native video list.
    request = {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': {argument: names}}
    result = json.loads(xbmc.executeJSONRPC(json.dumps(request))).get('result')
    if not isinstance(result, dict) or any(name not in result for name in names):
        raise RuntimeError('Kodi GUI information is temporarily unavailable')
    return result


def gui_labels(*names):
    return gui_info('XBMC.GetInfoLabels', 'labels', names)


def gui_label(name):
    return gui_labels(name)[name]


def gui_condition(name):
    return gui_info('XBMC.GetInfoBooleans', 'booleans', (name,))[name]


def route_args(uri):
    parts = urlsplit(uri)
    if parts.scheme != 'plugin' or parts.netloc != ADDON_ID:
        return {}
    result = {}
    for key, value in parse_qsl(parts.query):
        try:
            value = bytes.fromhex(value).decode('utf-8')
        except (ValueError, UnicodeError):
            pass
        result[key] = value
    return result


def canonical_uri(uri):
    if not isinstance(uri, str) or any(char in uri for char in ('"', '\r', '\n')):
        return ''
    parts = urlsplit(uri)
    if parts.scheme != 'plugin' or parts.netloc != ADDON_ID:
        return ''
    query = [(key, value) for key, value in parse_qsl(parts.query) if key != RESTORE_PARAMETER]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(sorted(query)), ''))


def safe_folder(uri):
    uri = canonical_uri(uri)
    if not uri:
        return ''
    args = route_args(uri)
    route = args.get('url', '/')
    if not route.startswith('/') or route.startswith('/Play/'):
        return ''
    if args.get('action') in ('cmd', 'play', 'play_url', 'force_select_stream'):
        return ''
    return uri


def restoring_uri(uri):
    parts = urlsplit(safe_folder(uri))
    if not parts.scheme:
        return ''
    query = parse_qsl(parts.query) + [(RESTORE_PARAMETER, '1'.encode('utf-8').hex())]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ''))


def is_menu(uri):
    """A Last Seen action can also have url=/, but it is a child directory."""
    folder = safe_folder(uri)
    if not folder or urlsplit(folder).path not in ('', '/'):
        return False
    args = route_args(folder)
    return args.get('url', '/') == '/' and not (set(args) - {'url'})


MENU_URI = restoring_uri(episode_return.folder_uri({'url': '/'}))


def item_key(uri):
    canonical = canonical_uri(uri)
    if not canonical:
        return ''
    args = route_args(canonical)
    route = args.get('url', '')
    if re.fullmatch(r'/Play/\d+(?:/\d+/\d+)?', route):
        return route
    alias = re.fullmatch(r'/Play/[A-Za-z0-9_-]+(/\d+/\d+)?', route)
    if alias and str(args.get('id', '')).isdigit():
        return '/Play/' + str(args['id']) + (alias.group(1) or '')
    return canonical


class NavigationRecovery:
    START_DELAY = 3
    RESTORE_TIMEOUT = 90
    RETRY_DELAYS = (15, 30, 60, 120, 120)

    def __init__(self, monitor, player):
        self.monitor = monitor
        self.player = player
        profile = xbmcvfs.translatePath(ADDON.getAddonInfo('profile'))
        os.makedirs(profile, exist_ok=True)
        self.filename = os.path.join(profile, 'navigation-state.json')
        self.state = self._read()
        previous = self.state.get('session', {})
        checkpoint = self.state.get('checkpoint', {})
        target = episode_return.load_target(self.state)
        interrupted = previous.get('clean') is False and checkpoint.get('active')
        self.pending = bool((interrupted or target) and previous.get('pid') != os.getpid()
                            and not previous.get('restoring')
                            and (target or safe_folder(checkpoint.get('folder', ''))))
        if self.pending and target:
            self.state['checkpoint'] = self._target_checkpoint(target)
        self.started = time.monotonic()
        self.issued = False
        self.menu_origin = None
        self.deadline = None
        self.retry_count = 0
        self.retry_at = None
        self.retry_in_flight = False
        self.webshare_origin = None
        self.webshare_fallback = None
        self.webshare_fallback_active = False
        self.playback_origin = None
        self.force_entry = False
        self.sync_guard = None
        self.sync_revision = self._revision()
        self.wake_serial = getattr(monitor, 'navigation_wake', 0)
        self.sleeping = monitor.is_DPMS or monitor.is_screensaver
        self.last_tick = time.time()
        self.state['session'] = {'pid': os.getpid(), 'clean': False, 'restoring': False}
        self._save()

    def _target_checkpoint(self, target):
        previous = self.state.get('episode') or self.state.get('checkpoint', {})
        return {'folder': canonical_uri(episode_return.folder_uri(target)),
                'item': '/Play/%s/%s/%s' % (target['id'], target['url'].rsplit('/', 1)[-1], target['resume_episode']),
                'control': previous.get('control', 50), 'active': True}

    @staticmethod
    def _revision():
        return xbmcgui.Window(10000).getProperty('sc.profile.sync.episodes')

    def _after_import(self):
        """Correct an early startup choice only while it is still untouched."""
        if not self.sync_guard:
            return False
        folder, item, deadline = self.sync_guard
        if (time.monotonic() > deadline or self.player.isPlayback()
                or xbmcgui.getCurrentWindowId() != VIDEO_WINDOW):
            self.sync_guard = None
            return False
        if gui_condition('Container.IsUpdating') or gui_condition('System.HasModalDialog'):
            return False
        labels = gui_labels('Container.FolderPath', 'ListItem.FileNameAndPath')
        if (safe_folder(labels['Container.FolderPath']) != folder
                or item_key(labels['ListItem.FileNameAndPath']) != item):
            self.sync_guard = None
            return False
        revision = self._revision()
        if not revision or revision == self.sync_revision:
            return False
        self.sync_revision = revision
        target = episode_return.load_target(self.state)
        if not target:
            return False
        updated = self._target_checkpoint(target)
        if updated['item'] == item:
            return False
        self.sync_guard = None
        self.state['checkpoint'] = updated
        self.pending, self.issued, self.force_entry = True, False, True
        self.started = time.monotonic() - self.START_DELAY
        self.restore(replace_origin=folder)
        return True

    def _read(self):
        try:
            with open(self.filename, encoding='utf-8') as source:
                state = json.load(source)
            if (isinstance(state, dict) and state.get('version') == 1
                    and isinstance(state.get('session'), dict) and isinstance(state.get('checkpoint'), dict)):
                old_item = state['checkpoint'].get('item', '')
                if isinstance(old_item, str) and old_item.startswith('plugin://'):
                    state['checkpoint']['item'] = item_key(old_item)
                return state
        except (OSError, ValueError, TypeError):
            pass
        return {'version': 1, 'checkpoint': {}}

    def _save(self):
        temporary = self.filename + '.tmp'
        with open(temporary, 'w', encoding='utf-8') as output:
            json.dump(self.state, output, ensure_ascii=False, sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, self.filename)

    def _update(self, checkpoint):
        changed = self.state.get('checkpoint') != checkpoint
        if episode_return.EPISODE.fullmatch(checkpoint.get('item', '')):
            if self.state.get('episode') != checkpoint:
                self.state['episode'] = dict(checkpoint)
                changed = True
        if changed:
            self.state['checkpoint'] = checkpoint
            self._save()

    def lifecycle(self):
        sleeping = self.monitor.is_DPMS or self.monitor.is_screensaver
        serial = getattr(self.monitor, 'navigation_wake', 0)
        now = time.time()
        # Android can suspend the interpreter without a Kodi DPMS announcement.
        woke = serial != self.wake_serial or (self.sleeping and not sleeping) or now - self.last_tick > 15
        self.wake_serial, self.sleeping, self.last_tick = serial, sleeping, now
        if not woke or sleeping:
            return
        self.menu_origin = None
        self.sync_guard = None
        self.sync_revision = self._revision()
        xbmcgui.Window(10000).clearProperty(episode_return.INSIDE_PROPERTY)
        if self.player.isPlayback():
            return
        target = episode_return.load_target(self.state)
        if target:
            self.state['checkpoint'] = self._target_checkpoint(target)
            self.pending, self.issued, self.force_entry = True, False, True
            self.retry_at, self.retry_count = None, 0
            xbmcgui.Window(10000).clearProperty(RETRY_PROPERTY)
            self.started = time.monotonic() - self.START_DELAY

    @staticmethod
    def _list_control(window, preferred=None):
        try:
            focused = window.getFocusId()
        except RuntimeError:
            focused = None
        for identifier in dict.fromkeys([focused, preferred]):
            if not isinstance(identifier, int) or identifier <= 0:
                continue
            try:
                control = window.getControl(identifier)
                if hasattr(control, 'selectItem') and gui_condition('Control.IsVisible(%s)' % identifier):
                    return identifier, control
            except (RuntimeError, TypeError):
                pass
        return None, None

    @staticmethod
    def _list_size(identifier):
        labels = ('Container(%s).NumAllItems' % identifier, 'Container(%s).NumItems' % identifier)
        values = gui_labels(*labels)
        return int(values[labels[0]] or values[labels[1]] or '0')

    @staticmethod
    def _list_paths(identifier, size):
        # Keep scans short enough for the GUI to continue rendering between batches.
        template = 'Container(%s).ListItemAbsolute(%%s).FileNameAndPath' % identifier
        for start in range(0, size + 1, 24):
            labels = tuple(template % index for index in range(start, min(start + 24, size + 1)))
            values = gui_labels(*labels)
            for index, name in enumerate(labels, start):
                yield index, values[name]

    def _episode_index(self, identifier, item, size):
        for index, uri in self._list_paths(identifier, size):
            if item_key(uri) == item:
                return index
        return None

    def _return_from_playback(self, folder, selected, checkpoint, window, identifier, control, playing):
        origin = self.playback_origin
        if not origin:
            return False
        original_folder, original_item, first_played = origin
        target = checkpoint.get('item', '')
        if (folder != original_folder or selected not in (original_item, first_played)
                or target.rsplit('/', 2)[0] != first_played.rsplit('/', 2)[0]):
            self.playback_origin = None
            return False
        if target == selected:
            # The list can appear briefly while Kodi replaces one video with the next.
            # Keep the origin until the selection moves or the user leaves the list.
            return False
        if gui_condition('System.HasModalDialog'):
            return True
        if checkpoint['folder'] == folder:
            index = self._episode_index(identifier, target, self._list_size(identifier))
            if index is not None:
                window.setFocusId(identifier)
                control.selectItem(index)
                self.playback_origin = None
                return True
        elif playing:
            # Opening a different season can load the catalogue. Wait for Stop.
            return True
        else:
            route = route_args(checkpoint['folder']).get('url', '')
            episode = target.rsplit('/', 1)[-1]
            focus = resume_browse.focus_request(route, episode)
            if focus and focus['item'] == target:
                self.playback_origin = None
                uri = episode_return.folder_uri({'url': route, 'resume_episode': episode,
                                                'navigation_restore': '1'})
                xbmc.executebuiltin('Container.Update("%s",replace)' % uri)
                return True
        self.playback_origin = None
        return False

    def capture(self):
        if self.monitor.is_DPMS or self.monitor.is_screensaver:
            return
        checkpoint = dict(self.state.get('checkpoint', {}))
        window_id = xbmcgui.getCurrentWindowId()
        home = xbmcgui.Window(10000)
        playing = self.player.isPlayback()
        folder = safe_folder(gui_label('Container.FolderPath')) if window_id == VIDEO_WINDOW else ''
        # Only the plugin invocation marks entry. During window activation Kodi
        # can still expose the previous season before the new root request runs.
        if not folder and not (self.player.is_my_plugin and playing):
            home.clearProperty(episode_return.INSIDE_PROPERTY)
        if window_id == VIDEO_WINDOW:
            updating = gui_condition('Container.IsUpdating')
            if self.playback_origin and not updating and folder != self.playback_origin[0]:
                self.playback_origin = None
            if folder and not updating:
                window = xbmcgui.Window(VIDEO_WINDOW)
                identifier, control = self._list_control(window, checkpoint.get('control'))
                if control is not None:
                    # Native media containers do not populate Python ControlList.vecItems.
                    position_label = 'Container(%s).CurrentItem' % identifier
                    labels = gui_labels('Container.FolderPath', position_label, 'ListItem.FileNameAndPath')
                    if safe_folder(labels['Container.FolderPath']) != folder:
                        return
                    position = labels[position_label]
                    key = item_key(labels['ListItem.FileNameAndPath'])
                    if key:
                        if self._return_from_playback(folder, key, checkpoint, window, identifier, control, playing):
                            return
                        self._update({'folder': folder, 'item': key, 'index': position,
                                      'control': identifier, 'active': True})
                        return
        elif window_id != FULLSCREEN_VIDEO:
            self.playback_origin = None
        if self.player.is_my_plugin and playing:
            info = (self.player.item or {}).get('info', {})
            show, season, episode = self.player.my_id, info.get('season'), info.get('episode')
            previous = episode_return.EPISODE.fullmatch(checkpoint.get('item', ''))
            if previous and show is not None and season is not None and episode is not None:
                old_show, old_season, _ = previous.groups()
                if str(show) == old_show:
                    played = '/Play/%s/%s/%s' % (show, season, episode)
                    if (window_id == FULLSCREEN_VIDEO and not self.playback_origin
                            and checkpoint.get('active') and str(season) == old_season
                            and episode_return.EPISODE.fullmatch(played)):
                        self.playback_origin = (checkpoint['folder'], checkpoint['item'], played)
                    if str(season) != old_season:
                        # Only infer a new season from the exact observed show/season route.
                        folder_parts = urlsplit(checkpoint['folder'])
                        values = parse_qsl(folder_parts.query)
                        route = urlsplit(route_args(checkpoint['folder']).get('url', ''))
                        suffix = '/%s/%s' % (old_show, old_season)
                        if route.path.endswith(suffix):
                            updated_route = route._replace(path=route.path[:-len(old_season)] + str(season)).geturl()
                            values = [(key, updated_route.encode('utf-8').hex() if key == 'url' else value)
                                      for key, value in values]
                            checkpoint['folder'] = urlunsplit((folder_parts.scheme, folder_parts.netloc,
                                                              folder_parts.path, urlencode(values), ''))
                        else:
                            return
                    checkpoint['item'] = played
            if checkpoint:
                checkpoint['active'] = True
                self._update(checkpoint)
            return
        if window_id != FULLSCREEN_VIDEO and not folder:
            if checkpoint.get('active'):
                checkpoint['active'] = False
                self._update(checkpoint)

    def _finish_restore(self):
        self.menu_origin = None
        xbmcgui.Window(10000).clearProperty(RETRY_PROPERTY)
        self.retry_at = None
        self.retry_count = 0
        self.retry_in_flight = False
        self.webshare_origin = None
        self.webshare_fallback = None
        self.webshare_fallback_active = False
        self.pending = False
        self.state['session']['restoring'] = False
        self._save()

    def entry_requested(self):
        home = xbmcgui.Window(10000)
        raw = home.getProperty(episode_return.REQUEST_PROPERTY)
        if not raw:
            return False
        try:
            data = json.loads(raw)
            target = data['target']
            focus = resume_browse.focus_request(target['url'], target['resume_episode'])
            if (not focus or str(target['id']) != focus['item'].split('/')[2]
                    or float(data['expires']) < time.time()):
                raise ValueError('Expired or invalid episode entry')
            if data.get('source') == 'webshare-stop' and time.time() < float(data.get('not_before', 0)):
                return True
            if self.player.isPlayback():
                if data.get('source') == 'webshare-stop':
                    return True
                raise ValueError('Playback is active')
            target = {'id': str(target['id']), 'url': focus['route'],
                      'resume_episode': target['resume_episode'], 'navigation_restore': '1'}
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            if isinstance(locals().get('data'), dict) and data.get('source') == 'webshare-stop':
                xbmc.log('[SC navigation] Webshare return invalid: ' + type(error).__name__ + ' ' + str(error), xbmc.LOGINFO)
            home.clearProperty(episode_return.REQUEST_PROPERTY)
            return False
        if self.monitor.is_DPMS or self.monitor.is_screensaver or gui_condition('Container.IsUpdating'):
            return True
        window = xbmcgui.getCurrentWindowId()
        folder = gui_label('Container.FolderPath')
        webshare_return = (data.get('source') == 'webshare-stop'
                           and folder == data.get('origin')
                           and folder.startswith('plugin://plugin.video.sc.websharebridge/'))
        if data.get('source') == 'webshare-stop' and window == 12005:
            return True
        if data.get('source') == 'webshare-stop' and (window != VIDEO_WINDOW or not webshare_return):
            xbmc.log('[SC navigation] Webshare return cancelled: window=%s origin_matches=%s' % (window, webshare_return), xbmc.LOGINFO)
            home.clearProperty(episode_return.REQUEST_PROPERTY)
            return False
        if window not in (10000, VIDEO_WINDOW) or (window == VIDEO_WINDOW and folder.startswith('plugin://') and not safe_folder(folder) and not webshare_return):
            home.clearProperty(episode_return.REQUEST_PROPERTY)
            return False
        home.clearProperty(episode_return.REQUEST_PROPERTY)
        self.menu_origin = None
        self.sync_guard = None
        self.sync_revision = self._revision()
        self.state['checkpoint'] = self._target_checkpoint(target)
        self.webshare_origin = folder if webshare_return else None
        selected = data.get('selected_item', '')
        season = int(target['url'].rsplit('/', 1)[-1])
        episode = int(target['resume_episode'])
        self.webshare_fallback = ((folder, selected) if webshare_return and
                                  episode_return.valid_webshare_result(folder, selected, target['id'], season, episode) else None)
        if webshare_return:
            xbmc.log('[SC navigation] Webshare return accepted', xbmc.LOGINFO)
        self.pending, self.issued, self.force_entry = True, False, True
        self.retry_at, self.retry_count = None, 0
        home.clearProperty(RETRY_PROPERTY)
        self.started = time.monotonic() - self.START_DELAY
        # Let the root directory finish before posting the new window request.
        return True

    def focus_requested(self):
        home = xbmcgui.Window(10000)
        raw = home.getProperty(resume_browse.FOCUS_PROPERTY)
        if not raw:
            return False
        try:
            request = json.loads(raw)
            expected = resume_browse.focus_request(request['route'], request['item'].rsplit('/', 1)[-1])
            if (not expected or expected['item'] != request['item']
                    or float(request['expires']) < time.time() or self.player.isPlayback()):
                home.clearProperty(resume_browse.FOCUS_PROPERTY)
                return False
        except (ValueError, TypeError, KeyError, AttributeError):
            home.clearProperty(resume_browse.FOCUS_PROPERTY)
            return False
        if xbmcgui.getCurrentWindowId() != VIDEO_WINDOW or gui_condition('Container.IsUpdating'):
            return False
        current = safe_folder(gui_label('Container.FolderPath'))
        if urlsplit(route_args(current).get('url', '')).path != expected['route']:
            return False
        window = xbmcgui.Window(VIDEO_WINDOW)
        identifier, control = self._list_control(window)
        if control is None:
            return False
        size = self._list_size(identifier)
        if not size:
            return False
        index = self._episode_index(identifier, expected['item'], size)
        if index is not None:
            window.setFocusId(identifier)
            control.selectItem(index)
        home.clearProperty(resume_browse.FOCUS_PROPERTY)
        return index is not None

    def restore(self, replace_origin=None):
        now = time.monotonic()
        if self.monitor.is_DPMS or self.monitor.is_screensaver:
            return
        if now - self.started < self.START_DELAY:
            return
        if self.player.isPlayback():
            self._finish_restore()
            return
        if gui_condition('System.HasModalDialog') or gui_condition('Container.IsUpdating'):
            if now - self.started > self.RESTORE_TIMEOUT:
                self._finish_restore()
            return
        if self.webshare_fallback_active:
            self._restore_webshare_result(now)
            return
        checkpoint = self.state['checkpoint']
        window_id = xbmcgui.getCurrentWindowId()
        raw_folder = gui_label('Container.FolderPath')
        current = safe_folder(raw_folder)
        if not self.issued:
            if replace_origin and (window_id != VIDEO_WINDOW or current != replace_origin):
                self._finish_restore()
                return
            if self.webshare_origin and raw_folder != self.webshare_origin:
                self._finish_restore()
                return
            foreign = raw_folder.startswith('plugin://') and not current and raw_folder != self.webshare_origin
            if (window_id not in (10000, VIDEO_WINDOW) or foreign
                    or (not self.force_entry and current and route_args(current).get('url', '/') != '/')):
                self._finish_restore()
                return
            if not self.webshare_origin and route_args(checkpoint['folder']).get('resume_episode'):
                # The first network import may complete during the startup delay.
                self.sync_revision = self._revision()
                latest = episode_return.load_target(self.state)
                if latest:
                    checkpoint = self.state['checkpoint'] = self._target_checkpoint(latest)
            self.state['session']['restoring'] = True
            self._save()
            self.issued = True
            self.deadline = now + self.RESTORE_TIMEOUT
            if (self.webshare_origin or replace_origin) and window_id == VIDEO_WINDOW:
                xbmc.executebuiltin('Container.Update("%s",replace)' % restoring_uri(checkpoint['folder']))
            elif is_menu(checkpoint['folder']):
                xbmc.executebuiltin('ActivateWindow(videos,"%s",return)' % restoring_uri(checkpoint['folder']))
            elif window_id == VIDEO_WINDOW and is_menu(current):
                # A fresh entry already has the addon root on Kodi's stack.
                # Back reloads that root with the initial redirect consumed.
                xbmcgui.Window(10000).setProperty(episode_return.INSIDE_PROPERTY, '1')
                xbmc.executebuiltin('Container.Update("%s")' % restoring_uri(checkpoint['folder']))
            else:
                # Kodi's return flag returns to the previous window. Establish a
                # real SC parent first, then push the restored list on its stack.
                self.menu_origin = (window_id, raw_folder)
                xbmc.executebuiltin('ActivateWindow(videos,"%s",return)' % MENU_URI)
            return
        if self.menu_origin is not None:
            if now > self.deadline:
                self._finish_restore()
                return
            if window_id == VIDEO_WINDOW and is_menu(raw_folder) and route_args(raw_folder).get(RESTORE_PARAMETER) == '1':
                self.menu_origin = None
                self.deadline = now + self.RESTORE_TIMEOUT
                xbmcgui.Window(10000).setProperty(episode_return.INSIDE_PROPERTY, '1')
                xbmc.executebuiltin('Container.Update("%s")' % restoring_uri(checkpoint['folder']))
            elif ((window_id, raw_folder) != self.menu_origin
                  and not (window_id == VIDEO_WINDOW and (not raw_folder or is_menu(raw_folder)))):
                self._finish_restore()
            return
        if self.retry_at is not None or xbmcgui.Window(10000).getProperty(RETRY_PROPERTY):
            home = xbmcgui.Window(10000)
            failed_route = home.getProperty(RETRY_PROPERTY)
            expected_route = route_args(checkpoint['folder']).get('url', '/')
            if window_id != VIDEO_WINDOW or current != checkpoint['folder']:
                self._finish_restore()
                return
            if failed_route:
                self.retry_in_flight = False
                home.clearProperty(RETRY_PROPERTY)
                if failed_route != expected_route:
                    self._finish_restore()
                    return
                if self.retry_count >= len(self.RETRY_DELAYS):
                    xbmcgui.Dialog().notification('Stream Cinema', __import__('xbmcaddon').Addon('service.sc.profilesync').getLocalizedString(30009))
                    self._finish_restore()
                    return
                if self.retry_count == 0:
                    xbmcgui.Dialog().notification('Stream Cinema', __import__('xbmcaddon').Addon('service.sc.profilesync').getLocalizedString(30010))
                self.retry_at = now + self.RETRY_DELAYS[self.retry_count]
                self.retry_count += 1
            if self.retry_at is not None and now >= self.retry_at:
                self.retry_at = None
                self.deadline = now + self.RESTORE_TIMEOUT
                self.retry_in_flight = True
                xbmc.executebuiltin('Container.Refresh')
            return
        if now > self.deadline or window_id not in (10000, VIDEO_WINDOW):
            self._finish_restore()
            return
        if window_id != VIDEO_WINDOW or not current:
            return
        if current != checkpoint['folder']:
            if route_args(current).get('url', '/') == '/':
                return
            self._finish_restore()
            return
        window = xbmcgui.Window(VIDEO_WINDOW)
        identifier, control = self._list_control(window, checkpoint.get('control'))
        if control is None:
            return
        size = self._list_size(identifier)
        if not size:
            return
        position = self._episode_index(identifier, checkpoint['item'], size)
        if position is not None:
            window.setFocusId(identifier)
            control.selectItem(position)
            xbmcgui.Window(10000).clearProperty(resume_browse.FOCUS_PROPERTY)
            if not self.webshare_origin and route_args(checkpoint['folder']).get('resume_episode'):
                self.sync_guard = (checkpoint['folder'], checkpoint['item'], now + 90)
        elif self.retry_in_flight:
            return
        elif self.webshare_fallback:
            self.webshare_fallback_active = True
            self.deadline = now + self.RESTORE_TIMEOUT
            xbmc.executebuiltin('Container.Update("%s",replace)' % self.webshare_fallback[0])
            return
        self._finish_restore()
        debug('Navigation recovery finished' if position is not None else 'Navigation recovery: saved item unavailable')

    def _restore_webshare_result(self, now):
        folder, item = self.webshare_fallback
        if now > self.deadline or xbmcgui.getCurrentWindowId() != VIDEO_WINDOW:
            self._finish_restore()
            return
        current = gui_label('Container.FolderPath')
        if current != folder:
            if safe_folder(current) == self.state['checkpoint']['folder']:
                return
            self._finish_restore()
            return
        window = xbmcgui.Window(VIDEO_WINDOW)
        identifier, control = self._list_control(window)
        if control is None:
            return
        size = self._list_size(identifier)
        if not size:
            return
        for index, candidate in self._list_paths(identifier, size):
            if candidate == item:
                window.setFocusId(identifier)
                control.selectItem(index)
                break
        self._finish_restore()

    def season_entry_requested(self):
        home = xbmcgui.Window(10000)
        raw = home.getProperty(resume_browse.SEASON_ENTRY_PROPERTY)
        if not raw:
            return False
        try:
            request = json.loads(raw)
            focus = resume_browse.focus_request(request['target'], request['episode'])
            parent = resume_browse.all_seasons(request['target'])
            if (not focus or parent != request['parent']
                    or focus['item'].split('/')[2] != request['id']
                    or not re.fullmatch(r'[0-9a-f]{32}', request['token'])
                    or float(request['expires']) < time.time()):
                raise ValueError('Invalid season entry')
        except (KeyError, TypeError, ValueError):
            home.clearProperty(resume_browse.SEASON_ENTRY_PROPERTY)
            return False
        if self.player.isPlayback() or self.monitor.is_DPMS or self.monitor.is_screensaver:
            home.clearProperty(resume_browse.SEASON_ENTRY_PROPERTY)
            return False
        current = route_args(gui_label('Container.FolderPath'))
        if gui_condition('Container.IsUpdating'):
            return True
        if (xbmcgui.getCurrentWindowId() != VIDEO_WINDOW or current.get('url') != request['parent']
                or current.get('resume_token') != request['token']):
            # A user can immediately leave the folder before it finishes opening.
            if time.time() > float(request['expires']) - 27:
                home.clearProperty(resume_browse.SEASON_ENTRY_PROPERTY)
                return False
            return True
        home.clearProperty(resume_browse.SEASON_ENTRY_PROPERTY)
        target = {'id': request['id'], 'url': request['target'], 'resume_episode': request['episode']}
        xbmc.executebuiltin('Container.Update("%s")' % episode_return.folder_uri(target))
        return True

    def run(self):
        while not self.monitor.abortRequested():
            try:
                self.lifecycle()
                if self.entry_requested():
                    pass
                elif self.season_entry_requested():
                    pass
                elif self.pending:
                    self.restore()
                elif self.focus_requested() or self._after_import():
                    pass
                else:
                    self.capture()
            except Exception:
                debug('Navigation recovery: state update deferred')
            if self.monitor.waitForAbort(1):
                break
        self.state['session']['clean'] = True
        try:
            self._save()
        except OSError:
            debug('Navigation recovery: clean shutdown marker unavailable')
