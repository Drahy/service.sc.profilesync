# Changelog

## Unreleased — Stream Cinema integration

- **Skip marked intros without a click.** Stream Cinema gives Up Next the opening times of the selected episode, including the first episode of a season. When there is no next episode to announce, Stream Cinema can skip the marked intro itself. Missing opening times leave playback alone. This optional integration works with the original Up Next 1.7.0 package.
- **Reduce loading between episodes.** With automatic stream selection and a healthy playback buffer, Stream Cinema can prepare the opening and index of the next Kra episode in memory. Up Next still controls when to switch. Cancelling leaves the episode unwatched, and a different source or a slow connection falls back to ordinary playback.
- **Choose the right audio track when the catalogue is wrong.** Stream Cinema now checks the language tags in the playing file at the start of each film or episode, including Up Next. When the catalogue lists two Czech tracks and only one is tagged Czech in the file, the tagged track wins. Saved language preferences and manual audio changes still apply.
- **Return to the latest episode after Up Next.** Refresh an old season link from actual playback times, save the episode time alongside its bookmark and correct an untouched startup selection after a late import. Keep manual navigation intact and read the video list on Kodi's GUI thread.
- **Open Up Next settings from Stream Cinema:** Add shortcuts on the home screen and in Stream Cinema playback settings when Up Next is installed; retain the home shortcut when the catalogue is unavailable.
- **Restore an interrupted Up Next prompt:** Remember an open Stream Cinema next-episode prompt in Kodi's memory and restore it after a service restart or wake when the same file is still playing. Keep dismissed prompts closed and do not restore queued playlist items. Install the companion Up Next patch separately.
- **Open Webshare during catalogue outages:** Keep a direct Webshare entry on the Stream Cinema home screen even when its catalogue cannot be reached.
- **Protect history when local storage is unavailable:** Suspend profile capture until Stream Cinema's database is available instead of treating a missing database as deletion of every saved item.
- **Keep proxy streams available during playback and wake:** Serve Webshare file metadata locally and cancel its active transfer on Stop. Protect active Android and Windows helper sessions from expiry and refresh a known expired stream using its original item and the current Stream Cinema account session. Preserve range requests, cached metadata, explicit Stop and normal cleanup of unused sessions. Keep a bounded in-memory item lookup without storing credentials; recovery requires the helper to have registered the item before sleep and a working account session. Install the companion helper integration separately; the released SC Profile Sync package remains unchanged.
- **Keep Czech playback smooth on slower connections.** Automatic Kra selection leaves 20% of the measured speed for bitrate peaks and keeps 4K when it fits. SC Helper checks the other server first, verifies the file, position and speed, retries temporary failures up to twice and remembers a recovered server. If playback keeps stalling with Czech audio and subtitles off, Stream Cinema can reopen a lighter version at the same time after verifying the title, cut length, frame rate and Czech audio in the file. Manual source choices stay in place.
- **Start affected episodes cleanly on Sony.** The optional Stream Cinema helper corrects invalid H.264 frame numbers and broken picture references in affected recordings, including short openings, extra non-reference pictures and splices across several parts of a file. Manual starts and Up Next keep the opening intact without an automatic seek or a pop-up timeline. Manual seeking, resume and other formats stay unchanged.
- **Clear lingering subtitles on Sony.** The optional Amber patch for Kodi 22 RC2 on Android clears the last line when subtitles turn off, including automatic changes for Czech audio. Playback continues without opening the controls or changing subtitle preferences.
- **Keep the seasons list in Back navigation:** When Last Seen opens a remembered episode, add the season list to Kodi's navigation history. Back returns there without reopening the same episode.
- **Start sequential episodes from the beginning by default:** For episodes requested by Up Next, offer a saved resume time for five seconds before starting from the beginning, with full-width choices arranged vertically. Suppress duplicate requests for the same transition while preserving retries after cancellation or failure. Pause the deadline while navigating the choice and let Back, Stop or Cancel abandon playback. Preserve ordinary manual resume behavior and saved positions. Install the companion Stream Cinema integration separately; the official Up Next package remains unchanged.
- **Use playback controls alongside Up Next:** Provide the optional playback-controls patch for Up Next 1.3.0 together with the maintainer's upstream file-handoff timing fix. Let initial OK/Select open the native OSD, use Up to return from Next/Close to playback-control focus, and restore the popup after Kodi hides it while controls are open, including when a dedicated OSD action is used with the option disabled. Preserve Stop/Back behavior and pause-aware automatic advancement. Enable the new local option explicitly on each device; the released SC Profile Sync package remains unchanged.

## 0.1.13 — 2027-01-01

- **Resume older series and movies from Last Seen.** When an episode has a saved time but no playback date, a matching Kodi bookmark can identify the last episode you started. For movies with a missing resume time, Last Seen checks the title ID and running time before offering a bookmark. Both the combined list and category lists respect saved progress, completed items, removals and season resets. This check is local and leaves your history unchanged. The optional 0.1.12 Stream Cinema adapters already support this update.

## 0.1.12 — 2027-01-01

- **Return to Stream Cinema with Back.** After Kodi restores a list at startup, on wake or when reopening the addon, press Back once for the Stream Cinema menu. Manual season browsing, the selected episode and Webshare returns keep their existing behavior.
- **See movies and series together in Last Seen.** The Stream Cinema home screen now shows every locally named history entry in one list, including unfinished movies, series, documentaries, children's videos and enabled Webshare history. Recent movie progress counts even before the first completed viewing. Saved running times let Kodi show where to resume. Category lists, removal actions and episode selection still work as before. Opening history uses local titles and artwork without contacting the catalogue. Unnamed entries stay saved until their titles are available.
- **Receive navigation and history updates through Profile Sync.** Set up the two optional Stream Cinema adapters once on each compatible installation. They use the matching code from SC Profile Sync after a restart and keep their local fallback if the service is unavailable. The service never edits another addon.

## 0.1.11 — 2026-12-13

- **Sync Webshare progress.** Enable standalone Webshare history separately on each device to share confirmed file bookmarks and completions through private Kra storage. Older clients can still read ordinary Stream Cinema records. Displaying the files in Last Seen requires the companion Webshare and Stream Cinema updates.
- **Refresh the episode selection after a late import.** Notify the companion Stream Cinema integration when fresh playback data arrives after Kodi has opened a season. A manual selection takes priority.

## 0.1.10 — 2026-12-05

- **Keep shared preferences after a Kodi profile reset:** Detect recreated Kodi settings even after the original startup log has rotated. Keep the existing shared choices when the recovering device reports default interface sounds, subtitle languages, update mode or other Kodi preferences. Continue syncing viewing history and explicit local preference changes.

## 0.1.9 — 2026-12-05

- **Keep a local recovery copy of Kodi settings:** Back up validated Kodi settings and profile files on each device. Preserve the previous settings if Kodi reports that it recreated them at startup, and defer Profile Sync’s native setting writes when storage is too low.

## 0.1.8 — 2026-12-05

- **Keep the shared skin after Kodi resets:** Prevent Kodi’s default Estuary skin from replacing Amber or another shared skin on other devices. Ignore default skin records from earlier versions while continuing to sync other preferences and viewing history. Restore the shared skin on a reset device when it is already installed and enabled.

## 0.1.7 — 2026-11-27

- **Return to the watched episode on every fresh entry:** Add films and series to Last Seen after ten seconds of actual playback and open the most recently played episode, including an unfinished one, after Kodi startup, a fresh Stream Cinema entry, wake or selection in Last Seen, without starting playback. Save unfinished playback locally at regular intervals and on pause so a shutdown or crash loses less progress. After Webshare Stop, select the episode in Stream Cinema when available, or return to the selected Webshare file when the episode has no catalogue row. Retry transient connection failures during automatic return without repeated error dialogs, and stop retrying when playback starts or the user leaves the folder. Keep completed-episode state and bookmarks separate, preserve explicit history removal and normal Back navigation, and retain unavailable history entries using locally cached titles or a temporary placeholder. Retry film metadata through its playback detail when its folder response is empty. Install the companion Stream Cinema integration files and restart Kodi.
  Returning from consecutive playback highlights the last episode that played, including after Up Next advances the series. When playback has ended in another season, Stream Cinema opens that season in place and highlights the episode.
  Automatic episode transitions save progress for the new episode, and optional series auto-play resumes the latest unfinished episode.
- **Install synchronized season resets from the Kodi repository:** The repository now distributes the profile sync update for season resets. Install the companion Stream Cinema integration for the season context action.

## 0.1.6 — 2026-11-25

- **Start over from a selected season:** Clear watched marks and resume positions from the chosen season onwards while keeping earlier seasons. Confirm the range in Stream Cinema. The shared reset prevents older viewing records from resurfacing when devices reconnect and lets newly watched episodes count again. Install the matching Stream Cinema integration to add the action.

## 0.1.5 — 2026-10-21

- **Reopen the last episode folder promptly after Exit:** The updated Stream Cinema integration restores the last local season and selected episode after a normal Kodi exit, including Exit through Home, without starting playback. Reuse merge snapshots and the Home window during profile reads, and prepare directory metadata without GUI locks. Keep active-context crash recovery and shared Last seen history separate; reapply the updated integration files to existing Stream Cinema installations.

## 0.1.4 — 2026-10-21

- **Stop background work before Kodi teardown:** Observe Quit before the startup delay, cancel profile transfers and upload-verification waits between bounded requests, and always stop subtitle monitoring. Drain each thread's pending Kodi callbacks before releasing its monitor to prevent native teardown crashes. Keep unfinished changes queued for the next start, follow Kra sessions refreshed locally by Stream Cinema, and signal compatible Amber windows to avoid deferred settings saves during shutdown.

## 0.1.3 — 2026-10-21

- **Share common preferences durably:** Synchronize interface language, regional formats, subtitle appearance, installed skin/sound resources, browsing and seeking choices, common Stream Cinema options, Up Next activation and synchronization intervals. Request and verify Kodi's native settings save before acknowledging captured or imported core preferences; retain hardware, credentials, paths and security controls locally.
- **Hide subtitles with Czech audio:** Automatically disable subtitle tracks for Czech audio, including forced tracks. For other audio, prefer complete Czech subtitles with English fallback and reject other languages. Respond independently of cloud transfers, cancel pending checks on Stop and preserve a manual subtitle-off choice for the current non-Czech track. Changing visibility keeps the selected subtitle decoder instead of reopening it.

## 0.1.2 — 2026-10-21

- **Share interface sounds:** Synchronize Kodi's interface sound mode and volume while retaining local audio hardware, channel and passthrough settings. When an upgrade adds supported preferences, restore existing cloud values before a device's untouched defaults.

## 0.1.1 — 2026-10-21

- **Install and update through Kodi:** Add a repository installer, versioned addon ZIPs, SHA-256 feed checksums and a reproducible public package builder. Keep dependencies and separately repaired Stream Cinema builds explicit.
- **Quieter profile synchronization:** Check local changes every 15 seconds and cloud changes every 60 seconds by default, with adjustable intervals and queued sync after Stop or wake. Keep callbacks free of database/network work, preserve offline changes and restore cloud preferences before a new device's defaults.

## 0.1.0 — local build

- Share a private cross-device playback profile and viewing history, with offline queues, conflict-aware imports and preserved device-specific playback settings. The matching Stream Cinema integration opens the last shared season and selects its exact episode for manual playback.
