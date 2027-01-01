# Sony Media Picker

A local-first desktop wired and wireless camera importer for Linux and Windows, with original-media support through AirMTP, optional DJI Osmo wireless importing and rclone cloud backups. No hosted service or server account; optional engines have their own dependencies.

## Gallery and transfer update

Keep picker.js, picker.css and media_tools.py beside sony_gallery.py. Use the application menu or existing launcher after pulling the full repo. No database reset is needed.

- Library checks attached storage every 20 seconds while visible. Browse USB opens a single mounted card or lets you choose. Select a parent folder to include descendants. Use Compare with two images, or select a RAW/JPEG and include matching pairs. Filmstrip, masonry and list layouts are available. Favourites, star ratings and local notes stay in this gallery. Add a note to the active trip to include it in metadata sync.
- Trips shows album covers from matching local folders. View album filters the library. Clearing a trip restores the destinations from before activation. Synced metadata alone does not bring media to this computer.
- Transfers shows the last 100 direct USB attempts. Previously verified means a historical receipt on this PC, not a fresh check of Drive. Camera identity and file metadata are used for matching. After a move or deletion, check the current cloud folder before relying on an old receipt. Direct upload is also available in the USB setup guide.
- Cloud files supports selecting files, JPEG/PNG previews up to 32 MB, downloads to Cloud imports, moving or renaming individual files and archiving selected media in Media Picker Archive. Archive moves the original to a unique folder. Move it back manually to restore it. Only use these actions on files you control. Other computers, trip notes and existing backup paths do not automatically follow moves. Downloads require a local filesystem supporting hard links.
- Optional Pillow provides cached local thumbnails. With Pillow installed, FFmpeg adds video posters, and rawpy adds decoded RAW previews on supported cameras. Install these in the same environment as the launcher. Without rawpy the gallery can use companion JPEGs. Video playback depends on system codecs. The library still checks the filesystem on refresh but reuses unchanged metadata. Its thumbnail cache is local to the SQLite database and may retain images after removal.

## Features

- USB cable / SD card: discover mounted camera storage, browse original media, preview supported images and video, quick-select RAW/JPEG/video or new files, and copy into named albums with optional cloud backup.
- Trips: names, dates, destinations, trip/folder/file/upload notes, import batch history, and portable versioned JSON metadata shared via rclone.
- USB cloud-only imports: verified direct uploads without retaining a local media copy.
- Native desktop window (PyWebView), with a browser fallback, Aero glass theme and four gallery layouts: grid, large previews, details and filmstrip.
- Cloud files: browse authorized rclone accounts, navigate folders, search/sort, create folders and use them as backup destinations.
- Sony DIRECT: browse JPEG thumbnails and select photos before downloading.
- DJI Osmo (experimental): discover via Bluetooth, pair on the camera, browse the camera Wi-Fi library and download selected original JPEG, DNG and MP4/MOV files with live per-file progress.
- AirMTP: import date/type-filtered batches of original images, RAW and videos to a local inbox; review and save individual files afterward.
- Offline inbox, capture-date groups, search, sorting, file-type filters and import history.
- NetworkManager Wi-Fi and optional NordVPN management, with persistent recovery.
- Upload center: choose saved local files, inspect queue totals, progress, speed and estimated time, filter/search jobs, pause after the current upload, requeue failures and remove pending jobs.
- rclone remote support (Google Drive, and other compatible backends), immutable uploads and remote size/hash verification where supported.
- Local copies are retained. Uploads keep existing objects intact. Cloud moves and archiving require an explicit action.

## USB cable / SD card import (Sony, DJI and other cameras)

No AirMTP or DJI wireless engine is required for this mode. Any supported camera/card that exposes mounted filesystem storage can be used. Your usual internet and NordVPN connection stay untouched.

### Connect

- **Sony A6000:** set Settings > USB Connection to Mass Storage, power the camera on and connect with a micro-USB data cable.
- **DJI Osmo Action 4:** insert the microSD card, power it on and connect with a USB-C data cable. Select File Transfer / OTG (not webcam or charging).
- **SD card reader:** connect the card reader and insert the card.
- On Debian, the optional **Mount selected storage (read-only)** button uses UDisks when a removable filesystem is identified but not mounted. If unavailable, open the camera in your file manager and click the drive to mount it. Install `udisks2` if needed. The app never formats or deletes anything.
- Windows requires a mounted drive letter or an ordinary folder path. Windows-only virtual MTP/PTP devices without a filesystem path are not supported directly. Debian can browse GVFS camera mounts when exposed as filesystem paths, but device behavior can vary.

### Import and back up a whole trip

1. Open Import, choose **USB cable / SD card**, click **Find connected storage** and choose the camera/card. Alternatively use the native folder picker in desktop mode or enter the mounted folder manually.
2. Click **Browse USB files**. Filter by camera folder, date, file type, filename or import status. JPEG/PNG previews and supported MP4/MOV video playback work directly from USB. RAW files use format tiles or a matching JPEG/THM thumbnail; unsupported codecs require a local player.
3. Enter a local folder, e.g. `Venezuela/Action 4`. Keep original camera folder structure enabled to preserve the DCIM/AVCHD layout; disable it for a flattened album. Optional date folders work as before.
4. Select files individually, use the quick selection for RAW, JPEG, RAW + JPEG, videos, videos + sidecars, or new files in the current view, or **Select entire camera** to choose every supported file, even outside filters. This includes JPEG, RAW, video and common DJI/AVCHD sidecars such as LRF, THM, SRT, WAV, XMP, CPI, MPL and BDM. Non-media/system files are excluded.
5. Choose **This computer + cloud backup** in the Save to selector and choose an authorized account if needed. Set the cloud parent folder in USB options, e.g. `Camera Backups`. The local album and camera subfolders are appended to that parent, and rclone creates missing folders when uploading. Use **This computer only** to keep everything local.
6. Click **Save & queue backup**. Original bytes are copied to the local library before individual files are queued for verified cloud upload. The activity panel shows actual copy progress, speed and cancel; the Backups screen shows the upload progress. No camera network changes or restoration are needed.

Example: local `~/Pictures/Sony-A6000/Venezuela/Action 4/DCIM/DJI_001/clip.MP4` becomes `Drive:Camera Backups/Venezuela/Action 4/DCIM/DJI_001/clip.MP4` with the above settings. Existing files are not overwritten. With **Reuse identical local files** enabled, the app checks bytes and reuses a matching file. Non-identical files are saved as numbered copies. Files remain on the camera and laptop. Interrupted copies are cleaned up and can be retried. Safe removal is done from the operating system after copying has stopped.

The USB mode has automated simulated-storage tests, including original byte integrity, nested albums, Drive queue paths, cancellation, duplicate preservation, and video ranges. Real cameras and native MTP behavior still require hardware verification.

## Direct USB-to-Drive uploads

Select **USB cable / SD card**, browse your mounted storage, choose the originals, choose a cloud account/folder, then select **Cloud only (USB)** in Save to. Original files stream through rclone without being copied into the library. The progress monitor shows checksum preparation, uploading and verification. Google Drive normally supplies MD5 hashes for original files; direct uploads are only reported verified when both size and MD5 match. Conflicting cloud files are never intentionally overwritten. Keep the camera connected until verification finishes. Failed/interrupted files can be selected again from the camera; there is no persistent direct-upload queue or guaranteed byte-resume across restarts. The app never deletes camera originals. A remote without MD5 support may receive a file but will not report a verified direct upload.

## Trips and cross-computer metadata

Open **Trips**, create a named trip, set dates, locations, tags, album and cloud media parent, and add optional notes at trip, folder, filename or upload-batch level. Save it, then click **Use for import**. The trip album applies to new imports; USB still allows custom album and tree options. Before importing, add an optional batch note. Completed batches record counts, bytes, destination and notes; local+cloud batches describe the local import, not necessarily a completed cloud upload. Individual file notes are labels, not embedded EXIF modifications.

In Trips choose an authorized rclone account and dedicated metadata folder (default `Camera Library/Trip metadata`), then click **Sync all trips with Drive**. This explicitly shares all saved trip metadata, not media files, tokens, Wi-Fi settings, or local absolute paths. On the other computer configure rclone for the same account, open Trips, enter the exact same metadata folder and click **Get trips from Drive**. Remote names may differ between PCs. To send changes back, use Sync all trips with Drive. Optionally enable **Sync all trip metadata after import** after a successful initial sync.

The local SQLite database keeps versioned documents; Drive stores immutable JSON revision files named by trip ID and content SHA-256. Concurrent offline edits appear as multiple versions rather than silently overwriting a trip. Review the versions and choose **Resolve using this version** to create a new revision; older edits remain in the history. Sync is explicit and portable, not real-time co-editing. Media transfers and local-library downloads are separate; importing trip metadata does not download media. Metadata folder and all revision files should remain intact for cross-computer history. Keep your own backups.

## DJI Osmo Action 4 wireless (experimental)

The DJI mode uses [Osmo Client v1.7.0](https://github.com/luisreysan/osmo-client/tree/v1.7.0), an independent MIT-licensed project. The upstream project reports Action 4 testing; this integration has automated HTTP/transfer tests but has not been tested on a physical camera. No USB cable, AirMTP or DJI Mimo phone app is required for this mode. Firmware and OS compatibility can vary.

### Debian setup (one time)

Connect to your normal internet network first. Install Bluetooth and Python virtual environment support, then the optional engine:

```bash
sudo apt install git python3-venv bluez network-manager
bash install-dji.sh
```

The installer clones the pinned upstream version into your user data directory and installs its dependencies into a separate virtual environment. It does not modify your system Python. If a binary dependency is unavailable for your Python version or architecture, installation will fail rather than build an untested native dependency.

### Windows (experimental, manual setup)

Install Git, Python 3.11 or newer, enable Wi-Fi and Bluetooth. In PowerShell:

```powershell
$root = Join-Path $env:LOCALAPPDATA "sony-media-picker\osmo-client"
New-Item -ItemType Directory -Force (Split-Path $root) | Out-Null
git clone --depth 1 --branch v1.7.0 https://github.com/luisreysan/osmo-client.git $root
py -3.11 -m venv "$root\.venv"
& "$root\.venv\Scripts\python.exe" -m pip install --only-binary=:all: -r "$root\requirements.txt"
```

Windows network restoration requires the manual confirmation in the picker. The DJI wireless integration is not hardware-verified on Windows.

### Import

1. Open Import and choose **DJI Osmo · wireless**. Optionally run the Setup guide to remember date filters and backup destination.
2. Turn the camera on, stop recording, close DJI Mimo, and enable laptop Bluetooth and Wi-Fi.
3. Click **Discover DJI cameras**, select your camera, then **Connect DJI camera**. Approve pairing on the camera if requested. The engine joins its Wi-Fi; internet can temporarily disconnect.
4. Browse and select originals by date or type. JPEGs have image previews; videos may show a camera thumbnail. DNG files without a thumbnail show a format tile. Play supported videos after saving them in Library.
5. Save the selected originals. The camera activity panel shows actual received bytes and speed. Partial files are never published into the gallery; retries start the file again. Existing files are never overwritten. The picker stops the DJI engine before restoring the previous normal network and VPN, then the existing backup queue can run. On manual-network platforms, explicitly confirm restoration.

If discovering fails, check Bluetooth and retry with the camera close by. If pairing fails, approve the prompt and check that another phone isn't connected. If the camera does not respond during listing, stop recording, check storage and retry. No destructive camera API is exposed by the private bridge. The optional upstream engine retains its usual paired-device settings; the picker does not send camera credentials to the browser.

## Four workspaces

- **Library:** browse saved photos and supported videos, select files for backup.
- **Import:** choose your camera mode, relevant filters and import; the live transfer panel remains visible during AirMTP.
- **Backups:** monitor verification, add local files, start/pause/retry the queue.
- **Settings:** cloud accounts, network controls, appearance and other advanced preferences.

## Local library and transfer profiles

The app now opens in **Library**, a fully offline view of media saved under the active download folder, including files saved by earlier versions. Use Refresh library to rescan after external file changes. Browse by date, folder, media type, file size or filename; select existing files for backup without copying them again. The Originals inbox button opens the previously imported AirMTP batches separately. Hidden files, partial imports and symbolic links are excluded from the saved-media view.

JPEG and PNG previews are displayed in the app; supported MP4/MOV codecs can be played and seeked. RAW files can show a matching JPEG/THM preview where present; the original opens in the system viewer with **Open original**. Use the layout selector to switch between grid, large previews, details and filmstrip. Settings retains the chosen layouts and offers the Aero glass theme. Newly imported photos retain their capture dates in history. Older files use available capture metadata, dated folders or modification time, marked as such. Optional Pillow (`sudo apt install python3-pil` on Debian or `py -m pip install Pillow` on Windows) provides resized thumbnails and EXIF date extraction; the app still runs without it.

In **Import**, expand **Saved profiles and advanced options** to create or apply additional named profiles, for example a trip with its own cloud folder. Configure the mode and relevant filters first, then enter a name and click Save current setup as profile. Apply a profile to reuse those settings or remove it without deleting any files. Profiles are stored in the active download folder's existing workflow database. Applying a profile requires the camera session to be finished. Existing queued jobs keep their original cloud destination.

Open **Cloud files** to browse an authorized rclone account, inspect file names, sizes and dates, search/sort a folder, create a directory, and use a folder as the backup parent. Browse buttons in Import, Library and Settings open the same explorer. Existing queue destinations are not changed. Select media files for downloads or archiving. Move or rename one file at a time. Cloud folders can also be named directly in the Library or in connection and backup settings (for example `Holidays/Venezuela 2026`). Google Drive and supported file-storage remotes use the existing verified upload queue. Google Photos has separate APIs and is not integrated into the verified queue; the app provides a link for manual uploads.

## First launch and preferences

The first launch opens a three-step setup guide. Existing users can open **Setup guide** or **Edit setup** from Import, or **Run setup guide again** in Settings.

1. Choose Sony JPEG, Sony RAW/video originals (AirMTP), DJI wireless, USB cable / SD card, or the offline inbox. The guide shows instructions relevant to that mode and optional dependency checks.
2. Set your normal date/type choices and folder organisation. Advanced controls include the saved Wi-Fi profiles, VPN permission, restoration, optional private camera IP and AirMTP script path.
3. Choose local-only, queue cloud backup for later, or automatic backup after saving. Select an existing authorised cloud account and folder, or connect Google Drive directly in the wizard.

**Save setup** stores an independent preset for that mode in the existing local database and applies it together with the active defaults. Selecting a previously configured mode reuses its preset. A new mode defaults to local-only until you choose its backup preference. Saving a preset does not connect to a camera or enqueue any files. The guide is optional; temporary date/type choices can be changed directly on Import. Use **Save current settings for this mode** to keep those choices; named profiles remain separate. If a saved account is unavailable, select local-only or reconnect it before backing up. Existing queue entries are not changed.

The guide does not install optional dependencies automatically. Network management still requires an explicit camera connection and, when applicable, confirmation before temporarily disconnecting NordVPN.

Under Settings, choose your theme, accent colour, thumbnail size, default camera mode, date range, sort order, media and saved-file filters, date grouping and download subfolders. Save settings to remember your preferences, or use the current gallery as your default. Original import settings retain AirMTP paths, camera addresses and media/date choices. Existing network and cloud settings remain available.

To change your download location, create the destination folder, enter its absolute path in Settings and choose **Use this folder next time**. Restart the app to apply the change. Media, history, preferences and upload queues remain in their original folder, so finish pending uploads before switching. Return to the old folder to access its settings and queue. An explicit `--output` command-line argument overrides the saved folder.

## Quick start (Debian / Ubuntu)

```bash
sudo apt install python3 git rclone network-manager
python3 sony_gallery.py
```

Python 3.10+ recommended. The script serves a local browser interface bound to 127.0.0.1. Optional NordVPN integration requires the separately installed NordVPN CLI. Do not expose the local interface using a proxy or public port.

### Debian desktop shortcut

From your cloned repository, run:

```bash
sudo apt install python3-webview
bash install-desktop.sh
```

This creates a **Sony Media Picker** launcher in your application menu and, if your desktop folder exists, a desktop shortcut. The launcher opens a native GTK/WebKit window without a browser tab or terminal. Finish transfers and stop any old browser-based server before first launching the desktop version. Opening the launcher again restores an existing desktop window. Closing the window stops the server when no transfer is active; the app refuses to close while a transfer is active. If your desktop environment asks, right-click the shortcut and choose **Allow Launching** or **Trust and Launch**. If you move the repository, rerun the installer.

For troubleshooting, run `bash start-linux.sh` from a terminal. The browser fallback is still available through `python3 sony_gallery.py`. Old unreachable sessions can be stopped using the existing verified graceful-shutdown prompt in a terminal; no process is force-killed and the lock is never deleted.

### Windows quick start

Install Python 3.10+ from [python.org](https://www.python.org/downloads/windows/) and rclone from [rclone.org](https://rclone.org/downloads/), or use Windows Package Manager:

```powershell
winget install Python.Python.3.12
winget install Rclone.Rclone
```

Restart the terminal after installing, then run `py -3 -m pip install pywebview`. The desktop window requires Microsoft Edge WebView2 Runtime. Double-click `start-windows.bat` or run `py -3 sony_gallery.py --desktop`. The browser fallback is `py -3 sony_gallery.py`.

Windows (and Linux systems without NetworkManager) use manual network mode. Join the camera Wi-Fi using OS controls, pause VPN if necessary, and reconnect your normal network afterwards. Click **Confirm internet restored** before cloud uploads can continue. No automatic Windows Wi-Fi/VPN changes are attempted. AirMTP uses normal Wi-Fi and can finish without switching networks. Camera discovery uses known Sony addresses as a fallback; enter its private IPv4 address if necessary.

### Sony DIRECT (JPEG)

On the camera, choose **Send to Smartphone > Select on Smartphone**. Join its DIRECT Wi-Fi on the laptop at least once to save the network profile. Select Sony DIRECT in the app, select your normal internet profile and connect. On a Sony A6000 the camera often uses 10.0.0.1. Automatic discovery is also available.

### Original media (AirMTP)

Install the independent [AirMTP project](https://github.com/shezi/airmtp):

```bash
git clone https://github.com/shezi/airmtp.git ~/airmtp
```

Choose **Send to Computer** on the camera, with the camera and computer joined to the same ordinary Wi-Fi network. Select AirMTP mode in the application; set the file types and date range, then import. You can specify the script path and private camera IP manually if auto discovery fails.

The **Camera transfer** panel appears during import and shows actual staged bytes, detected file count, latest file, current speed, elapsed time and the last AirMTP output. AirMTP does not always provide a total size, so the import indicator is indeterminate. Expand the diagnostics to see whether discovery, scanning, or receiving is happening. If no output or file growth occurs for three minutes, or no file data arrives within five minutes, the import stops with troubleshooting guidance. Cancel import stops the AirMTP subprocess and keeps incomplete batches quarantined. Retry with a smaller date range or a private camera IP. The current normal Wi-Fi takes priority over a previously saved internet profile during AirMTP.

The upload center shows the current file's transfer and verification stage and an overall verified-byte indicator across the queue history. Uploads remain blocked during camera sessions and network recovery.

Sony cameras may require one-time USB registration using Sony software. MTP format availability varies by camera and firmware. Sony MTP sessions can end after each invocation; this app imports a batch first, then supports individual selection from the local inbox. RAW and video previews use format placeholders. Inbox copies remain on disk, so account for extra storage.

### Google Drive or another cloud remote

**Recommended:** while online, click **Connect Google Drive** inside the application. Choose a new remote name, complete Google sign-in in your browser, then select the verified remote and save settings. This uses rclone’s built-in OAuth client and limited `drive.file` scope. No manual OAuth client credentials are needed. A connection test lists directories without uploading files. If browser authorization fails, use the manual configuration below.

Manual rclone configuration:
```bash
rclone config
rclone listremotes
```

Select your authorized remote and destination folder in the app. Use the limited `drive.file` scope for a dedicated backup folder created by rclone if using Google Drive. Choose a known internet network profile. Enable queueing during imports or use **Add local files** in the upload center. Uploads wait for network recovery. Pause takes effect after the current file; removing a job does not delete the file. A retry starts the file again if rclone cannot resume it.

### Local files

Default destination: `~/Pictures/Sony-A6000`. Override it with:
```bash
python3 sony_gallery.py --output ~/Pictures/Camera
```

The app keeps settings, import history, the queue database and AirMTP inbox in that directory. Do not publish these files or your rclone configuration, tokens, camera media or network details. Do not run the app as root.

## Tests

```bash
python3 -m py_compile sony_gallery.py
python3 test_gallery.py
python3 test_airmtp.py
python3 test_dji.py
python3 test_usb.py
python3 test_desktop_cloud.py
python3 test_trips_direct.py
python3 test_media_tools.py
python3 test_upload_center.py
python3 test_portable.py
python3 -c "import sony_gallery as s; from pathlib import Path; Path('page.js').write_text(s.PAGE.split('<script>')[1].split('</script>')[0])"
node --check page.js
node test_frontend.js
```

Tests use simulated camera/rclone/network and native window operations. Hardware, browser OAuth and cloud interoperability must still be confirmed on the target system. Windows support is designed for standard Python and rclone; real camera testing on Windows remains pending.

## Credits

The original camera interface uses Sony's UPnP ContentDirectory protocol. References: [ImagingEdge4Linux](https://github.com/schorschii/ImagingEdge4Linux) and [sony-a7](https://github.com/max-mapper/sony-a7). The optional separate transfer engine is [AirMTP](https://github.com/shezi/airmtp). Cloud transfer uses [rclone](https://rclone.org/). No third-party engine source is bundled.

This is an independent project, not affiliated with Sony, NordVPN or Google.
