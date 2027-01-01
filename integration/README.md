# Stream Cinema integration

These small patches apply to the reviewed local Stream Cinema integration; the offline history transforms were also checked against 2.6.10.3+k19. They preserve the separate Stop, resume-completion, subtitle and quality-selection repairs already present in that build.

## Navigation and history updates

On a compatible build with the offline history, episode return and parent
navigation changes below, install SC Profile Sync 0.1.12 or later. Run
`python tools/build_sc_links.py --output <staging-directory>` in this repository.
Back up the matching files under Stream Cinema, review their differences and
copy the two staged files into the same relative locations. Restart Kodi when
idle. This is a one-time step per compatible installation. Repeat it after a
Stream Cinema update that replaces the adapters.

The adapters load the matching history and navigation modules from the installed
Profile Sync package inside the Stream Cinema interpreter. Each carries its own
reviewed implementation for use without a compatible package. Profile Sync
never installs or rewrites those adapters. Other optional patches below retain
their own installation steps.

Version 0.1.13 uses the same adapters. The history module opens the active
profile's local video and SC databases in read-only mode. Only a dated
resume bookmark between ten seconds and 80% of the runtime qualifies.
An undated episode must have matching saved progress within one second.
A movie must lack progress and match the recorded duration within two
seconds. Missing evidence, a newer episode or a clear takes precedence.

For a one-time migration between a user's paired devices, the optional
`bookmark-evidence.json` in the Profile Sync data directory accepts only
verified hints for existing list members. Use the SC ID as the key and
the episode, played time, position, total and version digest from
`sc_bookmarks.resolve`. Keep the file local to that profile. Changing the
corresponding shared list or history version invalidates the hint. Removing
the file leaves local bookmark checks in place. The service never sends it
to Kra.

On automatic recovery the video window opens the Stream Cinema menu before
the saved directory. A fresh entry reuses the existing menu. Back then reaches
the menu once without replaying the initial redirect. A late sync can replace
an untouched selection while preserving its parent.

## Base integration

- Apply `storage.patch` and `lists.patch` within `resources/lib/common` with `git apply -p0`.
- Copy `resources/lib/sc_bridge.py` from this repository to SC's `resources/lib/common/profile_sync.py`.
- Apply `last-seen-browse.patch` from the SC addon root with `git apply`.
- Copy `resources/lib/sc_browse.py` to SC's `resources/lib/common/resume_browse.py`.
- For the season reset action, install SC Profile Sync 0.1.6 or later on the
  synchronized devices. Copy `resources/lib/season_reset.py` into Stream Cinema as
  `resources/lib/common/season_reset_data.py` and `integration/sc_season_reset.py`
  as `resources/lib/common/season_reset.py`. Apply `patch_season_reset.item` and
  `.streamcinema` to the matching files. The season context menu confirms and
  clears the selected season and later seasons. Earlier seasons and Last Seen
  membership remain available. Stop playback before choosing the action.
- Apply `playback_identity_patch.transform_player`, `.transform_last_seen`
  and `.transform_streamcinema` to `resources/lib/services/player.py`,
  `resources/lib/common/last_seen.py` and `resources/lib/streamcinema.py`
  respectively, after applying the earlier progress and Last Seen patches.
  Restart Kodi to load the Stream Cinema changes with SC Profile Sync 0.1.7.
- Apply `patch_parent_navigation.streamcinema`, `.kodiutils` and `.item` to the
  corresponding installed files and copy `integration/sc_navigation.py` to
  `resources/lib/services/navigation.py`. Opening a remembered episode first
  adds the seasons folder to Kodi's navigation history; Back returns there once
  without reopening the episode list. Restart Kodi so its navigation service
  and the updated browsing bridge are loaded together.
- Apply `patch_upnext_settings.settings` to the reviewed Stream Cinema settings.
  The shortcut opens Up Next's own settings and is hidden when it is unavailable.
- Apply `patch_root_access.transform` to `resources/lib/streamcinema.py` after
  the existing history and search integrations. The root offers Webshare and Up Next
  settings even when the catalogue fails; unavailable addons are omitted.
- Apply `patch_history_cache.transform` after the history-title and unified-history
  integrations, then apply `patch_history_rate.transform` and copy the current
  `resources/lib/sc_browse.py` to SC's `resources/lib/common/resume_browse.py`.
  Apply `patch_history_offline.transform` to `resources/lib/streamcinema.py` and
  `patch_history_metadata.transform` to `resources/lib/services/player.py`.
  Last Seen then uses saved details, local catalogue responses and already cached
  Kodi artwork without making catalogue or image requests. The home shortcut
  shows all locally named entries in one view. Individual categories keep
  their existing pages. Confirmed visits, per-item list additions and matching
  movie progress in the current profile's local sync state supplement playback
  dates. The cache creation date never counts as a viewing. Movie details
  retain their duration so Kodi can show the stored resume point. Updating
  an existing offline installation only requires replacing
  `resources/lib/common/resume_browse.py` with the current bridge.
  Titles and artwork stay on each device and locally cached images are copied to a persistent
  artwork folder. Entries without a saved title remain in history but stay hidden
  until normal browsing or playback supplies their metadata. Opening a title still
  uses its normal catalogue route.
- Apply `patch_history_titles.transform` to the compatible installed
  `resources/lib/streamcinema.py`. Last Seen keeps each saved entry visible
  during catalogue errors when a locally cached title is available; unnamed
  entries are hidden but remain saved. Cached titles never restore explicitly removed
  history, and each device builds its own cache as titles load successfully.
- Apply `last-viewed-playback.patch` and copy `sc_last_viewed.py` to SC's
  `resources/lib/common/last_viewed.py`. Copy `sc_last_seen.py` to
  `resources/lib/common/last_seen.py` and apply `last_seen_timing_patch.py`
  against the addon root with a backup directory. This moves Last Seen and the
  episode last-played timestamp to ten seconds of actual playback; pauses,
  buffering, failed starts and seek jumps do not count. Completed-episode
  pointers, bookmarks and play counts remain independent.
- Apply `patch_progress_checkpoint.transform` to the compatible SC player and
  copy `sc_progress_checkpoint.py` to `resources/lib/common/progress_checkpoint.py`.
  After ten seconds of actual playback, unfinished positions are saved locally
  every 15 seconds, on pause and after a seek. Saving does not call Stream Cinema.
  Completion closes the checkpoint before clearing the bookmark; profile sync
  shares saved positions using its existing schedule.
- Apply `menu-performance.patch` from the SC addon root to prepare plugin items without GUI locks.

The bridges perform local cache invalidation, safe SQLite merging and exact episode selection. They contain no cloud requests or playback commands. The profile service performs cloud operations independently and defers imports during playback.

For the latest episode-return behavior, apply `episode-return.patch` after the base patches, copy `sc_navigation.py` to SC's `resources/lib/services/navigation.py`, and copy `sc_episode_return.py` to `resources/lib/common/episode_return.py`. Check and apply the patch with `git apply --check --ignore-space-change` followed by `git apply --ignore-space-change` so compatible copies with CRLF line endings are supported. Use the staged adapters above in place of the two direct navigation and browsing copies to follow service releases. Restart Kodi after installation.

This integration opens the last available shared Last seen season and selects its most recently played episode after at least ten seconds of actual playback, including an unfinished episode, after startup, a fresh entry into Stream Cinema, wake from sleep or selecting the show in Last Seen. It falls back to SC's completed-episode pointer when no playback timestamp exists and never starts playback. A separate durable episode checkpoint survives browsing the main menu and provides an offline fallback. Native wake callbacks queue local navigation; an interpreter suspension also rearms recovery. Normal Back navigation within Stream Cinema still reaches its menus, actions/widgets retain their original routes, and an existing player or a different addon's screen is not interrupted. A service restart within the same Kodi process does not by itself change the screen. The service updates the code used by installed adapters without replacing Stream Cinema files.

For 0.1.5, recopy the updated `sc_bridge.py` as `profile_sync.py`: repeated readers now share one independent merge snapshot for the same cached data object and reuse a Home-window handle. Revision checks still run on every read, so remote updates remain immediately visible. Loads and committed saves replace the snapshot; nested unsaved edits still merge with current remote data.

Keep the locally patched Stream Cinema and helper on manual updates. Reapply these patches to a reviewed future build before enabling it. Use the original [Up Next 1.7.0 release](https://github.com/im85288/service.upnext/releases/tag/v1.7.0) with the intro integration below. The older playback-controls patch targets [Up Next 1.3.0](https://github.com/im85288/service.upnext/tree/v1.3.0) only. It includes the maintainer's merged [file-handoff timing fix](https://github.com/im85288/service.upnext/pull/353) from upstream `2a5403c`, alongside the playback-controls contribution in PR #350. SC Profile Sync does not install or update Up Next.

Manual update protection prevents unattended replacement, not a manual reinstall.
Before updating either addon, back up its installed code and review the new
version against every applicable integration; preflight the patches and keep a
rollback copy. Do not copy old addon files over a different version or assume
that a profile-sync update automatically reinstalls these integrations. Addon
settings, account credentials and viewing databases are not part of code backups.

The shared Up Next preferences retain compact mode (`simpleMode=0`), allow Back to hide the popup while playback continues (`stopAfterClose=false`), and disable early credits autoplay (`autoPlayCreditsTime=0`). Manual selection of the next episode remains available. Per-addon update policies stay local to each device.

## Skip marked intros automatically

Back up the installed Stream Cinema player. Apply
`integration.patch_upnext_intros.transform_player` to its
`resources/lib/services/player.py` on a reviewed 2.6.10.3+k19 install.
Reload Kodi when idle. This optional patch is separate from the Profile
Sync package and keeps the original Up Next files intact.

On each device, keep Stream Cinema's skip button enabled. In Up Next,
enable `enableSkipSegments` and `autoSkipIntro`. Leave `playFirstIntro`
and `noteBeforeSkip` off for immediate skipping in every episode. Binge
mode already enables automatic skipping and can hide these controls.

Stream Cinema previously sent the credits offset alone. It now also sends
the selected episode's valid opening range in `skip_segments`. Up Next
handles that range once. If no next episode is available or the duration
is still unknown when sending the notification, the player checks the
opening locally during playback. Credits are never used as intro markers.

## Choose audio from file metadata

Copy `integration/sc_audio_language.py` to Stream Cinema as
`resources/lib/services/audio_language.py`. Apply `patch_audio_language.transform`
to `resources/lib/services/player.py` in the reviewed 2.6.10.3+k19 integration.
The transform checks the existing selector and leaves the other playback hooks
intact. Restart Kodi when idle to load both files. This is separate from the
SC Profile Sync package.

At the start of each film or episode, including Up Next, use the saved title
preference first and then the two configured languages for the active profile.
For each language, prefer the file's language tag, then an exact track name,
then a matching catalogue entry for an unidentified track. Catalogue positions
are used only when they line up with the complete Kodi track list. Keep the
current track on a tie. Manual changes during playback remain in effect.

## Restore an interrupted Up Next prompt

Apply `upnext-popup-recovery.patch` to the official Up Next 1.3.5 addon root.
For TV's already patched 1.3.5 build, apply `upnext-popup-recovery-tv.patch`
instead, retaining its arrow-seeking changes. The patch
keeps a short-lived snapshot in Kodi's in-memory home-window properties while
an addon-supplied prompt is open. It recovers tracking after the Up Next service
restarts only if the same file is still playing and restores a hidden prompt on
wake when its dialog remains active. Back, Stop, Close, Watch Now and automatic
advance clear the snapshot. The existing bedtime state is retained. Playlist
items queued by Up Next are deliberately excluded to avoid duplicating them.
The snapshot does not survive a full Kodi exit; playback is never started by
this recovery. A changed stream URL is treated as a different file. Updates
can overwrite this local patch and must be reviewed before it is reapplied.

## Playback controls alongside Up Next

Apply `upnext-playback-controls.patch` to the compatible official Up Next 1.3.0 addon root after checking it with `git apply --check --ignore-space-change`. Enable **Use OK/Select for playback controls** under Up Next's Interface settings. The change is proposed upstream in [PR #350](https://github.com/im85288/service.upnext/pull/350).

Initial OK/Select opens Kodi's native playback controls while Up Next stays visible. An arrow first enters the existing Next/Close buttons; Up returns to playback-control focus. If Kodi hides the popup while the OSD is open, closing the controls restores it; when the option is enabled, focus returns to the neutral target. A dedicated OSD action also restores the popup when the option is disabled. Playback and its countdown pause together, and normal episode-end advancement remains active without selecting Next. Stop and Back retain their existing meaning; Still Watching still requires its normal confirmation. The option defaults to off and must be enabled explicitly on each device.

This setting is currently local to each device and is not in SC Profile Sync 0.1.5's released preference allowlist. Keep the reviewed patch while it is pending upstream; an Up Next reinstall/update can replace it. The provider-side five-second resume choice below remains independent of this patch.

## Bounded resume choice for continuous playback

Apply `continuous-resume.patch` from the Stream Cinema addon root, copy `sc_continuous_resume.py` to `resources/lib/common/continuous_resume.py`, and copy the contents of `skins/` to `resources/skins/`. Check the patch first with `git apply --check --ignore-space-change`; apply with `git apply --ignore-space-change`, then restart Kodi. The patch adds English, Czech and Slovak strings. It is a separate provider integration; the official Up Next package remains unchanged.

On the already integrated Stream Cinema 2.6.7.1+k19 build, apply both functions
from `patch_next_transition_guard.py` to `resources/lib/services/monitor.py`
and `resources/lib/streamcinema.py`, respectively, and install the current helper
and dialog layout. Duplicate Up Next callbacks for a pending episode share a
short local SQLite lease; an active request renews it, cancellation or failure
releases it, and success suppresses late duplicates for 15 seconds. A crashed
request expires within a minute. If the guard database is unavailable, playback
continues without duplicate protection. This is local and makes no server calls.

When Up Next requests an episode with a valid saved position, Stream Cinema offers **Play from beginning**, **Resume from the saved time**, and **Cancel** in three full-width rows. Five seconds after the choice becomes visible, inactivity selects the beginning. Arrow navigation pauses that deadline; Back, Stop and Cancel abandon the transition. Episodes without an unfinished position start immediately. Ordinary manual playback retains Kodi's existing resume behavior, and the choice never clears a saved position or changes when Up Next offers the following episode.

The notification callback only marks the playback request. The plugin resolver owns the cancellable dialog, so the service callback remains free to handle shutdown. Kodi's `PlayMedia(...,noresume)` bypasses its earlier resume menu; an explicit resume choice is returned through the resolved item's video resume point. These companion files must be reapplied to a reviewed future Stream Cinema update; SC Profile Sync's released ZIP does not install them.

For the integration and navigation tests, set `SC_STORAGE_CANDIDATE` to the patched SC `resources/lib/common` directory, then run `pytest -q tests`.

## Preload the next episode for Up Next

This optional integration targets Stream Cinema 2.6.10.3+k19 with the
transition guard, SC Helper 1.22.1 with the wake and failover integrations,
and Up Next 1.6.5. Keep the official Up Next addon and its settings intact.
Back up the installed files below in one directory under their original
filenames. Run `python patch_next_preload.py ORIGINAL PREPARED` and review
the generated files. Install the prepared files with Kodi closed.

| Addon | Directory | Files |
| --- | --- | --- |
| Stream Cinema | `resources/lib/services` | `player.py` |
| Stream Cinema | `resources/lib/gui` | `item.py` |
| Stream Cinema | `resources/lib/api` | `kraska.py` |
| Stream Cinema | `resources/lib/common` | New `next_queue.py` |
| SC Helper | Addon root | `service.py` and new `next_buffer.py` |

During the last 32 seconds before the supplied credits mark or end,
Stream Cinema can make one attempt to prepare the next suggested episode.
It requires automatic selection, an existing account session and a healthy
buffer. It skips parental-control sessions, uncertain choices and Webshare.
The preview uses the same scoring and language preferences as playback
without a speed test, player, stream picker or history update.

The helper requests up to 2,36 MB of video ranges for a Matroska file,
even if the viewer later cancels. No video is written to disk. A guarded
Up Next command can claim the result for 90 seconds after the normal
provider checks, subject to matching account, server, episode, preferences
and selected file. The helper drops unused buffers within two minutes.
It checks the length and a 4,10 kB overlap before joining the live response.
Server failover and the optional Sony repair still see the complete raw
byte range. The viewer can still cancel, select a saved position or seek.
To roll back, restore the four originals and remove the two new modules
with Kodi closed. The integration ships independently of the sync ZIP.

## Proxy sessions and wake recovery

The reviewed Android and Windows SC Helper 1.21 cores expire a session 30 minutes after its last lookup. Sending the stream body does not refresh that timestamp, so cleanup can remove a session during playback and a later range/reopen can return a local 404.

Apply `sc-helper-stream-leases.patch` to the already repaired helper addon root, and copy `sc_head_cache.py`, `sc_stream_leases.py`, `sc_wake_streams.py` and `sc_cancel_reads.py` there as `head_cache.py`, `session_leases.py`, `wake_streams.py` and `cancel_reads.py`. Check the patch first with `git apply --check --ignore-space-change`, then apply with `git apply --ignore-space-change`. Both service entry points install cached HEADs, active-stream leases, wake recovery and Stop cancellation in that order. Restart the helper when playback is stopped. The integration supports the reviewed Android and Windows 1.21 cores, including their different internal method names and shutdown hooks; review future helper versions before reapplying it.

Each active request holds its session until it exits, including overlapping ranges. The final release refreshes normal idle expiry. For a known handle that expired while idle, the helper resolves the original item again with Stream Cinema's current account session, replaces the stale session behind the same local address and preserves the requested byte range. The lookup retains at most 128 item identifiers in memory and stores no account token; it has no timer thread, polling or permanent cache. Stop can interrupt both GET and HEAD while refresh is pending. Unknown handles and failed resolves still return 404 without changing account credentials.

Recovery requires a working Stream Cinema account session, network access and an item registered by this helper process before sleep. If a resolve fails while Stream Cinema or Profile Sync is refreshing the account token, it briefly waits for the changed token and retries once. It cannot recover handles created before this integration was activated or after the helper itself has restarted and changed port; an expired login requires normal Stream Cinema reauthentication. It does not handle unrelated upstream stream errors. The companion integration must be reapplied to a reviewed helper update and is not included in the released profile-sync ZIP.

## Choose a sustainable Kra stream and recover from repeated stalls

For Stream Cinema 2.6.10.3+k19 with SC Helper 1.22.1 and the server
integration below, back up `resources/lib/gui/item.py`,
`resources/lib/services/player.py` and the helper's `server_failover.py`
under their own filenames in one directory. Run
`python patch_adaptive_streams.py ORIGINAL PREPARED` and review the three
outputs. Deploy them to their original locations together and restart Kodi.
Where the optional Up Next preload is wanted, apply that integration first.
The generator embeds the shared policy in the existing GUI module so the
resolver, background service and preview need no new Android files. Profile
Sync and Up Next packages and settings stay unchanged.

Automatic selection preserves the configured language, codec exclusions and
other filters. It prefers the highest ranked eligible stream within 80% of
the local speed test and the configured bitrate cap. With no measurement it
uses the explicit cap, if any. If no known rate fits, it prefers the lightest
eligible version in the same language. A manual selection bypasses the policy.

After an alternate-server check, a five-second grace period precedes monitoring
for two new stalls of at least 1.5 seconds within a minute or a continuous
six-second stall. A nearly empty cache alone does not count. A worker can
make one replacement request per automatic playback, limited to a Czech
audio track with subtitles off. It rechecks the active session, account,
filters and episode, excludes the last 75 seconds and requires at least a
30% bitrate reduction within the budget. The replacement needs a matching
frame rate, a duration within 0.5% and ten seconds, and a Czech audio track
in both the catalogue and the first 131,07 kB of the Matroska header.
Pauses, seeks, Stop or a different item cancel pending work. The player
opens the verified version at the latest timestamp. Reopening can briefly
interrupt playback and small differences in editing can shift a scene.
The new version cannot trigger a second quality change in the same playback.
No provider address, credentials or playback history are added to logs.

## Switch Kra servers during buffering

On the reviewed SC Helper 1.22.1 Kodi build, check and apply
`sc-helper-server-failover.patch`. Copy `sc_wake_streams.py` and
`sc_server_failover.py` into the helper root as `wake_streams.py` and
`server_failover.py`. Install the wrapper between wake recovery and Stop
cancellation. Restart the helper after playback has stopped.

SC Helper starts sampling an eligible `b01` or `l01` transfer after two
seconds for reads starting at byte zero or six seconds for other ranges.
It samples at most once per second and reacts to three buffering samples
in 35 seconds, two at least five seconds apart within that window, or a read
interruption during buffering. It also checks for at least four seconds of
cache fill at or below 3% with throughput below 85% of the average file rate.
Pausing and seeking clear the samples. The last 15 seconds and Webshare
playback are excluded.

The helper switches at most once per playback handle. It resolves the
original file with the active account, checks the exact range and file size,
compares the last 4096 bytes and requires a probe rate at least 15% above
the average file rate. Only then does it continue from the next byte. Failed
probes leave the original stream available. A slow or unreachable alternate
allows up to two retries, after waits of 20 and then 60 seconds. Each retry
requires fresh evidence of stalls or inadequate throughput after the wait.
Overlapping requests and seeks share these limits. An invalid range, size
or byte comparison ends attempts for that handle. If healthy playback with at least
20% cache fill lasts five seconds within the first 45 seconds after a switch,
the helper updates the local Stream Cinema server preference only if it still
names the previous server. The next scheduled speed test can select a new one.

Isolated tests on both reviewed platform cores cover active-session retention and local 404 recovery for GET ranges and cached HEAD, including cancellation during a pending refresh. They use a loopback fixture and fake account tokens, without changing viewing history or contacting the provider.

## Correct broken H.264 field references on Sony

On the affected Sony Android TV, stop Kodi and back up SC Helper 1.22.1.
Install the Kra failover integration above first. When upgrading the previous
Sony workaround, remove `from sony_playback import listen` and
`sony_listener = listen(monitor, port)` from `service.py`. Keep the monitor
and its wait intact. Check and apply `sc-helper-sony-playback.patch` in the
helper root, then copy `sc_sony_playback.py` there as `sony_playback.py`.
If the helper already calls `install_sony_playback`, update just
`sony_playback.py` and keep its existing registration. Restart Kodi.
To roll back, restore the files changed during installation while Kodi is closed.
This optional helper change is separate from the SC Profile Sync ZIP.

Some interlaced H.264 recordings start with a nonzero reference number
on the reset picture (IDR). A decoder can infer missing pictures and
discard a reference before the first picture is displayed. At the same
splice, one or two B pictures can also try to release pairs of fields
from before that reset. These are separate defects in the recorded headers.

The helper follows the selected AVC track through successive Matroska
clusters. It checks the parameter sets, field order, reference sequence,
switch to weighted prediction and exact release commands. A disposable
pair can share its number with the next reference. For a longer lead-in
the first invalid release is redirected to an obsolete pair. For a short
lead-in both invalid releases must be present. The helper replaces them
with empty marking lists and writes equivalent prediction defaults
explicitly, keeping the header length and coded picture data intact.

For a response running to the end of the file, the helper can hold a
matching opening until the complete pattern is verified (up to 1,05 MB).
It starts the IDR at zero and shifts subsequent paired field numbers by
the same amount modulo 512. A new reset requires fresh validation.
Unrecognized field layouts stop this adjustment. Timestamps, audio,
byte offsets and the original file are unchanged.

Inspection adds no network requests. Finite probes never start a new
numbering sequence. The original single-release repair can still follow
consecutive ranges across an unfinished block. A seek can replay known
header changes where the original bytes match. Only the active session
keeps a compact index in memory. Server failover compares the original
data. Manual playback and Up Next use the same path without seeking,
displaying the timeline or changing resume and subtitle settings.

## Clear hidden text subtitles in Amber on Android

Kodi 22 RC2 can keep the last line of a text subtitle on the Android GUI
layer after visibility turns off. The video layer keeps advancing. This
matches [Kodi issue 30398](https://github.com/xbmc/xbmc/issues/30398).
The native fix by kontell [landed in Piers after RC2](https://github.com/xbmc/xbmc/pull/30575).

For Amber 3.99.02 on the affected Sony TV, back up
`1080i/VideoFullScreen.xml` and check [the skin patch](amber-subtitle-repaint.patch)
with `git apply --check` from the skin root. Apply with `git apply` and
restart Kodi when playback can be interrupted. The patch adds a transparent
one-pixel image. A brief, delayed visibility animation requests a repaint
after queued pictures drain. It also covers entering fullscreen and resuming
from pause or buffering with subtitles off. It never calls the player,
opens the OSD or continuously refreshes the screen.

Check with text visible, turn subtitles off during a line and confirm
the image clears without bringing up the controls. Check the picture
again after resuming. Both the visibility condition and the opening
animation are scoped to Kodi 22.0-RC2 on Android. Later versions skip the
workaround. Use `git apply -R --check` and `git apply -R` to remove it
from a matching installation. A skin reinstall can replace the XML.
Profile Sync does not distribute this separate skin patch.

## Optional Amber shutdown guards

The [Amber patch](amber-shutdown.patch) contains the companion changes tested with Amber 3.99.02 on Kodi 21.3. It avoids empty search resets and prevents unload hooks from scheduling deferred skin-setting saves after the profile service has begun stopping. Normal navigation retains its existing behavior; the guard is ignored while SC Profile Sync is disabled. Shutdown skips the final Home focus/background writes and retains their previously stored values. This does not affect Stream Cinema's separate season/episode navigation checkpoints.

Apply it to a backed-up compatible Amber checkout with `git apply --check` followed by `git apply`, or review and apply the corresponding XML edits in the installed skin. Restart Kodi after updating both the skin and SC Profile Sync 0.1.4 or newer. The service itself does not patch skin files, change update policies or replace Kodi binaries. A later skin reinstall/update may replace those XML edits; retain the reviewed patch or use a skin version that includes it.

## Optional disabled-view optimization

`amber-disabled-views.patch` skips construction of alternate video layouts that Amber's existing `Hide.*View` preferences disable. List remains loaded as the default/fallback. Default preferences still load every layout; the patch does not silently select a restricted set. Reenter the media window or restart Kodi after changing enabled views. These appearance preferences are shared by profile synchronization, so selecting only List also changes the enabled-view choice on the other devices.

For transient connectivity errors during automatic episode return, install
`sc_navigation.py` and apply `sc_navigation_retry_patch.transform` to
`resources/lib/streamcinema.py`. The retry is limited to the saved folder and
stops on playback or navigation; ordinary browsing errors remain visible.

## Webshare Stop and matched-episode return

The optional companion uses `localproxy.py` to register HTTPS Webshare links
with SC Helper. Apply `patch_webshare_helper.transform` to Helper's `service.py`
and copy `sc_webshare_proxy.py` there as `webshare_proxy.py`; restart the helper
when playback is idle. Its opaque sessions and upstream links live in memory,
only accept loopback registrations to the approved Webshare CDN, answer HEAD
from verified file metadata, forward ranges and cancel live reads on Stop.
Active streams retain their session; no link or credential enters profile sync.

Copy `sc_episode_return.py` to SC `resources/lib/common/episode_return.py` and
`sc_navigation.py` to SC `resources/lib/services/navigation.py`. Apply the
companion `patch_webshare_stop.transform` to SC `services/player.py` and
`patch_safe_stop.transform` to the existing per-device `userdata/sc-safe-stop.py`.
A matched companion episode requests a return before Stop cancels playback;
the navigation service waits for playback and the window transition, verifies
the user stayed in that results folder and selects the exact episode.
Standalone files retain their Webshare identity. Install SC Profile Sync 0.1.11,
the updated Webshare bridge and its `integration/patch_webshare_history.py` hook
after the offline Last Seen integration. Enable Webshare synchronization locally
on each participating device. The native bookmark remains the local fallback.
Back up and hash-check device preimages and reload only when playback is idle.
Kodi/addon updates can replace these local hooks, which must be reapplied only
against compatible sources. Account settings remain device-local.

When a season search carries an SC show ID, the companion associates the
entered season and episode numbers with that show even if the catalog has no
row for the episode. This does not create a Stream Cinema catalog entry: the
return first opens the season; if its row is missing, it returns to the original
Webshare results and selects the played file when it is still available. A
generic filename search without that identity has no matched catalogue
episode return. Playback of an absent catalog episode remains subject to
provider availability and has not been established by the existing live tests.
