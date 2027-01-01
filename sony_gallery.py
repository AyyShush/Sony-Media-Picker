#!/usr/bin/env python3
"""Local Sony Wi-Fi photo picker. Python 3 standard library only.

Uses Sony's UPnP ContentDirectory service (Send to Smartphone / Select on
Smartphone). Protocol references:
https://github.com/schorschii/ImagingEdge4Linux
https://github.com/max-mapper/sony-a7
No firmware changes; only reads photo listings and image resources.
"""
import argparse
import media_tools
import importlib.util
from contextlib import contextmanager
import shutil
import os
if os.name == "nt":
    import msvcrt
else:
    import fcntl
import queue
import signal
import sqlite3
import sys
import time
from collections import OrderedDict
from datetime import date, datetime
import hashlib
import io
import ipaddress
import json
import re
import secrets
import subprocess
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from dji_wireless import DjiCamera, engine_ready
from desktop_window import require_webview, open_window, focus_existing, choose_folder, open_local
from usb_import import UsbCamera, discover_mounts, mount_usb, album_parts, safe_target
from trip_store import Trips

SERVICE = "urn:schemas-upnp-org:service:ContentDirectory:1"
SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
DEFAULT_OUT = Path.home() / "Pictures" / "Sony-A6000"
def launcher_config_path():
    if os.name=="nt":
        base=Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base=Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        if not base.is_absolute():
            base=Path.home() / ".config"
    return base / "sony-media-picker" / "launcher.json"

def next_output_folder(config=None):
    config=Path(config or launcher_config_path())
    if config.is_symlink():
        raise ValueError("Launcher settings must not be a symlink.")
    if not config.exists():
        return DEFAULT_OUT
    try:
        value=json.loads(config.read_text(encoding="utf-8"))["output"]
        path=Path(value).expanduser()
        if not path.is_absolute() or not path.is_dir():
            raise ValueError("The saved download folder is no longer available.")
        return path.resolve()
    except (OSError,ValueError,KeyError,TypeError) as exc:
        raise ValueError("Cannot read the saved download folder. Start with --output to choose another folder.") from exc

def set_next_output_folder(value, config=None):
    if not isinstance(value,str) or not value.strip() or len(value)>1024:
        raise ValueError("Enter an existing absolute folder path.")
    path=Path(value.strip()).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("Choose an existing absolute folder path. Create the folder first if needed.")
    path=path.resolve()
    config=Path(config or launcher_config_path())
    if config.is_symlink():
        raise ValueError("Launcher settings must not be a symlink.")
    config.parent.mkdir(parents=True,exist_ok=True)
    tmp=None
    try:
        with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=config.parent,delete=False) as f:
            tmp=Path(f.name)
            json.dump({"output":str(path)},f)
        os.replace(tmp,config)
    finally:
        if tmp is not None and tmp.exists():
            tmp.unlink()
    return path

MAX_XML = 32 * 1024 * 1024
ET.register_namespace("s", SOAP)
ET.register_namespace("u", SERVICE)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

def localname(tag):
    return tag.rsplit("}", 1)[-1]

def field(node, name, default=""):
    return next((e.text or default for e in node.iter() if localname(e.tag) == name), default)

def int_or(value, default=0):
    try:
        return int(value)
    except (ValueError, TypeError):
        return default

def camera_addresses():
    """Probe only the active DIRECT Wi-Fi gateway and standard Sony addresses."""
    guesses = []
    try:
        result = subprocess.run(
            ["nmcli", "-t", "-f", "DEVICE,TYPE,CONNECTION", "device", "status"],
            capture_output=True, text=True, timeout=3, check=True
        ).stdout
        for line in result.splitlines():
            parts = line.split(":", 2)
            if len(parts) != 3 or parts[1] != "wifi" or "DIRECT-" not in parts[2].upper():
                continue
            dev = parts[0]
            routes = json.loads(subprocess.check_output(
                ["ip", "-j", "-4", "route", "show", "dev", dev], text=True, timeout=3))
            for route in routes:
                if route.get("gateway"):
                    guesses.append(route["gateway"])
                if "/" in route.get("dst", ""):
                    net = ipaddress.ip_network(route["dst"], strict=False)
                    if 24 <= net.prefixlen <= 30:
                        guesses.append(str(net.network_address + 1))
            interfaces = json.loads(subprocess.check_output(
                ["ip", "-j", "-4", "addr", "show", "dev", dev], text=True, timeout=3))
            for info in interfaces:
                for address in info.get("addr_info", []):
                    if address.get("family") == "inet":
                        net = ipaddress.ip_interface(
                            address["local"] + "/" + str(address["prefixlen"])).network
                        if 24 <= net.prefixlen <= 30:
                            guesses.append(str(net.network_address + 1))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    guesses.extend(["192.168.122.1", "10.0.0.1"])
    return list(dict.fromkeys(guesses))

def private_address(value):
    addr = ipaddress.IPv4Address(value)
    if not any(addr in ipaddress.ip_network(s) for s in
               ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")):
        raise ValueError("Enter the private IPv4 address of the camera.")
    return str(addr)

class Camera:
    def __init__(self, address, port=64321):
        self.address = address
        self.base = f"http://{address}:{port}"
        self.port = port
        self.lock = threading.Lock()
        self.photos = []
        self.thumbnail_cache = OrderedDict()
        self.thumbnail_bytes = 0

    def request(self, url, data=None, headers=None, timeout=12):
        # Only the camera IP may be fetched; no redirects or environment proxy.
        url = urllib.parse.urljoin(self.base + "/", url)
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "http" or parsed.hostname != self.address or parsed.username:
            raise ValueError("Camera provided an unexpected resource address.")
        return OPENER.open(urllib.request.Request(url, data=data, headers=headers or {}), timeout=timeout)

    def browse_page(self, object_id, index=0, timeout=12):
        # Use explicit SOAP prefixes and non-self-closing empty elements for
        # compatibility with older Sony UPnP servers.
        data = (
            '<?xml version="1.0"?>'
            f'<s:Envelope xmlns:s="{SOAP}" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
            f'<s:Body><u:Browse xmlns:u="{SERVICE}">'
            f'<ObjectID>{escape(object_id)}</ObjectID>'
            '<BrowseFlag>BrowseDirectChildren</BrowseFlag><Filter>*</Filter>'
            f'<StartingIndex>{index}</StartingIndex><RequestedCount>9999</RequestedCount>'
            '<SortCriteria></SortCriteria></u:Browse></s:Body></s:Envelope>'
        ).encode("utf-8")
        headers = {"SOAPACTION": f'"{SERVICE}#Browse"', "Content-Type": 'text/xml; charset="utf-8"',
                   "User-Agent": "UPnP/1.0", "Connection": "close"}
        try:
            with self.request("/upnp/control/ContentDirectory", data, headers, timeout) as response:
                xml = response.read(MAX_XML + 1)
        except urllib.error.HTTPError as exc:
            fault = exc.read(16384).decode("utf-8", "replace")
            try:
                root = ET.fromstring(fault)
                detail = " ".join(filter(None, [field(root, "errorCode"), field(root, "errorDescription"), field(root, "faultstring")]))
            except ET.ParseError:
                detail = " ".join(fault.split())[:500]
            raise RuntimeError(f"Browse {object_id!r}: HTTP {exc.code}; {detail or 'No SOAP fault details returned'}") from exc
        if len(xml) > MAX_XML:
            raise ValueError("Camera listing is too large.")
        outer = ET.fromstring(xml)
        result = field(outer, "Result")
        if not result:
            raise ValueError("The camera did not return a photo listing.")
        inner = ET.fromstring(result)
        return list(inner), int_or(field(outer, "NumberReturned"), len(inner)), int_or(field(outer, "TotalMatches"), len(inner))

    def catalogue(self):
        # PhotoRoot exposes the card in Select on Smartphone mode.
        # PushRoot only exposes camera-selected images, so do not silently
        # switch to it when the user requests laptop-side selection.
        root_id = "PhotoRoot"
        try:
            first = self.browse_page(root_id, timeout=5)
        except RuntimeError as original:
            # An HTTP response proves something is listening; discover its
            # actual mode and expose the original SOAP fault to the user.
            descriptions = []
            for path in ("/DmsDesc.xml", "/DmsDescPush.xml"):
                try:
                    with self.request(path, timeout=3) as response:
                        desc = ET.fromstring(response.read(1024*1024))
                    name = field(desc, "friendlyName", "unknown device")
                    advertised = field(desc, "photoRoot")
                    descriptions.append(f"{path}: {name}, photoRoot={advertised or 'not advertised'}")
                    if path == "/DmsDesc.xml" and advertised and advertised != root_id:
                        root_id = advertised
                        first = self.browse_page(root_id, timeout=5)
                        break
                except Exception as exc:
                    descriptions.append(f"{path}: {exc}")
            else:
                if any("DmsDesc.xml:" in x and "photoRoot=" in x for x in descriptions):
                    try:
                        root_id = "0"
                        first = self.browse_page(root_id, timeout=5)
                    except Exception as fallback:
                        raise RuntimeError(f"{original}; fallback: {fallback}; " + "; ".join(descriptions)) from original
                else:
                    raise RuntimeError(f"{original}; " + "; ".join(descriptions)) from original
        pending = [(root_id, first)]
        visited = set()
        found = {}
        while pending:
            object_id, prefetched = pending.pop()
            if object_id in visited:
                continue
            visited.add(object_id)
            index = 0
            for _ in range(1000):
                children, returned, total = prefetched if prefetched is not None else self.browse_page(object_id, index)
                prefetched = None
                for item in children:
                    kind = localname(item.tag)
                    if kind == "container" and item.get("id"):
                        pending.append((item.get("id"), None))
                    elif kind == "item":
                        photo = self.parse_photo(item)
                        if photo:
                            found.setdefault(photo["full"], photo)
                if returned <= 0 or index + returned >= total:
                    break
                index += returned
            else:
                raise RuntimeError("Too many listing pages.")
        self.photos = sorted(found.values(), key=lambda p: (p["date"], p["name"]), reverse=True)
        return self.photos

    def parse_photo(self, item):
        resources = []
        for r in item:
            if localname(r.tag) != "res" or not r.text:
                continue
            proto = r.get("protocolInfo", "").upper()
            url = urllib.parse.urljoin(self.base + "/", r.text.strip())
            parts = urllib.parse.urlsplit(url)
            if parts.scheme != "http" or parts.hostname != self.address or parts.username:
                continue
            if proto and "IMAGE/" not in proto and "JPEG" not in proto:
                continue
            if not proto and not parts.path.lower().endswith((".jpg", ".jpeg")):
                continue
            resolution = re.findall(r"\d+", r.get("resolution", ""))
            pixels = int(resolution[0])*int(resolution[1]) if len(resolution) == 2 else 0
            rank = 4 if int_or(r.get("size")) > 0 else (3 if "_LRG" in proto else 2 if "_SM" in proto else 1 if "_TN" in proto else 0)
            resources.append({"url": url, "proto": proto, "size": int_or(r.get("size")), "pixels": pixels, "rank": rank, "resolution": r.get("resolution", "")})
        if not resources:
            return None
        full = max(resources, key=lambda x: (x["rank"], x["size"], x["pixels"]))
        thumb = next((r for r in resources if "_TN" in r["proto"]), None)
        thumb = thumb or next((r for r in resources if "_SM" in r["proto"]), None) or min(resources, key=lambda x: (x["rank"], x["pixels"], x["size"]))
        preview = next((r for r in resources if "_LRG" in r["proto"]), None) or next((r for r in resources if "_SM" in r["proto"]), None) or full
        name = field(item, "title", "Photo.jpg")
        name = Path(name.replace("\\", "/")).name
        name = re.sub(r"[\x00-\x1f]", "_", name)
        name = (Path(name).stem or "Photo") + ".jpg"
        return {"name": name, "date": field(item, "date"), "full": full["url"],
                "thumb": thumb["url"], "preview": preview["url"],
                "quality": full["resolution"] or ("Original JPEG" if full["size"] else "JPEG"),
                "size": full["size"]}

    def download(self, photo, output):
        output.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with self.lock:
                with self.request(photo["full"], timeout=35) as response, tempfile.NamedTemporaryFile(dir=output, prefix=".sony-", delete=False) as target:
                    temp = Path(target.name)
                    expected = int_or(response.headers.get("Content-Length"))
                    received = 0
                    chunk = response.read(65536)
                    if not chunk.startswith(b"\xff\xd8"):
                        raise ValueError("Camera did not provide a JPEG.")
                    while chunk:
                        target.write(chunk)
                        received += len(chunk)
                        chunk = response.read(65536)
                    if expected and received != expected:
                        raise IOError("Incomplete download.")
            base = Path(photo["name"])
            for i in range(10000):
                path = output / (base.name if i == 0 else f"{base.stem}-{i}{base.suffix}")
                try:
                    if os.name=="nt":
                        os.rename(temp,path)  # Windows rename refuses to replace an existing file.
                    else:
                        os.link(temp,path)
                    return path.name
                except FileExistsError:
                    continue
            raise IOError("Too many duplicate filenames.")
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sony Media Picker</title>
<style>@@style@@</style></head>
<body>
<header class="top"><div class="brand"><div class="mark" aria-hidden="true">&#9673;</div><div><h1>Sony Media Picker</h1><p>Camera library</p></div></div><nav class="library-nav" aria-label="Main navigation"><button id="navLibrary" aria-pressed="true">Library</button><button id="navImport" aria-pressed="false">Import</button><button id="navTrips" aria-pressed="false">Trips</button><button id="navCloud" aria-pressed="false">Cloud files</button></nav><div class="connection"><div class="live"><span id="dot" class="dot"></span><span id="connectionState">Not connected</span></div><button id="showUploads" class="quiet" aria-pressed="false">Transfers <span id="uploadBadge"></span></button><button id="showSettings" class="quiet" aria-pressed="false">Settings</button></div></header><div id="activityDock" hidden role="status"></div>
<section id="importMonitor" class="transfer-monitor" aria-label="Camera transfer activity" hidden>
<div class="queue-heading"><div><h2>Camera transfer</h2><p id="importStage" role="status">Preparing camera…</p></div><div class="spacer"></div><button id="cancelImport">Cancel import</button><button id="dismissImport" hidden>Dismiss</button></div>
<progress id="importBar" aria-label="Import activity"></progress>
<div class="transfer-metrics"><div><small>Data transferred</small><b id="importBytes">0 B</b></div><div><small>Files detected</small><b id="importFiles">0</b></div><div><small>Current speed</small><b id="importSpeed">—</b></div><div><small>Elapsed time</small><b id="importElapsed">0s</b></div></div>
<p id="importFile"></p><p id="importAdvice"></p><details id="importLogDetails"><summary>Transfer diagnostics</summary><pre id="importLog">Waiting for AirMTP output…</pre></details></section>
<section id="libraryScreen" class="library-screen">
<div class="library-head"><div><h2>My library</h2><p id="libFolder">Saved media on this computer</p></div><div class="queue-heading"><button id="libOpenFolder">Open library folder</button><button id="libRefresh">Refresh library</button><button id="libInbox">Originals inbox</button><button id="quickUsb">Browse USB</button><button class="primary" id="libImport">Import media</button></div></div>
<div id="deviceHint" class="hint" role="status"></div><div class="library-stats" id="libStats" aria-live="polite">Loading local media…</div>
<div class="library-controls"><input id="libSearch" type="search" placeholder="Search files, folders or notes" aria-label="Search library"><select id="libType" aria-label="Media type"><option value="all">All media</option><option value="jpeg">JPEG photos</option><option value="raw">RAW photos</option><option value="video">Videos</option><option value="other">Other images</option></select><select id="libDate" aria-label="Date filter"><option value="all">All dates</option><option value="today">Today</option><option value="week">Last 7 days</option><option value="month">Last 30 days</option><option value="custom">Custom dates</option></select><select id="libFolderFilter" aria-label="Folder"><option value="">All folders</option></select><select id="libView" aria-label="Library view"><option value="grid">Grid</option><option value="masonry">Masonry</option><option value="large">Large previews</option><option value="list">Details list</option><option value="filmstrip">Filmstrip</option></select><select id="libSort" aria-label="Sort library"><option value="newest">Newest first</option><option value="oldest">Oldest first</option><option value="name">Filename A–Z</option><option value="size">Largest first</option><option value="format">Format</option><option value="rating">Highest rated</option><option value="backup">Backup status</option></select><label class="checkline"><input id="libGroup" type="checkbox" checked> Group by date</label></div>
<div class="range" id="libCustom" hidden><label>From<input id="libFrom" type="date"></label><label>To<input id="libTo" type="date"></label></div>
<div class="library-actions"><button id="libAll">Select all matching</button><button id="libClear">Clear selection</button><button id="libQueue">Back up selected</button><label>Cloud folder <input id="libCloudFolder" placeholder="Sony-A6000" aria-label="Cloud destination folder"></label><button id="libBrowseCloud">Choose cloud folder</button><span id="libCloudRemote" class="hint"></span><span class="hint" id="libSelection"></span></div>
<div class="library-actions"><label><input type="checkbox" id="favoritesOnly"> Favourites</label><button id="compare">Compare two selected</button><button id="pair">Select RAW + JPEG pairs</button></div><div id="libStatus" class="hint library-status" role="status"></div><div id="libGrid"></div><div id="libEmpty" class="empty" hidden><h3 id="libEmptyTitle">No saved media yet</h3><p id="libEmptyText">Import from your camera to start your library.</p></div><button id="libMore" class="more" hidden>Show more</button>
</section>
<div class="layout" id="layout" hidden>
<aside id="filterPanel"><div class="side-inner">
<div class="block dates"><span class="fieldlabel">Capture date</span><div class="date-options" id="dateOptions">
<button class="date-option active" data-range="all">All media <span class="n"></span></button>
<button class="date-option" data-range="latest">Latest shot date <span class="n"></span></button>
<button class="date-option" data-range="today">Today <span class="n"></span></button>
<button class="date-option" data-range="yesterday">Yesterday <span class="n"></span></button>
<button class="date-option" data-range="week">Last 7 days <span class="n"></span></button>
<button class="date-option" data-range="month">Last 30 days <span class="n"></span></button>
<button class="date-option" data-range="custom">Custom range <span class="n"></span></button>
<button class="date-option" data-range="unknown">Unknown date <span class="n"></span></button></div>
<div class="range" id="customRange" hidden><label>From<input type="date" id="fromDate"></label><label>To<input type="date" id="toDate"></label></div></div>
<details class="filter-more"><summary>More filters and save options</summary><div class="block"><label class="fieldlabel" for="mediaFilter">File type</label><select id="mediaFilter"><option value="all">All media</option><option value="jpeg">JPEG</option><option value="raw">RAW</option><option value="video">Video</option><option value="other">Other images</option></select></div><div class="block"><label class="fieldlabel" for="savedFilter">Import status</label><select id="savedFilter"><option value="all">All photos</option><option value="new">New / unmatched</option><option value="saved">Saved by picker</option><option value="cloud">Previously verified on cloud</option><option value="match">Possible existing match</option><option value="selected">Selected only</option></select></div>
<div class="block recent-block"><span class="fieldlabel">Recent dates on card</span><div class="recent" id="recentDates"><span class="hint">Connect to view dates.</span></div></div>
<div class="rule"></div>
<div class="block"><span class="fieldlabel">Save options</span><label class="checkline"><input type="checkbox" id="dateFolders"> Organise into date folders (YYYY-MM-DD)</label><p class="hint" style="margin:9px 0 0">Existing files are never overwritten.</p></div>
<p class="hint">Dates come from the camera. Images without a reported date remain in Unknown date.</p></details>
</div></aside>
<main>
<section class="quick-start" aria-label="Connect camera">
<div class="import-title"><div><h2>Import from camera</h2><p class="hint" id="modeSetupSummary">Choose a mode. Save its setup once, reuse it next time.</p></div><button id="editModeSetup">Setup guide</button></div><div class="quick-stages" id="quickStages" hidden><div id="stageConnect" class="stage active"><b>1. Connect</b><span id="stageConnection">Choose a transfer method</span></div><div id="stageChoose" class="stage"><b>2. Choose files</b><span id="stageSelection">Select the photos you want</span></div><div id="stageSave" class="stage"><b>3. Save &amp; back up</b><span id="stageDestination">Save on this computer</span></div></div>
<div class="cloud-toolbar"><b id="importTripName">No trip selected</b><button id="importTripChoose">Choose trip</button><button id="importTripClear" hidden>Clear</button><input maxlength="1000" id="importTripNote" placeholder="Optional import batch note" aria-label="Import batch note" disabled><label class="checkline"><input id="importTripSync" type="checkbox" disabled> Sync all trip metadata after import</label></div><div class="quick-connect"><div><label class="fieldlabel" for="transferMode">Transfer mode</label><select id="transferMode"><option value="smartphone">JPEG photos · select before transfer</option><option value="airmtp">RAW and videos · receive originals</option><option value="inbox">Originals inbox · offline</option><option value="dji">DJI Osmo · wireless</option><option value="usb">USB cable / SD card · any camera</option></select><p class="hint" id="modeHelp" aria-live="polite"></p></div></div><section id="usbPanel" class="inline-air-options" hidden>
<h3>USB storage &amp; memory cards</h3><p class="hint">Sony: set USB Connection to Mass Storage. DJI: choose File Transfer / OTG. Open the camera/card in your operating system's file manager if it is not mounted yet. No Wi-Fi or VPN changes.</p>
<div class="workflow-grid"><div><label class="workflow-label" for="usbDevice">Detected storage</label><select id="usbDevice"><option value="">Click Find connected storage</option></select><button id="usbScan">Find connected storage</button><button id="usbMount" hidden>Mount selected storage (read-only)</button><label class="workflow-label" for="usbSource">Or mounted folder path</label><button id="usbChooseFolder">Choose folder…</button><input id="usbSource" placeholder="/media/you/CAMERA or E:\" autocomplete="off"></div>
<div><label class="workflow-label" for="usbAlbum">Album folder (optional)</label><input id="usbAlbum" placeholder="Venezuela/Action 4"><label class="checkline"><input id="usbTree" type="checkbox" checked> Keep original camera folder structure</label><label class="checkline"><input id="usbSkip" type="checkbox" checked> Reuse identical local originals</label>
<label class="workflow-label" for="usbCloudFolder">Cloud parent folder</label><input id="usbCloudFolder" placeholder="Camera Backups"><button id="usbBrowseCloud">Choose cloud folder</button><p class="hint" id="usbDestination"></p></div></div></section><section id="djiPanel" class="inline-air-options" hidden><p id="djiReady" class="hint">Checking optional DJI engine…</p><button id="djiScan">Discover DJI cameras</button><label class="fieldlabel" for="djiDevice">Camera</label><select id="djiDevice"><option value="">Scan for cameras first</option></select><p class="hint">Turn on the Osmo, enable laptop Bluetooth and Wi-Fi, close DJI Mimo, then approve pairing on the camera when prompted. The engine joins the camera Wi-Fi automatically.</p></section><section id="airPanel" class="inline-air-options" hidden>
<h3>Choose originals to receive</h3><p class="hint">These files arrive in the inbox first. Pick what to keep after the transfer.</p>
<div class="workflow-grid"><div><details><summary>Advanced camera settings</summary><label class="workflow-label" for="airPath">AirMTP script (optional)</label><input id="airPath" placeholder="~/airmtp/airmtp.py"><label class="workflow-label" for="airIP">Camera IP (auto discovery)</label><input id="airIP" placeholder="auto" value="auto"></details></div>
<div><label class="workflow-label" for="airDatePreset">Which dates?</label><select id="airDatePreset"><option value="week">Last 7 days (recommended)</option><option value="month">Last 30 days</option><option value="all">All dates</option><option value="custom">Custom dates</option></select><div class="range" id="airCustomDates" hidden><label>From<input id="airStart" type="date"></label><label>To<input id="airEnd" type="date"></label></div>
<label class="checkline"><input id="airJpeg" type="checkbox" checked> JPEG photos</label><label class="checkline"><input id="airRaw" type="checkbox" checked> RAW photos</label><label class="checkline"><input id="airVideo" type="checkbox" checked> Videos (MP4, MTS, MOV)</label><label class="checkline"><input id="airOther" type="checkbox" checked> Other supported media</label></div></div>
<p class="hint">Large videos can take time. Only files you explicitly save or queue are backed up.</p></section><div class="import-primary"><button class="primary" id="connect">Connect camera</button></div>
<details class="mode-options"><summary>Saved profiles and advanced options</summary><div class="profile-bar"><label for="transferProfile">Transfer profile</label><select id="transferProfile"><option value="">Choose saved profile</option></select><button id="applyProfile">Apply</button><button id="removeProfile">Remove</button></div>
<div class="profile-bar"><input id="profileName" placeholder="New profile name, e.g. Holiday RAW" aria-label="Profile name"><button id="saveProfile">Save current setup as profile</button></div><p class="hint" id="profileStatus" role="status"></p>
<div class="workflow-actions"><button id="reuseModeSetup">Use saved mode setup</button><button id="saveModeSetup">Save current settings for this mode</button><button id="modeAdvanced">Open all settings</button></div></details><div id="quickRecovery" class="quick-recovery" hidden><span id="quickRecoveryText">Finish the camera session to resume backups.</span><button id="quickRestore">Restore internet</button></div>
</section>
<div class="summary" id="gallerySummary"><div><h2 id="heading">Camera library</h2><p class="subtle" id="count">Connect your camera to browse your photos.</p></div><button id="reset" class="quiet">Reset filters</button></div>
<div id="status" class="notice" role="status">On the A6000, choose Send to Smartphone → Select on Smartphone and connect to its DIRECT Wi-Fi. Then click Connect camera.</div>

<div class="toolbar" id="galleryTools">
<select id="usbFolderFilter" aria-label="Camera folder" hidden><option value="">All camera folders</option></select><input id="search" class="search" type="search" placeholder="Search filenames" aria-label="Search filenames">
<select id="importView" aria-label="Camera media view"><option value="grid">Grid</option><option value="masonry">Masonry</option><option value="large">Large previews</option><option value="list">Details list</option><option value="filmstrip">Filmstrip</option></select><select id="sort" class="sort" aria-label="Sort photos"><option value="newest">Newest first</option><option value="oldest">Oldest first</option><option value="name">Filename A–Z</option><option value="namedesc">Filename Z–A</option><option value="largest">Largest first</option><option value="smallest">Smallest first</option><option value="selected">Selected first</option></select>
<div class="spacer"></div><label class="sizecontrol" title="Thumbnail size">Grid size <input type="range" id="tileSize" min="130" max="340" step="10" value="200" aria-label="Thumbnail size"></label></div>
<div class="toolrow" id="selectionTools"><button id="selectNew">Select new files</button><button id="all">Select all matching</button><button id="usbAll" hidden>Select entire camera</button><span id="usbQuickPick" hidden><select id="usbPickType" aria-label="Quick file selection"><option value="raw">RAW only</option><option value="jpeg">JPEG only</option><option value="rawjpeg">RAW + JPEG</option><option value="video">Original videos</option><option value="videoextras">Videos + camera sidecars</option><option value="new">New files only</option><option value="all">All types</option></select><button id="usbPick">Select from current view</button></span><div id="usbStats" class="usb-summary" hidden></div><details class="extra-selection"><summary>More selection tools</summary><button id="unselect">Deselect filtered</button><button id="invert">Invert filtered</button></details><button id="clear">Clear all</button><label class="checkline"><input type="checkbox" id="group" checked> Group by date</label><div class="spacer"></div><span id="shown"></span></div>
<div id="gallery"></div>
<div id="empty" class="empty"><div class="emptyicon" aria-hidden="true">&#9673;</div><h3 id="emptyTitle">Your photos will appear here</h3><p id="emptyText">Browse thumbnails and preview images before choosing what to save.</p></div>
<button id="more" class="more" hidden>Show more photos</button>
</main></div>
<section id="settingsScreen" class="workspace-page" hidden><div class="page-heading"><h2>Settings</h2><p>Configure network, backups, appearance and saved defaults.</p></div><details id="workflowPanel" class="workflow" open>
<summary><span>Connection &amp; backup settings</span><span id="workflowBadge" class="workflow-pill">Checking setup…</span></summary>
<div class="workflow-body">
<div class="workflow-grid">
<section class="workflow-card"><h3>Connection</h3><label class="workflow-label" for="address">Camera IP (optional)</label><input id="address" placeholder="Auto-detect camera IP" aria-label="Camera IP"><p id="systemLine" class="hint">Checking saved connections and NordVPN…</p><p id="manualHint" class="hint" hidden>Use your operating system to join camera Wi-Fi and pause VPN if needed. After import, reconnect normal Wi-Fi and VPN, then confirm restoration here.</p>
<label class="checkline"><input id="manageWifi" type="checkbox" checked> Switch Wi-Fi automatically</label>
<label class="checkline"><input id="manageVpn" type="checkbox" checked> Temporarily disconnect NordVPN if connected</label>
<label class="checkline"><input id="restoreAfter" type="checkbox" checked> Restore internet and VPN after download</label>
<label class="workflow-label" for="cameraProfile">Camera Wi-Fi profile</label><select id="cameraProfile"><option value="">Auto-detect saved Sony DIRECT profile</option></select>
<label class="workflow-label" for="internetProfile">Internet profile to restore</label><select id="internetProfile"><option value="">Remember current Wi-Fi automatically</option></select>
<p class="hint">Join the camera Wi-Fi manually once so Debian saves the password. Select your normal Wi-Fi if you're already on the camera network.</p>
</section>
<section class="workflow-card"><h3>Cloud destination</h3><p id="rcloneHint" class="hint">Configure an rclone remote once on your laptop.</p>
<div class="workflow-card" style="margin:10px 0"><h3>Quick Google Drive setup</h3><p class="hint">Uses rclone's built-in Google browser sign-in with access limited to files created by rclone. No client ID or secret needed.</p>
<label class="workflow-label" for="driveName">New remote name</label><input id="driveName" value="SonyDrive" placeholder="SonyDrive">
<div class="workflow-actions"><button id="connectDrive" class="primary">Connect Google Drive</button><button id="testRemote">Test selected remote</button></div><p id="driveSetupStatus" class="hint" role="status"></p><p id="installHelp" class="hint"></p></div><label class="workflow-label" for="remoteProfile">Authorised rclone remote</label><select id="remoteProfile"><option value="">Choose a remote</option></select>
<label class="workflow-label" for="remoteFolder">Cloud folder / Google Drive directory</label><input id="remoteFolder" value="Sony-A6000" placeholder="Sony-A6000"><button id="settingsBrowseCloud">Browse cloud folders</button>
<label class="checkline"><input id="queueUploads" type="checkbox"> Queue selected saved files for backup</label>
<label class="checkline"><input id="autoUpload" type="checkbox"> Automatically upload queue when internet is restored</label>
<p class="hint">Enter a name such as Holidays/Venezuela 2026. New jobs use this destination; existing jobs keep their original destination.</p><p class="hint">Google Photos is separate from Drive. For now, use <a href="https://photos.google.com/" target="_blank" rel="noopener noreferrer">Google Photos</a> to manually upload your saved media. The verified Drive backup queue does not support Google Photos.</p><p class="hint">Only selected imports are queued. Existing cloud files are not overwritten or deleted. Originals stay on this laptop.</p>
</section>
</div>
<details class="workflow-card prefs-panel"><summary><b>Appearance and import defaults</b></summary>
<div class="prefs-grid">
<label>Theme<select id="prefTheme"><option value="system">Match system</option><option value="aero">Aero glass</option><option value="dark">Dark</option><option value="light">Light</option></select></label>
<label>Accent colour<select id="prefAccent"><option value="amber">Amber</option><option value="blue">Blue</option><option value="green">Green</option></select></label>
<label>Default transfer method<select id="prefMode"><option value="smartphone">Photos (JPEG)</option><option value="airmtp">Originals (RAW/video)</option><option value="inbox">Previous imports</option><option value="dji">DJI Osmo wireless</option><option value="usb">USB cable / SD card</option></select></label>
<label>Default capture dates<select id="prefRange"><option value="all">All dates</option><option value="latest">Latest date</option><option value="today">Today</option><option value="yesterday">Yesterday</option><option value="week">Last 7 days</option><option value="month">Last 30 days</option><option value="unknown">Unknown date</option></select></label>
<label>Default sorting<select id="prefSort"><option value="newest">Newest first</option><option value="oldest">Oldest first</option><option value="name">Filename A–Z</option><option value="namedesc">Filename Z–A</option><option value="largest">Largest first</option><option value="smallest">Smallest first</option><option value="selected">Selected first</option></select></label>
<label>Default file type<select id="prefMedia"><option value="all">All media</option><option value="jpeg">JPEG</option><option value="raw">RAW</option><option value="video">Video</option><option value="other">Other images</option></select></label>
<label>Default import status<select id="prefSaved"><option value="all">All files</option><option value="new">New files</option><option value="saved">Previously saved</option><option value="match">Possible matches</option><option value="selected">Selected only</option></select></label>
<label>Thumbnail size <span id="prefTileValue">200 px</span><input id="prefTile" type="range" min="130" max="340" step="10" value="200"></label>
<label class="checkline"><input type="checkbox" id="prefGroup" checked> Group photos by date</label>
<label class="checkline"><input type="checkbox" id="prefFolders"> Organise saved files into date folders</label>
</div>
<p class="hint" id="prefOutput">Download folder: checking…</p>
<label class="workflow-label" for="nextFolder">Download folder for next launch</label><input id="nextFolder" placeholder="/home/you/Pictures/Camera"><button id="changeFolder">Use this folder next time</button><p class="hint" id="folderMessage">Choose an existing folder. Restart the app to use it. Photos, preferences and backup history remain in their original folder. An explicit --output argument overrides this choice.</p>
<div class="workflow-actions"><button id="useCurrentView">Use current gallery as default</button><button id="originalSettings">Original import settings</button><button id="resetView">Restore display defaults</button><button id="openWizard">Run setup guide again</button></div>
</details>
<div class="workflow-actions"><button id="savePrefs">Save settings</button><button id="refreshSystem" class="quiet">Refresh setup</button><button id="restoreInternet" class="primary">Restore internet</button></div>
<div id="workMessage" class="hint" role="status"></div>
</div></details></section>
<dialog id="comparison"><button id="endCompare">Close comparison</button><div id="compareImages"></div></dialog><section id="tripScreen" class="workspace-page" hidden>
<div class="page-heading"><h2>Trips</h2><p>Organise camera imports, keep notes and share trip metadata between computers.</p></div>
<div class="cloud-explorer">
<div class="cloud-toolbar"><div id="albums"></div><label for="tripPick">Trip</label><select id="tripPick"></select><button id="tripNew">New trip</button><button id="tripRefresh">Refresh</button><span class="spacer"></span><button class="primary" id="tripUse">Use for import</button><button id="tripMedia">View album</button></div>
<p id="tripStatus" class="hint" role="status"></p>
<div id="tripConflict" hidden class="inline-air-options"><h3>Multiple versions of this trip</h3><p>Both edits are preserved. Review the versions, then save the one you want to keep as the current version. Older versions remain in history.</p><select id="tripVersion" aria-label="Trip revision"></select><button id="tripResolve">Resolve using this version</button></div>
<div class="workflow-grid">
<div><label class="workflow-label" for="tripName">Trip name</label><input id="tripName" placeholder="Venezuela 2026" maxlength="120"><div class="range"><label>Start<input id="tripStart" type="date"></label><label>End<input id="tripEnd" type="date"></label></div><label class="workflow-label" for="tripLocation">Locations</label><input id="tripLocation" placeholder="Caracas, Morrocoy"><label class="workflow-label" for="tripTags">Tags</label><input id="tripTags" placeholder="Travel, family, holiday"></div>
<div><label class="workflow-label" for="tripAlbum">USB album / folder</label><input id="tripAlbum" placeholder="Venezuela 2026"><label class="workflow-label" for="tripParent">Cloud media parent folder</label><input id="tripParent" placeholder="Camera Library"><label class="workflow-label" for="tripDescription">Trip notes</label><textarea id="tripDescription" rows="5" maxlength="4000" placeholder="Describe your trip…"></textarea></div></div>
<div class="cloud-toolbar"><button id="tripSave" class="primary">Save trip</button><span id="tripRevision" class="hint"></span></div>
<div class="rule"></div><h3>Notes</h3><div class="cloud-toolbar"><select id="tripNoteKind" aria-label="Note type"><option value="trip">Trip</option><option value="folder">Folder</option><option value="file">File</option><option value="upload">Upload batch</option></select><input maxlength="300" id="tripNoteTarget" placeholder="Folder, filename or batch label" aria-label="Note target"><input maxlength="2000" id="tripNoteText" placeholder="Add a note" aria-label="Note text"><button id="tripAddNote">Add note</button></div><div id="tripNotes"></div>
<div class="rule"></div><h3>Import history</h3><div id="tripBatches"></div>
</div>
<div class="cloud-explorer" style="margin-top:16px"><h3>Share metadata across computers</h3><p class="hint">Choose the same account and metadata folder on your other PC. Sync copies JSON revisions, not media, credentials, or local file paths. Conflicting edits remain available until resolved.</p>
<div class="cloud-toolbar"><label for="tripRemote">Cloud account</label><select id="tripRemote"></select><button id="tripConnect">Connect account</button><label for="tripSyncFolder">Metadata folder</label><input id="tripSyncFolder" value="Camera Library/Trip metadata"></div>
<div class="cloud-toolbar"><button id="tripPull">Get trips from Drive</button><button class="primary" id="tripSync">Sync all trips with Drive</button></div><p id="tripSyncStatus" class="hint" role="status"></p></div>
</section>
<section id="cloudScreen" class="workspace-page" hidden><div class="page-heading"><h2>Cloud files</h2><p>Browse your connected accounts and choose exactly where your backups go.</p></div>
<div class="cloud-explorer"><div class="cloud-toolbar"><label for="cloudRemote">Account</label><select id="cloudRemote"></select><button id="cloudRefresh">Refresh</button><button id="cloudUp">Up one folder</button><button id="cloudSettings">Connect account</button><span class="spacer"></span><button id="cloudUse" class="primary">Use this folder for backups</button></div>
<div class="cloud-toolbar"><span id="cloudCount"></span><button id="cloudPreview">Preview</button><button id="cloudDownload">Download selected</button><button id="cloudMove">Move / rename</button><button id="cloudArchive">Archive</button></div><img id="cloudImage" hidden alt="Cloud preview"><div id="cloudPath" class="cloud-path" aria-label="Cloud folder breadcrumb"></div>
<div class="cloud-toolbar"><input id="cloudSearch" placeholder="Filter this folder" type="search" aria-label="Search cloud folder"><select id="cloudSort" aria-label="Sort cloud files"><option value="name">Name A–Z</option><option value="date">Newest first</option><option value="size">Largest first</option></select><span class="spacer"></span><input id="cloudNew" placeholder="New folder name" aria-label="New folder name"><button id="cloudCreate">Create folder</button></div>
<p id="cloudStatus" class="hint" role="status"></p><div class="cloud-entry cloud-head"><span>Name</span><span>Size</span><span>Modified</span></div><div class="cloud-scroll" id="cloudRows"></div><button id="cloudMore" hidden>Show more files</button></div></section>
<section id="uploadsScreen" class="workspace-page" hidden><div class="page-heading"><h2>Transfers</h2><p>Track cloud copies and retry files that need attention.</p></div><details class="workflow"><summary>Direct USB history · latest 100 attempts</summary><div id="receipts"></div></details><details id="uploadPanel" class="workflow" open><summary><span>Upload queue</span><span id="queueSummary" class="workflow-pill">No uploads</span></summary><div class="workflow-body"><div class="workflow-queue" id="uploadCenter">
<div class="queue-heading"><div><h3>Upload center</h3><p class="hint" id="queueDestination">Choose a cloud account in Settings.</p></div><div class="spacer"></div><button id="backupSettings">Cloud settings</button><button id="chooseLocal">Add local files</button><button id="retryUploads" class="primary">Start uploads / retry failed</button></div>
<div class="upload-metrics">
<div><span>Waiting</span><b id="pendingCount">0</b><small id="pendingBytes">0 B</small></div>
<div><span>Uploading</span><b id="uploadingCount">0</b><small id="uploadingBytes">0 B</small></div>
<div><span>Verified</span><b id="uploadedCount">0</b><small id="uploadedBytes">0 B</small></div>
<div><span>Failed</span><b id="failedCount">0</b><small id="failedBytes">0 B</small></div>
</div>
<div class="upload-transfer"><div class="queue-heading"><b id="queueState">Ready</b><span class="spacer"></span><button id="pauseUploads">Pause after current</button></div><progress id="uploadBar" max="100" value="0"></progress><div id="queueProgress" class="hint" role="status"></div><div id="queueCounts" class="hint"></div><progress id="uploadOverall" max="100" value="0" aria-label="Overall verified uploads"></progress><div id="uploadOverallText"></div></div>
<div class="queue-heading upload-filters"><input id="jobSearch" type="search" placeholder="Search queue" aria-label="Search uploads"><select id="jobFilter" aria-label="Upload status"><option value="all">All statuses</option><option value="pending">Waiting</option><option value="uploading">Uploading</option><option value="uploaded">Verified</option><option value="failed">Failed</option></select><span class="spacer"></span><button id="queueExisting" class="quiet">Add all saved media</button></div>
<div id="jobList" class="job-list"></div><div class="queue-heading"><button id="jobPrev">Previous</button><small id="jobPage" class="hint"></small><button id="jobNext">Next</button></div>
</div>
</div></details></section>
<footer class="bottom" id="footer" hidden><div id="progressWrap" class="progressline" hidden><progress id="progress" value="0" max="1"></progress><span id="progressText"></span></div><div class="bottom-main"><div class="totals"><strong id="selected">0 photos selected</strong><div class="destination" id="folder">Destination: ~/Pictures/Sony-A6000</div></div><div class="download-controls"><label class="destination-choice" for="backupChoice">Save to<select id="backupChoice"><option value="local">This computer only</option><option value="drive">This computer + cloud backup</option><option value="later">This computer + queue for later</option><option value="direct" id="directOption" disabled>Cloud only (USB)</option></select></label><button id="quickCloud" hidden>Set up cloud backup</button><button id="cancel" hidden>Stop after current</button><button class="primary" id="download" disabled>Download selected</button></div></div></footer>
<dialog id="libPreview" class="library-preview"><div class="queue-heading"><div><b id="libPreviewTitle"></b><p class="hint" id="libPreviewPosition"></p></div><span class="spacer"></span><a id="libOriginal" download>Download original</a><button id="libPrev">Previous</button><button id="libNext">Next</button><button id="libOpenLocal">Open original in viewer</button><button id="libClose">Close</button></div><div class="library-preview-stage"><img id="libImage" alt="" hidden><video id="libVideo" controls preload="metadata" hidden></video><p id="libUnsupported" hidden>Preview unavailable for this format. Download the original to open in a compatible viewer.</p></div><div class="cloud-toolbar"><label><input id="starred" type="checkbox"> Favourite</label><label>Rating <input id="stars" type="number" min="0" max="5"></label><input id="fileNote" aria-label="Local file note" placeholder="Local note" maxlength="2000"><button id="saveAnnotation">Save locally</button><button id="linkedNote">Add note to active trip</button><button id="zoom">Zoom / fit</button><button id="fullScreen">Full screen</button></div><p id="exifLine" class="hint"></p><p id="libDetails" class="hint"></p></dialog>
<dialog id="modal"><div class="previewbar"><div class="preview-title"><b id="previewTitle"></b><span id="previewPosition"></span></div><button id="original">Full-res preview</button><button id="toggle">Select</button><button id="close">Close</button></div><div class="preview-stage"><button id="prev" aria-label="Previous photo">‹</button><img id="preview" alt="Photo preview"><video id="usbPreviewVideo" controls playsinline preload="metadata" hidden style="max-width:100%;max-height:72vh"></video><button id="next" aria-label="Next photo">›</button></div><div class="preview-meta"><span id="previewMeta"></span><span>← / → to browse · Space to select · Esc to close</span></div></dialog>
<dialog id="localDialog"><div class="local-dialog-inner"><div class="queue-heading"><div><h3>Add saved media</h3><p class="hint">Only files already saved in the import folder. AirMTP inbox files are excluded.</p></div><button id="localClose">Close</button></div><input aria-label="Search local files" id="localSearch" type="search" placeholder="Search local files"><div class="queue-heading"><button id="localAll">Select this page</button><button id="localClear">Clear selection</button><span id="localTotal" class="hint"></span></div><div class="local-list" id="localList"></div><div class="queue-heading"><button id="localPrev">Previous</button><span class="hint" id="localPage"></span><button id="localNext">Next</button></div><div id="localMessage" class="hint" role="status"></div><div class="queue-heading"><span id="localSelected" class="hint"></span><span class="spacer"></span><button class="primary" id="localAdd">Add selected to queue</button></div></div></dialog>
<dialog id="setupWizard" class="setup-wizard" aria-labelledby="wizardTitle"><div class="wizard-inner">
<div class="wizard-head"><div><p class="hint" id="wizardProgress">Step 1 of 3</p><h2 id="wizardTitle">Set up your camera</h2></div><button id="wizardSkip" class="quiet">Cancel / skip</button></div>
<section id="wizardCheck"><label for="wizardMode">What do you want to import?</label><select id="wizardMode"><option value="smartphone">JPEG photos (choose on laptop)</option><option value="airmtp">Originals (RAW and video)</option><option value="inbox">Previously imported originals (offline)</option><option value="dji">DJI Osmo wireless (photos and videos)</option><option value="usb">USB cable / SD card (Sony, DJI, others)</option></select><p id="wizardCameraHelp" class="notice"></p><details class="wizard-deps"><summary>Check optional tools and network</summary><div class="wizard-checks"><div><b>Python app</b><span class="ready" id="wizardPython">Ready</span></div><div><b>AirMTP</b><span id="wizardAir">Checking…</span></div><div><b>DJI wireless</b><span id="wizardDji">Checking…</span></div><div><b>Cloud backup (rclone)</b><span id="wizardRclone">Checking…</span></div><div><b>Wi-Fi and VPN controls</b><span id="wizardNetwork">Checking…</span></div></div><p id="wizardInstall" class="hint"></p><button id="wizardRefresh">Check again</button></details></section>
<section id="wizardCamera" hidden>
<div id="wizardAirOptions"><label for="wizardDates">Which originals should be received by default?</label><select id="wizardDates"><option value="week">Last 7 days</option><option value="month">Last 30 days</option><option value="all">All dates</option><option value="custom">Custom date range</option></select><div class="range" id="wizardCustomDates" hidden><label>From<input id="wizardFrom" type="date"></label><label>To<input id="wizardTo" type="date"></label></div><div class="wizard-types"><label class="checkline"><input id="wizardJpeg" type="checkbox">JPEG</label><label class="checkline"><input id="wizardRaw" type="checkbox">RAW</label><label class="checkline"><input id="wizardVideo" type="checkbox">Videos</label><label class="checkline"><input id="wizardOther" type="checkbox">Other images</label></div></div>
<div id="wizardJpegOptions"><label for="wizardRange">Default gallery date filter</label><select id="wizardRange"><option value="all">All dates</option><option value="latest">Latest date</option><option value="today">Today</option><option value="yesterday">Yesterday</option><option value="week">Last 7 days</option><option value="month">Last 30 days</option><option value="unknown">Unknown date</option></select><p class="hint">Choose individual photos after connecting.</p></div>
<div id="wizardNetOptions"><h3>Connection</h3><p id="wizardNetworkHelp" class="hint"></p><div id="wizardDirectOptions"><label for="wizardCameraProfile">Saved Sony DIRECT Wi-Fi</label><select id="wizardCameraProfile"></select></div><details id="wizardNetworkAdvanced"><summary>Advanced connection options</summary><label class="checkline"><input id="wizardManageWifi" type="checkbox">Manage Wi-Fi automatically</label><label class="checkline"><input id="wizardManageVpn" type="checkbox">Allow temporary NordVPN disconnect if needed</label><label class="checkline"><input id="wizardRestore" type="checkbox">Restore internet and VPN after transfer</label><label for="wizardInternet">Internet Wi-Fi to restore (optional)</label><select id="wizardInternet"></select></details><details id="wizardManualAddress"><summary>Manual address / AirMTP path</summary><div id="wizardJpegAddress"><label for="wizardCameraIP">Camera IP (optional)</label><input id="wizardCameraIP" placeholder="Auto-detect"></div><div id="wizardAirAddress"><label for="wizardAirIP">Camera IP (optional)</label><input id="wizardAirIP" placeholder="auto"><label for="wizardAirPath">AirMTP script (optional)</label><input id="wizardAirPath" placeholder="~/airmtp/airmtp.py"></div></details></div>
<div id="wizardUsbOptions" hidden><label for="wizardUsbAlbum">Default local folder (optional)</label><input id="wizardUsbAlbum" placeholder="Action 4"><label class="checkline"><input id="wizardUsbTree" type="checkbox" checked> Keep camera folder structure</label><label class="checkline"><input id="wizardUsbSkip" type="checkbox" checked> Reuse identical local originals</label></div><label class="checkline"><input id="wizardDateFolders" type="checkbox">Organise saved files into date folders</label></section>
<section id="wizardCloud" hidden><p>Choose where to keep your originals.</p><label for="wizardBackup">Backup preference</label><select id="wizardBackup"><option id="wizardDirect" value="direct">Cloud only (USB)</option><option value="local">This computer only</option><option value="later">Queue cloud backup for later</option><option value="drive">Automatically back up after saving</option></select><div id="wizardCloudOptions" hidden><label for="wizardRemote">Cloud account</label><select id="wizardRemote"></select><label for="wizardFolder">Cloud folder</label><input id="wizardFolder" placeholder="Sony-A6000"><p class="hint" id="wizardCloudHelp"></p><button id="wizardCloudSetup" class="quiet">Connect Google Drive</button><p class="hint" id="wizardDriveStatus" role="status"></p><button id="wizardCloudSettings" class="quiet">Other cloud settings</button></div><p class="hint">Only the files you select and save are queued. Existing jobs keep their original destinations.</p></section>
<p id="wizardMessage" class="hint" role="status"></p><div class="wizard-actions"><button id="wizardBack" class="quiet">Back</button><span class="spacer"></span><button id="wizardNext" class="primary">Continue</button></div>
</div></dialog>
<script>@@script@@</script></body></html>
"""

PAGE = PAGE.replace("@@style@@",Path(__file__).with_name("picker.css").read_text(encoding="utf-8")).replace(
    "@@script@@",Path(__file__).with_name("picker.js").read_text(encoding="utf-8"))


def capture_day(value):
    # Sony normally reports an ISO timestamp; accept common compact or
    # EXIF-style year-first dates without guessing day/month order.
    match = re.match(r"^(\d{4})[-/:]?(\d{2})[-/:]?(\d{2})(?!\d)", str(value).strip())
    if not match:
        return ""
    try:
        return date(*(int(part) for part in match.groups())).isoformat()
    except ValueError:
        return ""


def photo_key(photo):
    resource = urllib.parse.urlsplit(photo["full"])
    # Independent of the camera's changing IP address and port.
    identity = [photo["name"], photo["date"], photo["size"], resource.path, resource.query]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()



MEDIA_TYPES = {
    "jpeg": (".jpg", ".jpeg"),
    "raw": (".arw", ".nef", ".cr2", ".cr3", ".raf", ".dng", ".rw2", ".orf", ".srw"),
    "video": (".mp4", ".mts", ".m2ts", ".mov", ".avi", ".mxf"),
    "other": (".heif", ".heic", ".tif", ".tiff", ".png"),
}
USB_MEDIA_TYPES = {**MEDIA_TYPES,
                   "video": MEDIA_TYPES["video"]+(".m4v",),
                   "other": MEDIA_TYPES["other"]+(".lrf",".thm",".srt",".wav",".xmp",".cpi",".mpl",".bdm")}
MEDIA_EXTENSIONS = frozenset(ext for values in USB_MEDIA_TYPES.values() for ext in values)
STAGING_NAME = ".airmtp-inbox"


def media_type(name):
    ext = Path(name).suffix.lower()
    return next((kind for kind, values in USB_MEDIA_TYPES.items() if ext in values), "other")


class AirMTP:
    """Run upstream AirMTP as a separate program, once per import batch.

    Sony MTP sessions end after each invocation, so keep completed originals
    in a private local inbox for subsequent browsing, selection and copying.
    """
    def __init__(self, output):
        self.output = Path(output).expanduser().resolve()
        self.inbox = self.output / STAGING_NAME
        self.photos = []
        self.lock = threading.RLock()
        self.inbox.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.inbox.is_symlink() or not self.inbox.resolve().is_relative_to(self.output):
            raise ValueError("Unsafe AirMTP inbox path.")

    @staticmethod
    def script(path=""):
        candidates = [Path(path).expanduser()] if path else [
            Path.home() / "airmtp" / "airmtp.py",
            Path.home() / "airmtp-master" / "airmtp.py",
            Path(__file__).resolve().parent / "airmtp" / "airmtp.py",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return candidate.resolve()
        raise RuntimeError("AirMTP not found. Run git clone https://github.com/shezi/airmtp.git ~/airmtp while online, or enter the path to its airmtp.py.")

    @staticmethod
    def options(config):
        ip = str(config.get("ip") or "auto").strip()
        if ip != "auto":
            ip = private_address(ip)
        kinds = config.get("types") or ["jpeg", "raw", "video", "other"]
        if not isinstance(kinds, list) or not kinds or any(k not in MEDIA_TYPES for k in kinds):
            raise ValueError("Choose valid file types for AirMTP.")
        dates = []
        for key in ("start", "end"):
            value = config.get(key, "")
            try:
                dates.append(date.fromisoformat(value) if value else None)
            except (TypeError, ValueError):
                raise ValueError("Enter valid AirMTP start and end dates.")
        if all(dates) and dates[0] > dates[1]:
            raise ValueError("Start date must be before end date.")
        args = ["--ipaddress", ip, "--action", "getfiles",
                "--extlist", *sorted({x[1:] for k in kinds for x in MEDIA_TYPES[k]}),
                "--cameratransferlist", "ignore", "--downloadhistory", "ignore",
                "--ifexists", "uniquename", "--realtimedownload", "disabled",
                "--camerasleepwhendone", "yes", "--maxclockdeltabeforesync", "disablesync",
                "--dirnamespec", "@capturedate@/@capturetime@/@slotnumber@"]
        for flag, value in zip(("--startdate", "--enddate"), dates):
            if value:
                args.extend([flag, value.strftime("%m/%d/%y")])
        return args

    def ingest(self, script, args, flow):
        # Isolate incomplete batches, and report actual file growth rather than
        # guessing a percentage before the camera has supplied its listing.
        pending = Path(tempfile.mkdtemp(prefix="partial-", dir=self.inbox))
        log = pending / "transfer.log"
        cmd = [sys.executable, "-u", str(script), *args, "--outputdir", str(pending)]
        start = time.monotonic()
        last_change = last_sample = start
        previous_bytes = previous_log = 0
        speed = 0
        flow.import_activity = {"active": True, "stage": "Waiting for camera discovery", "bytes": 0,
                                "files": 0, "elapsed": 0, "idle": 0, "log": "", "speed": 0}
        with log.open("wb") as handle:
            proc = subprocess.Popen(cmd, cwd=script.parent, stdin=subprocess.DEVNULL,
                                    stdout=handle, stderr=subprocess.STDOUT,
                                    env={**os.environ, "LC_ALL": "C"})
            self.process = proc
            try:
                while True:
                    now = time.monotonic()
                    total = count = 0
                    newest = ("", 0)
                    for item in pending.rglob("*"):
                        if item == log or item.is_symlink():
                            continue
                        try:
                            st = item.stat()
                            if not item.is_file():
                                continue
                        except OSError:
                            continue
                        count += int(item.suffix.lower() in MEDIA_EXTENSIONS)
                        total += st.st_size
                        if st.st_mtime >= newest[1]:
                            newest = (item.name, st.st_mtime)
                    log_size = log.stat().st_size
                    with log.open("rb") as read:
                        read.seek(max(0, log_size - 6000))
                        tail = read.read().decode("utf-8", "replace").replace("\r", "\n").strip()
                    if total != previous_bytes or log_size != previous_log:
                        last_change = now
                    speed = max(0, total - previous_bytes) / max(0.25, now - last_sample)
                    previous_bytes, previous_log, last_sample = total, log_size, now
                    idle = int(now - last_change)
                    stage = "Receiving originals" if total else "Waiting for camera / reading card"
                    if idle >= 20:
                        stage = "No new transfer activity"
                    flow.import_activity = {"active": True, "stage": stage, "bytes": total, "files": count,
                                            "file": newest[0], "elapsed": int(now - start), "idle": idle,
                                            "speed": speed, "log": tail}
                    if proc.poll() is not None:
                        break
                    if flow.stop_event.is_set() or flow.import_cancel.is_set():
                        raise InterruptedError("AirMTP cancelled. Unfinished batch is quarantined; earlier imports are intact.")
                    if not total and now - start >= 300:
                        raise RuntimeError("No file data received after 5 minutes. Check camera registration, the current Wi-Fi and the live AirMTP log. Try a smaller date range or the camera IP.")
                    if idle >= 180:
                        raise RuntimeError("No AirMTP output or file growth for 3 minutes. Check same Wi-Fi, registered computer, VPN and camera IP. Retry after exiting Send to Computer.")
                    if now - start > 6 * 3600:
                        raise RuntimeError("AirMTP exceeded its six-hour import limit.")
                    time.sleep(1)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        proc.kill(); proc.wait()
                self.process = None
        if proc.returncode:
            raise RuntimeError("AirMTP import failed. Check Send to Computer, the camera's registered computer and its IP. Partial files were kept out of the gallery.\n" + tail[-1800:])
        done = pending.with_name("batch-" + pending.name.removeprefix("partial-"))
        pending.rename(done)
        flow.import_activity = {**flow.import_activity, "active": False, "stage": "Import complete", "speed": 0}
        flow.message = "AirMTP finished. Originals are in the local inbox."

    def catalogue(self):
        self.photos = []
        for batch in sorted(self.inbox.glob("batch-*"), reverse=True):
            if not batch.is_dir() or batch.is_symlink():
                continue
            for path in sorted(batch.rglob("*")):
                if path.suffix.lower() not in MEDIA_EXTENSIONS or path.is_symlink() or not path.is_file():
                    continue
                if not path.resolve().is_relative_to(batch.resolve()):
                    continue
                parts = path.relative_to(batch).parts
                # AirMTP's capture date/time renaming tokens, not import time.
                day = capture_day(parts[0]) if len(parts) >= 4 else ""
                stamp = day
                if day and re.fullmatch(r"\d{6}", parts[1]):
                    stamp += "T" + ":".join(parts[1][i:i+2] for i in (0, 2, 4))
                size = path.stat().st_size
                if not size:
                    continue
                # Batch-specific identity avoids false matches across cameras.
                resource = "airmtp://inbox/" + urllib.parse.quote(str(path.relative_to(self.inbox)))
                self.photos.append({"name": path.name, "date": stamp, "quality": path.suffix[1:].upper(),
                                    "size": size, "full": resource, "local": path, "media": media_type(path.name),
                                    "previewable": path.suffix.lower() in MEDIA_TYPES["jpeg"]})
        return self.photos

    def preview(self, photo):
        if not photo["previewable"]:
            raise ValueError("Original format has no browser JPEG preview.")
        with photo["local"].open("rb") as f:
            data = f.read(32 * 1024 * 1024 + 1)
        if len(data) > 32 * 1024 * 1024 or not data.startswith(b"\xff\xd8"):
            raise ValueError("JPEG preview unavailable.")
        return data

    def download(self, photo, output):
        # Atomic local copy with collision protection. The inbox stays intact.
        output.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=output, prefix=".airmtp-save-", delete=False) as target:
                temp = Path(target.name)
                with photo["local"].open("rb") as source:
                    shutil.copyfileobj(source, target, 1024 * 1024)
            if temp.stat().st_size != photo["size"]:
                raise IOError("Inbox file changed; no file was saved.")
            os.utime(temp, (photo["local"].stat().st_atime, photo["local"].stat().st_mtime))
            base = Path(photo["name"])
            for i in range(10000):
                path = output / (base.name if i == 0 else f"{base.stem}-{i}{base.suffix}")
                try:
                    if os.name=="nt":
                        os.rename(temp,path)  # Windows rename refuses to replace an existing file.
                    else:
                        os.link(temp,path)
                    return path.name
                except FileExistsError:
                    continue
            raise IOError("Too many duplicate filenames.")
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)



class InstanceAlreadyRunning(RuntimeError):
    """The media folder is locked by another process."""


class Workflow:
    """Local network recovery and explicitly authorised file-only cloud queue."""
    DEFAULTS = {"manage_wifi": True, "manage_vpn": True, "restore_after": True,
                "queue_uploads": False, "auto_upload": False, "camera_uuid": "",
                "internet_uuid": "", "remote": "", "remote_folder": "Sony-A6000",
                "vpn_required": False}
    UI_DEFAULTS = {"setup_complete":False,"theme":"aero","accent":"amber","mode":"smartphone",
                   "sort":"newest","range":"all","media":"all","saved":"all","group":True,
                   "tile":200,"date_folders":False,"camera_address":"","air_path":"",
                   "air_ip":"auto","air_preset":"week","air_start":"","air_end":"",
                   "air_jpeg":True,"air_raw":True,"air_video":True,"air_other":True,
                   "usb_album":"","usb_tree":True,"usb_skip_identical":True,"usb_direct":False,"import_view":"grid","library_view":"grid"}

    @classmethod
    def validate_ui(cls, incoming, existing=None):
        if not isinstance(incoming,dict):
            raise ValueError("Invalid display preferences.")
        result={**cls.UI_DEFAULTS,**(existing or {})}
        choices={"theme":("system","dark","light","aero"),"accent":("amber","blue","green"),
                 "mode":("smartphone","airmtp","inbox","dji","usb"),"sort":("newest","oldest","name","namedesc","largest","smallest","selected"),
                 "range":("all","latest","today","yesterday","week","month","unknown"),
                 "media":("all","jpeg","raw","video","other"),"saved":("all","new","saved","cloud","match","selected"),
                 "air_preset":("week","month","all","custom"),"import_view":("grid","large","list","filmstrip","masonry"),"library_view":("grid","large","list","filmstrip","masonry")}
        for key,value in incoming.items():
            if key not in cls.UI_DEFAULTS:
                raise ValueError("Unknown display preference: "+str(key))
            if key in choices:
                if value not in choices[key]:
                    raise ValueError("Invalid preference: "+key)
            elif key=="tile":
                if type(value) is not int or not 130<=value<=340:
                    raise ValueError("Thumbnail size must be between 130 and 340.")
            elif type(cls.UI_DEFAULTS[key]) is bool:
                if type(value) is not bool:
                    raise ValueError("Invalid toggle: "+key)
            else:
                if not isinstance(value,str) or len(value)>500 or any(ord(c)<32 for c in value):
                    raise ValueError("Invalid text preference: "+key)
                if key=="usb_album":
                    value="/".join(album_parts(value))
                if key=="camera_address" and value:
                    value=private_address(value)
                if key=="air_ip" and value and value!="auto":
                    value=private_address(value)
                if key in ("air_start","air_end") and value:
                    value=date.fromisoformat(value).isoformat()
            result[key]=value
        if result["air_start"] and result["air_end"] and result["air_start"]>result["air_end"] and result["air_preset"]=="custom":
            raise ValueError("Original import date range is reversed.")
        return result

    def __init__(self, output, runner=None):
        self.output = Path(output).expanduser().resolve()
        self.runner = runner or self.command
        self.real_commands = runner is None
        self.manual_network = self.real_commands and (not sys.platform.startswith("linux") or not shutil.which("nmcli"))
        self.cloud_setup = {"state":"idle","remote":"","message":""}
        self.cloud_lock = threading.Lock()
        self.profile_lock = threading.Lock()
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.wake = threading.Event()
        self.thread = None
        self.camera_active = False
        self.progress = {}
        self.import_activity = {}
        self.import_cancel = threading.Event()
        self.upload_blocker = ""
        self.message = ""
        self.manual_upload = False
        self.output.mkdir(parents=True, exist_ok=True)
        self.db_path = self.output / ".sony-picker-v4.sqlite3"
        # One running production manager per import directory. Test doubles
        # deliberately bypass this process lock to test reopening the database.
        self.instance_lock = None
        if self.real_commands:
            lockpath=self.output / ".sony-picker-v4.lock"
            if lockpath.is_symlink():
                raise ValueError("Workflow lock must not be a symlink.")
            fd=os.open(lockpath,os.O_CREAT|os.O_RDWR|getattr(os,"O_NOFOLLOW",0),0o600)
            self.instance_lock=os.fdopen(fd,"r+b")
            try:
                if os.name=="nt":
                    if os.fstat(fd).st_size==0:
                        self.instance_lock.write(b"0");self.instance_lock.flush()
                    self.instance_lock.seek(0)
                    msvcrt.locking(fd,msvcrt.LK_NBLCK,1)
                else:
                    fcntl.flock(self.instance_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except OSError:
                self.instance_lock.close()
                raise InstanceAlreadyRunning("Another Sony Photo Picker is running for this folder. Close it first.")
        if self.db_path.is_symlink():
            raise ValueError("Workflow database must not be a symlink.")
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS jobs(
                  id INTEGER PRIMARY KEY, path TEXT NOT NULL, sha256 TEXT NOT NULL,
                  md5 TEXT NOT NULL, bytes INTEGER NOT NULL, remote TEXT NOT NULL,
                  dest TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                  attempts INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
                  verification TEXT NOT NULL DEFAULT '', updated REAL NOT NULL,
                  UNIQUE(path, sha256, remote, dest));
                UPDATE jobs SET status='pending', error='Interrupted; ready to retry'
                  WHERE status='uploading';
            """)
            media_tools.setup(db)
        os.chmod(self.db_path, 0o600)
        self.trips = Trips(self)

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def command(args, timeout=15):
        try:
            result = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                                    env={**os.environ, "LC_ALL": "C"})
        except FileNotFoundError:
            raise RuntimeError(f"{args[0]} is not installed.")
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{args[0]} timed out.")
        if result.returncode:
            raise RuntimeError(f"{args[0]}: {(result.stderr or result.stdout).strip()[-600:] or 'command failed'}")
        return result.stdout.strip()

    def get(self, key, default=None):
        with self.db() as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def put(self, key, value):
        with self.db() as db:
            db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (key, json.dumps(value)))

    def settings(self):
        result={**self.DEFAULTS, **self.get("preferences", {})}
        result["ui"]={**self.UI_DEFAULTS,**result.get("ui",{})}
        if self.manual_network:
            result.update(manage_wifi=False,manage_vpn=False,camera_uuid="",internet_uuid="",vpn_required=False)
        return result

    @staticmethod
    def profile_id(value):
        if value and not re.fullmatch(r"[a-fA-F0-9-]{36}", value):
            raise ValueError("Choose a valid saved NetworkManager profile.")
        return value

    @staticmethod
    def remote_name(value):
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_. -]{0,79}", value):
            raise ValueError("Choose an authorised rclone remote.")
        return value

    @staticmethod
    def remote_folder(value):
        value = str(value).strip().strip("/")
        if not value or len(value) > 180 or any(p in ("", ".", "..") for p in value.split("/")) or re.search(r"[\\:\x00-\x1f]", value):
            raise ValueError("Choose a non-empty cloud folder, e.g. Sony-A6000/Trip.")
        return value

    def validated_preferences(self, incoming):
        current = self.settings()
        if not isinstance(incoming, dict):
            raise ValueError("Invalid settings.")
        for key in ("manage_wifi", "manage_vpn", "restore_after", "queue_uploads", "auto_upload"):
            if key in incoming:
                if type(incoming[key]) is not bool:
                    raise ValueError("Invalid setting: "+key)
                current[key] = incoming[key]
        for key in ("camera_uuid", "internet_uuid"):
            if key in incoming:
                current[key] = self.profile_id(str(incoming[key]))
        if "remote" in incoming:
            current["remote"] = self.remote_name(str(incoming["remote"])) if incoming["remote"] else ""
        if "remote_folder" in incoming:
            current["remote_folder"] = self.remote_folder(incoming["remote_folder"])
        if "ui" in incoming:
            current["ui"]=self.validate_ui(incoming["ui"],current["ui"])
        if current["queue_uploads"] and not current["remote"]:
            raise ValueError("Choose an authorised rclone remote before enabling cloud backup.")
        if current["camera_uuid"] and current["camera_uuid"] == current["internet_uuid"]:
            raise ValueError("Camera and internet profiles must be different.")
        if self.manual_network:
            current.update(manage_wifi=False,manage_vpn=False,camera_uuid="",internet_uuid="",vpn_required=False)
        return current

    def configure(self, incoming):
        current=self.validated_preferences(incoming)
        self.put("preferences", current)
        self.wake.set()
        return current

    def validate_transfer_profile(self, values):
        if not isinstance(values, dict):
            raise ValueError("Invalid transfer setup.")
        ui=self.validate_ui(values.get("ui", {}))
        keys=("mode","sort","range","media","saved","group","tile","date_folders",
              "camera_address","air_path","air_ip","air_preset","air_start","air_end",
              "air_jpeg","air_raw","air_video","air_other","usb_album","usb_tree","usb_skip_identical","usb_direct","import_view","library_view")
        remote=self.remote_name(values["remote"]) if values.get("remote") else ""
        switches={}
        for k in ("queue_uploads","auto_upload","manage_wifi","manage_vpn","restore_after"):
            v=values.get(k,self.DEFAULTS[k])
            if type(v) is not bool:
                raise ValueError("Invalid profile toggle.")
            switches[k]=v
        if (switches["queue_uploads"] or (ui["mode"]=="usb" and ui["usb_direct"])) and not remote:
            raise ValueError("Choose a cloud remote first.")
        if ui["mode"]=="airmtp" and not any(ui[k] for k in ("air_jpeg","air_raw","air_video","air_other")):
            raise ValueError("Choose at least one original file type.")
        camera=self.profile_id(values.get("camera_uuid",""))
        internet=self.profile_id(values.get("internet_uuid",""))
        if camera and camera==internet:
            raise ValueError("Choose different Wi-Fi profiles.")
        return {"ui":{k:ui[k] for k in keys},"remote":remote,
                "remote_folder":self.remote_folder(values.get("remote_folder","Sony-A6000")),
                "camera_uuid":camera,"internet_uuid":internet,**switches}

    def transfer_profiles(self, action="list", name="", values=None):
        # Profile editing has no network side effects and must never wait for
        # a long-running upload holding the network/transfer lock.
        with self.profile_lock:
            profiles=self.get("transfer_profiles", {})
            if action=="list":
                return {"profiles":profiles}
            if not isinstance(name,str) or not re.fullmatch(r"[\w .()-]{1,60}",name) or not name.strip():
                raise ValueError("Enter a profile name (up to 60 characters).")
            name=name.strip()
            if action=="delete":
                profiles.pop(name,None)
            elif action=="save":
                if name not in profiles and len(profiles)>=50:
                    raise ValueError("At most 50 transfer profiles.")
                profiles[name]=self.validate_transfer_profile(values)
            else:
                raise ValueError("Unknown profile action.")
            self.put("transfer_profiles", profiles)
            return {"profiles":profiles}

    def mode_setups(self, action="list", mode="", values=None):
        """Independent reusable setups; wizard activation is one transaction."""
        with self.profile_lock:
            setups=self.get("mode_setups", {})
            if action=="list":
                return {"setups":setups}
            if mode not in ("smartphone","airmtp","inbox","dji","usb"):
                raise ValueError("Choose a valid transfer mode.")
            if action in ("save","save-and-apply"):
                profile=self.validate_transfer_profile(values)
                if profile["ui"]["mode"]!=mode:
                    raise ValueError("Transfer setup does not match its mode.")
                setups[mode]=profile
                if action=="save-and-apply":
                    if not self.lock.acquire(blocking=False):
                        raise RuntimeError("A transfer is active. Pause uploads after the current file or finish the camera session before applying setup.")
                    try:
                        if self.camera_active or self.get("recovery") or self.import_activity.get("active"):
                            raise RuntimeError("Finish the camera session and restore internet before applying setup.")
                        current=self.validated_preferences({**profile,"ui":{**profile["ui"],"setup_complete":True}})
                        with self.db() as db:
                            db.executemany("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                           (("preferences",json.dumps(current)),("mode_setups",json.dumps(setups))))
                        self.wake.set()
                        return {"setups":setups,"settings":current}
                    finally:
                        self.lock.release()
            elif action=="delete":
                setups.pop(mode,None)
            else:
                raise ValueError("Unknown setup action.")
            self.put("mode_setups", setups)
            return {"setups":setups}

    def profiles(self, active=False):
        if self.manual_network:
            return []
        args = ["nmcli", "-t", "-e", "no", "-f", "UUID,TYPE,DEVICE,NAME", "connection", "show"]
        if active:
            args.append("--active")
        result = []
        for line in self.runner(args, 8).splitlines():
            parts = line.split(":", 3)
            if len(parts) != 4:
                continue
            uid, kind, device, name = parts
            if not re.fullmatch(r"[a-fA-F0-9-]{36}",uid):
                continue
            if kind not in ("wifi", "802-11-wireless", "ethernet", "802-3-ethernet"):
                continue
            result.append({"uuid":uid,"kind":"wifi" if kind in ("wifi","802-11-wireless") else "ethernet",
                           "device":device,"name":name,"camera": "DIRECT-" in name.upper()})
        return result

    def vpn_status(self):
        if self.manual_network:
            return {"state":"manual","server":"","detail":"Use your OS VPN app."}
        try:
            text = self.runner(["nordvpn","status"], 8)
        except RuntimeError as exc:
            return {"state":"unavailable","server":"","detail":str(exc)}
        status = re.search(r"^Status:\s*(.+)$",text,re.M|re.I)
        hostname = re.search(r"^Hostname:\s*([A-Za-z0-9.-]+)\s*$",text,re.M|re.I)
        value = status.group(1).strip().lower() if status else "unknown"
        return {"state":value,"server":hostname.group(1) if hostname else "","detail":""}

    def remotes(self):
        try:
            names = self.runner(["rclone","listremotes"],10).splitlines()
            return [n[:-1] for n in names if n.endswith(":") and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_. -]{0,79}",n[:-1])], ""
        except Exception as exc:
            return [], str(exc)

    def cloud_location(self,remote,path=""):
        if self.camera_active or self.get("recovery"):
            raise RuntimeError("Restore internet before opening cloud files.")
        if not isinstance(remote,str) or not isinstance(path,str):
            raise ValueError("Invalid cloud location.")
        names,error=self.remotes()
        if error or remote not in names:
            raise ValueError("Choose an authorized rclone account.")
        return self.remote_name(remote)+":"+(self.remote_folder(path) if path else "")

    def cloud_list(self,remote,path=""):
        destination=self.cloud_location(remote,path)
        path=self.remote_folder(path) if path else ""
        raw=self.runner(["rclone","lsjson",destination,"--no-mimetype"],45)
        entries=json.loads(raw)
        if not isinstance(entries,list):
            raise RuntimeError("Cloud provider did not return a directory listing.")
        rows=[]
        for entry in entries:
            if not isinstance(entry,dict):
                continue
            name=entry.get("Name")
            if not isinstance(name,str) or not name or any(ord(ch)<32 for ch in name):
                continue
            directory=entry.get("IsDir") is True
            navigable=directory and name not in (".","..") and not re.search(r"[\\/:]",name)
            child=(path+"/"+name if path else name) if navigable else ""
            if navigable:
                try:
                    child=self.remote_folder(child)
                except ValueError:
                    navigable=False
            rows.append({"name":name,"directory":directory,"navigable":navigable,
                         "path":child if navigable else "","size":max(0,int_or(entry.get("Size"))),
                         "modified":str(entry.get("ModTime") or "")[:80]})
        rows.sort(key=lambda x:(not x["directory"],x["name"].casefold()))
        return {"remote":remote,"path":path,"entries":rows}

    def cloud_mkdir(self,remote,path,name):
        if not isinstance(name,str) or "/" in name or not name.strip() or name!=name.strip():
            raise ValueError("Enter one folder name, not a path.")
        name=self.remote_folder(name)
        parent=self.cloud_location(remote,path)
        path=self.remote_folder(path) if path else ""
        destination=parent+("/" if path else "")+name
        self.runner(["rclone","mkdir",destination],45)
        return {"path":(path+"/"+name if path else name),"message":"Cloud folder ready."}

    def setup_drive(self, name):
        """Use rclone's installed OAuth client; never expose its token or log."""
        name=self.remote_name(name)
        if self.camera_active or self.get("recovery"):
            raise RuntimeError("Finish the camera session and restore internet before connecting Drive.")
        if not shutil.which("rclone") and self.real_commands:
            raise RuntimeError("Install rclone first, then refresh setup.")
        with self.cloud_lock:
            if self.cloud_setup["state"]=="running":
                raise RuntimeError("A Google Drive connection is already being set up.")
            names,error=self.remotes()
            if error:
                raise RuntimeError("Cannot read existing rclone remotes. Check your rclone installation.")
            if name.casefold() in {n.casefold() for n in names}:
                raise ValueError("That remote already exists. Select it, or choose a different name.")
            self.cloud_setup={"state":"running","remote":name,"message":"Waiting for Google sign-in in your browser."}
            def authenticate():
                try:
                    # config create takes default responses; local OAuth opens a browser.
                    # Do not return config output: it can contain sensitive access tokens.
                    if self.real_commands:
                        result=subprocess.run(["rclone","config","create",name,"drive","scope","drive.file","config_is_local","true"],
                                              stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=600)
                        if result.returncode:
                            raise RuntimeError("Google authorization did not complete.")
                    else:
                        self.runner(["rclone","config","create",name,"drive","scope","drive.file","config_is_local","true"],600)
                    self.runner(["rclone","lsd",name+":","--max-depth","1"],45)
                    self.cloud_setup={"state":"ready","remote":name,"message":"Google Drive connected. Select it as your cloud destination."}
                except Exception:
                    self.cloud_setup={"state":"failed","remote":name,"message":"Could not verify Google Drive. Check the browser, network and rclone configuration; an incomplete remote may exist. Use a different name or repair it with rclone config."}
            threading.Thread(target=authenticate,daemon=True,name="drive-oauth").start()
        return dict(self.cloud_setup)

    def test_remote(self,name):
        name=self.remote_name(name)
        if self.camera_active or self.get("recovery"):
            raise RuntimeError("Restore internet first.")
        names,error=self.remotes()
        if error or name not in names:
            raise ValueError("Choose an existing rclone remote.")
        try:
            self.runner(["rclone","lsd",name+":","--max-depth","1"],45)
        except Exception:
            raise RuntimeError("Remote access test failed. Check its authorization and internet connection.")
        return {"message":"Remote is reachable. No files were uploaded."}

    def switch(self, uid):
        self.profile_id(uid)
        if not uid:
            raise ValueError("Select a Wi-Fi profile first.")
        self.runner(["nmcli","--wait","35","connection","up","uuid",uid],45)
        if uid not in {p["uuid"] for p in self.profiles(True)}:
            raise RuntimeError("NetworkManager did not confirm the selected profile.")

    def prepare(self, airmtp=False, dji=False):
        external = airmtp or dji
        with self.lock:
            cfg = self.settings()
            if self.get("recovery"):
                # Refreshing the current camera must not replace the original
                # pre-camera recovery point.
                if not self.camera_active or bool(self.get("recovery").get("airmtp")) != airmtp or bool(self.get("recovery").get("dji")) != dji:
                    raise RuntimeError("An interrupted network session needs recovery first. Click Restore internet.")
                return
            if self.manual_network:
                self.put("recovery",{"manual":True,"airmtp":airmtp,"dji":dji})
                self.camera_active=True
                self.message="Manual network session. Uploads are blocked until internet is confirmed."
                return
            active = []
            saved = []
            if cfg["manage_wifi"] or dji:
                saved = self.profiles()
                active = self.profiles(True)
            elif cfg["manage_vpn"] or cfg["queue_uploads"]:
                try:
                    active = self.profiles(True)
                except Exception:
                    pass
            previous = next((x["uuid"] for x in active if x["kind"]=="wifi" and not x["camera"] and x["uuid"]!=cfg["camera_uuid"]), "")
            # AirMTP must stay on the network the camera is actually using.
            target = (previous if external else "") or cfg["internet_uuid"] or previous
            if not target:
                target = next((x["uuid"] for x in active if x["kind"]=="ethernet" and not x["camera"]), "")
            camera = "" if external else cfg["camera_uuid"]
            if (dji or (airmtp and cfg["manage_wifi"])) and not target:
                raise RuntimeError("Connect to your normal Wi-Fi first, or choose its saved internet profile.")
            if not external and cfg["manage_wifi"] and not camera:
                current = [p for p in active if p["kind"]=="wifi" and p["camera"]]
                candidates = current or [p for p in saved if p["kind"]=="wifi" and p["camera"]]
                if len(candidates) == 1:
                    camera = candidates[0]["uuid"]
                else:
                    raise RuntimeError("Select your saved Sony DIRECT Wi-Fi profile. Join it manually once to save its password.")
            if camera and target == camera:
                raise RuntimeError("Internet profile cannot be the selected camera network.")
            if not external and cfg["manage_wifi"] and camera not in {x["uuid"] for x in saved if x["kind"]=="wifi"}:
                raise RuntimeError("Camera profile is not a saved Wi-Fi connection.")
            if (cfg["manage_wifi"] or dji) and target and target not in {x["uuid"] for x in saved if not x["camera"]}:
                raise RuntimeError("Choose a saved non-camera internet profile.")
            vpn = self.vpn_status() if cfg["manage_vpn"] else {"state":"unmanaged","server":""}
            if cfg["manage_vpn"] and vpn["state"] not in ("connected","disconnected","unavailable"):
                raise RuntimeError("Cannot safely determine NordVPN state. Wait for NordVPN or turn off automatic VPN management.")
            if cfg["manage_vpn"] and vpn["state"]=="unavailable" and shutil.which("nordvpn"):
                raise RuntimeError("NordVPN status is unavailable. Check its daemon or turn off automatic VPN management.")
            if (vpn["state"]=="connected" or cfg["restore_after"] or cfg["queue_uploads"]) and not target and cfg["manage_wifi"]:
                raise RuntimeError("Choose your preferred saved internet Wi-Fi profile before starting an automatic camera session.")
            snapshot = {"internet_uuid":target,"previous_wifi":previous,"camera_uuid":camera,
                        "vpn_was_connected":vpn["state"]=="connected","vpn_server":vpn["server"],
                        "vpn_changed":False,"wifi_changed":False,"airmtp":airmtp,"dji":dji}
            # Save recovery information before touching the system.
            self.put("recovery",snapshot)
            if target:
                cfg["internet_uuid"] = target
            if camera:
                cfg["camera_uuid"] = camera
            if vpn["state"]=="connected":
                cfg["vpn_required"] = True
            self.put("preferences",cfg)
            try:
                if vpn["state"]=="connected":
                    snapshot["vpn_changed"]=True
                    self.put("recovery",snapshot)
                    self.runner(["nordvpn","disconnect"],30)
                    if self.vpn_status()["state"]!="disconnected":
                        raise RuntimeError("NordVPN did not confirm disconnection.")
                transfer_network = target if airmtp else camera
                if not dji and cfg["manage_wifi"] and transfer_network not in {x["uuid"] for x in active}:
                    snapshot["wifi_changed"]=True
                    self.put("recovery",snapshot)
                    self.switch(transfer_network)
                if cfg["manage_vpn"] and vpn["state"]=="connected" and self.vpn_status()["state"]=="connected":
                    # Network changes can retrigger NordVPN auto-connect.
                    self.runner(["nordvpn","disconnect"],30)
                    if self.vpn_status()["state"]!="disconnected":
                        raise RuntimeError("NordVPN reconnected after the Wi-Fi switch. Check its auto-connect settings.")
                self.camera_active=True
            except Exception as exc:
                try:
                    self.restore()
                except Exception as restore_error:
                    raise RuntimeError(f"{exc}; restoration also needs attention: {restore_error}") from exc
                raise

    def restore(self, internet_override="", confirmed=False):
        with self.lock:
            cfg=self.settings()
            rec=self.get("recovery")
            if self.manual_network:
                if not confirmed and not (rec and rec.get("airmtp")):
                    self.camera_active=False
                    raise RuntimeError("Reconnect your normal Wi-Fi and VPN manually, then click Confirm internet restored.")
                self.camera_active=False
                self.put("recovery",None)
                self.message="Normal internet connection confirmed. Cloud queue can continue."
                self.wake.set()
                return {"message":self.message,"settings":cfg}
            target=self.profile_id(internet_override) if internet_override else (rec or {}).get("internet_uuid") or cfg["internet_uuid"]
            # A manual restore without a managed session is allowed only with an
            # explicit or previously configured internet profile.
            self.camera_active=False
            if target:
                candidates=self.profiles()
                valid=next((x for x in candidates if x["uuid"]==target and not x["camera"]),None)
                if not valid or target==(rec or {}).get("camera_uuid") or target==cfg["camera_uuid"]:
                    raise RuntimeError("Select a saved internet profile, not the camera.")
                if target not in {x["uuid"] for x in self.profiles(True)}:
                    self.switch(target)
                cfg["internet_uuid"]=target
                self.put("preferences",cfg)
            else:
                # Do not guess which network the user wants after a camera session.
                active=self.profiles(True)
                if any(x["camera"] or (rec and x["uuid"]==rec.get("camera_uuid")) for x in active):
                    raise RuntimeError("Choose your previous internet Wi-Fi and click Restore internet.")
                if not active:
                    raise RuntimeError("No active internet profile; reconnect manually then retry.")
            if rec and rec.get("vpn_was_connected"):
                status=self.vpn_status()
                if status["state"]!="connected":
                    args=["nordvpn","connect"]
                    server=rec.get("vpn_server","")
                    if re.fullmatch(r"[A-Za-z0-9.-]+\.nordvpn\.com",server):
                        args.append(server.removesuffix(".nordvpn.com"))
                    self.runner(args,60)
                if self.vpn_status()["state"]!="connected":
                    raise RuntimeError("Internet Wi-Fi restored, but NordVPN is not connected. Retry Restore internet.")
            self.put("recovery",None)
            self.message="Internet profile restored. Cloud queue can continue when authorised."
            self.wake.set()
            return {"message":self.message,"settings":self.settings()}

    @staticmethod
    def hashes(path):
        sha=hashlib.sha256(); md5=hashlib.md5(usedforsecurity=False); size=0
        with path.open("rb") as f:
            while True:
                b=f.read(1024*1024)
                if not b:
                    break
                size+=len(b);sha.update(b);md5.update(b)
        return sha.hexdigest(),md5.hexdigest(),size

    def safe_photo(self, relative):
        path=(self.output / relative).resolve()
        if not path.is_relative_to(self.output) or not path.is_file() or path.suffix.lower() not in MEDIA_EXTENSIONS or STAGING_NAME in path.relative_to(self.output).parts:
            raise ValueError("Only saved media outside the AirMTP inbox can be queued.")
        return path

    def enqueue(self, relative, cfg=None):
        cfg=cfg or self.settings()
        remote=self.remote_name(cfg["remote"])
        folder=self.remote_folder(cfg["remote_folder"])
        path=self.safe_photo(relative)
        relative=str(path.relative_to(self.output))
        sha,md5,size=self.hashes(path)
        dest=folder+"/"+Path(relative).as_posix()
        with self.db() as db:
            cursor=db.execute("INSERT OR IGNORE INTO jobs(path,sha256,md5,bytes,remote,dest,updated) VALUES(?,?,?,?,?,?,?)",
                              (relative,sha,md5,size,remote,dest,time.time()))
            inserted=cursor.rowcount>0
        self.wake.set()
        return inserted

    def enqueue_existing(self):
        cfg=self.settings()
        count=0;errors=[]
        # Explicit user action only: existing JPEGs beneath the chosen output.
        for path in self.output.rglob("*"):
            if path.is_file() and path.suffix.lower() in MEDIA_EXTENSIONS and STAGING_NAME not in path.relative_to(self.output).parts and not path.is_symlink():
                try:
                    count+=self.enqueue(str(path.relative_to(self.output)),cfg)
                except Exception as exc:
                    errors.append(str(exc))
        return {"queued":count,"errors":errors[:10]}

    def summary(self, status="all", query="", offset=0):
        if status not in ("all","pending","uploading","uploaded","failed"):
            raise ValueError("Invalid upload status.")
        if type(offset) is not int or offset < 0:
            raise ValueError("Invalid page.")
        query=str(query)[:200]
        where="WHERE instr(lower(path || ' ' || dest),lower(?))>0"
        params=[query]
        if status!="all":
            where+=" AND status=?";params.append(status)
        with self.db() as db:
            receipts=[dict(row) for row in db.execute("SELECT * FROM receipts ORDER BY id DESC LIMIT 100")]
            stats={r["status"]:{"count":r["n"],"bytes":r["size"]} for r in db.execute("SELECT status,count(*) AS n,coalesce(sum(bytes),0) AS size FROM jobs GROUP BY status")}
            counts={k:v["count"] for k,v in stats.items()}
            total=db.execute("SELECT count(*) FROM jobs "+where,params).fetchone()[0]
            jobs=[dict(r) for r in db.execute("SELECT id,path,remote,dest,status,bytes,attempts,error,verification FROM jobs "+where+" ORDER BY CASE status WHEN 'uploading' THEN 0 WHEN 'failed' THEN 1 WHEN 'pending' THEN 2 ELSE 3 END,id DESC LIMIT 50 OFFSET ?",params+[offset])]
        return {"receipts":receipts,"counts":counts,"stats":stats,"total":total,"offset":offset,"paused":bool(self.get("upload_paused",False)),"jobs":jobs,"progress":dict(self.progress),"message":self.message,
                "settings":self.settings(),"recovery":self.get("recovery"),"camera_active":self.camera_active,
                "manual_network":self.manual_network,"cloud_setup":dict(self.cloud_setup),
                "import_activity":{**self.import_activity,"cancel_requested":self.import_cancel.is_set()},
                "upload_blocker":self.upload_blocker}

    def set_paused(self, paused):
        if type(paused) is not bool:
            raise ValueError("Invalid pause state.")
        self.put("upload_paused", paused)
        if not paused:
            self.manual_upload=True
        self.wake.set()
        return self.summary()

    def job_action(self, job_id, action):
        if type(job_id) is not int or job_id < 1:
            raise ValueError("Invalid upload job.")
        with self.db() as db:
            if action == "retry":
                result = db.execute("UPDATE jobs SET status='pending',error='',updated=? WHERE id=? AND status='failed'", (time.time(),job_id))
            elif action == "remove":
                result = db.execute("DELETE FROM jobs WHERE id=? AND status IN ('pending','failed')", (job_id,))
            else:
                raise ValueError("Invalid job action.")
            if result.rowcount != 1:
                raise ValueError("The job is no longer eligible for this action.")
        self.wake.set()
        return self.summary()

    def local_media(self, query="", offset=0):
        if type(offset) is not int or offset < 0:
            raise ValueError("Invalid page.")
        query = str(query).casefold()[:200]
        files = []
        for path in self.output.rglob("*"):
            rel = path.relative_to(self.output)
            if STAGING_NAME in rel.parts or path.is_symlink() or path.suffix.lower() not in MEDIA_EXTENSIONS or query not in str(rel).casefold():
                continue
            try:
                safe = self.safe_photo(str(rel))
                st = safe.stat()
                files.append({"path":str(rel),"bytes":st.st_size,"media":media_type(path.name),"modified":st.st_mtime})
            except (OSError, ValueError):
                continue
        files.sort(key=lambda f:(-f["modified"],f["path"]))
        return {"files":files[offset:offset+100],"total":len(files),"offset":offset}

    def system_status(self):
        data=self.summary()
        try:
            data["profiles"]=self.profiles()
            data["active"]=self.profiles(True)
            data["network_error"]=""
        except Exception as exc:
            data["profiles"]=[];data["active"]=[];data["network_error"]=str(exc)
        data["vpn"]=self.vpn_status()
        data["remotes"],data["rclone_error"]=self.remotes()
        data["platform"]=sys.platform
        data["rclone_installed"]=bool(shutil.which("rclone")) or not self.real_commands
        try:
            data["airmtp_available"]=bool(AirMTP.script(self.settings()["ui"]["air_path"]))
        except (RuntimeError,ValueError,OSError):
            data["airmtp_available"]=False
        data["dji_available"]=engine_ready()
        data["python_version"]=sys.version.split()[0]
        data["output_folder"]=str(self.output)
        try:
            data["next_output_folder"]=str(next_output_folder())
        except ValueError:
            data["next_output_folder"]=""
        return data

    def can_upload(self):
        if self.camera_active or self.get("recovery"):
            return False,"Finish the camera session and restore internet before uploading."
        cfg=self.settings()
        if self.manual_network:
            return True,""
        try:
            active=self.profiles(True)
        except Exception as exc:
            return False,str(exc)
        if any(p["camera"] or p["uuid"]==cfg["camera_uuid"] for p in active):
            return False,"Camera Wi-Fi is still active."
        if not cfg["internet_uuid"] or cfg["internet_uuid"] not in {p["uuid"] for p in active}:
            return False,"Set and connect to your preferred internet profile."
        if cfg["vpn_required"] and self.vpn_status()["state"]!="connected":
            return False,"NordVPN was connected before the camera session; reconnect it before uploading."
        return True,""

    def retry(self):
        with self.db() as db:
            db.execute("UPDATE jobs SET status='pending',error='',updated=? WHERE status='failed'",(time.time(),))
        self.put("upload_paused",False)
        self.manual_upload=True
        self.wake.set()

    def copy_with_progress(self, args, cancel=None, on_progress=None):
        if not self.real_commands:
            return self.runner(args,600)
        args += ["--stats","1s","--stats-log-level","NOTICE","--use-json-log","--log-level","NOTICE"]
        stream=queue.Queue(maxsize=256)
        proc=subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,
                              env={**os.environ,"LC_ALL":"C"},bufsize=1)
        def read():
            try:
                for line in proc.stdout:
                    try: stream.put_nowait(line)
                    except queue.Full: pass
            finally:
                try: stream.put_nowait(None)
                except queue.Full: pass
        threading.Thread(target=read,daemon=True).start()
        start=time.monotonic(); last=""
        try:
            while proc.poll() is None or not stream.empty():
                if self.stop_event.is_set() or (cancel is not None and cancel.is_set()) or time.monotonic()-start>6*3600:
                    proc.terminate()
                    try:proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:proc.kill();proc.wait()
                    if self.stop_event.is_set() or (cancel is not None and cancel.is_set()):raise InterruptedError("Upload interrupted; original retained.")
                    raise RuntimeError("Cloud upload timed out; retry when internet is stable.")
                try: line=stream.get(timeout=.25)
                except queue.Empty:continue
                if not line:continue
                try:
                    log=json.loads(line)
                    stats=log.get("stats") or {}
                    if stats:
                        self.progress.update({"sent":int_or(stats.get("bytes")),"speed":stats.get("speed") or 0})
                        if on_progress: on_progress(self.progress["sent"], self.progress["speed"])
                    last=str(log.get("msg") or last)[-600:]
                except ValueError:last=line.strip()[-600:]
            if proc.wait()!=0:
                raise RuntimeError("rclone upload failed: "+(last or "check the authorised remote and network."))
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=5)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()

    def upload_job(self, job):
        path=self.safe_photo(job["path"])
        sha,md5,size=self.hashes(path)
        if (sha,md5,size)!=(job["sha256"],job["md5"],job["bytes"]):
            raise RuntimeError("Local file changed since it was queued. No upload performed.")
        remote=self.remote_name(job["remote"])
        dest=remote+":"+job["dest"]
        self.progress={"file":job["path"],"bytes":size,"stage":"Uploading"}
        # Immutable copy: never overwrite a conflicting cloud object, never
        # delete local or remote data. Rclone performs its own checksum checks.
        self.copy_with_progress(["rclone","copyto",str(path),dest,"--immutable","--checksum","--retries","3",
                     "--low-level-retries","5","--contimeout","15s","--timeout","90s"])
        self.progress.update({"stage":"Verifying cloud copy","sent":size,"speed":0})
        info=json.loads(self.runner(["rclone","lsjson",dest,"--stat","--hash"],60))
        if not isinstance(info,dict) or info.get("IsDir") or info.get("Size")!=size:
            raise RuntimeError("Cloud object size verification failed.")
        hashes=info.get("Hashes") or {}
        remote_md5=next((str(v).lower() for k,v in hashes.items() if k.lower()=="md5"),"")
        if remote_md5 and remote_md5!=md5:
            raise RuntimeError("Cloud MD5 verification failed.")
        return "MD5 verified" if remote_md5 else "Size verified (remote MD5 unavailable)"

    def direct_usb(self, camera, photo, parts):
        """Stream a catalogued USB original to a cloud object, never delete source."""
        with self.lock:
            cfg=self.settings()
            allowed,reason=self.can_upload()
            if not allowed:
                raise RuntimeError(reason)
            remote=self.remote_name(cfg["remote"])
            parent=self.remote_folder(cfg["remote_folder"])
            self.cloud_location(remote,parent)
            dest=parent+"/"+"/".join((*parts,*album_parts(photo["name"])))
            path=camera.path(photo)
            size=photo["size"]
            started=time.monotonic()
            self.import_cancel.clear()
            def report(stage,sent=0,speed=0,active=True,error=""):
                self.import_activity={"active":active,"mode":"usb","direction":"upload","stage":stage,
                                      "file":photo["name"],"bytes":min(sent,size),"total":size,"speed":speed,
                                      "elapsed":int(time.monotonic()-started),"files":int(not active and not error),"error":error}
            try:
                report("Checking USB original")
                digest=hashlib.md5(usedforsecurity=False); count=0
                with path.open("rb") as stream:
                    while True:
                        if self.import_cancel.is_set() or self.stop_event.is_set():
                            raise InterruptedError("Direct upload cancelled; original retained.")
                        block=stream.read(1024*1024)
                        if not block:break
                        count+=len(block);digest.update(block)
                        report("Checking USB original",count,count/max(.001,time.monotonic()-started))
                camera.path(photo)
                if count!=size:raise RuntimeError("USB original changed during verification.")
                self.progress={"file":photo["name"],"bytes":size,"stage":"Uploading directly from USB"}
                report("Uploading directly to cloud")
                self.copy_with_progress(["rclone","copyto",str(path),remote+":"+dest,"--immutable","--checksum","--retries","3",
                                         "--low-level-retries","5","--contimeout","15s","--timeout","90s"],
                                        self.import_cancel,lambda n,speed:report("Uploading directly to cloud",n,speed))
                camera.path(photo)
                report("Verifying cloud original",size)
                info=json.loads(self.runner(["rclone","lsjson",remote+":"+dest,"--stat","--hash"],60))
                if not isinstance(info,dict) or info.get("IsDir") or info.get("Size")!=size:
                    raise RuntimeError("Cloud size verification failed.")
                cloud_md5=next((str(v).lower() for k,v in (info.get("Hashes") or {}).items() if k.lower()=="md5"),"")
                if not cloud_md5 or cloud_md5!=digest.hexdigest():
                    raise RuntimeError("Cloud MD5 verification unavailable or mismatched; upload not marked verified. Original retained.")
                media_tools.receipt(self,photo_key(photo),photo,remote,dest,"verified","MD5 verified")
                report("Direct upload verified",size,active=False)
                return {"uploaded":True,"cloud_path":dest,"bytes":size,"verification":"MD5 verified"}
            except Exception as exc:
                media_tools.receipt(self,photo_key(photo),photo,remote,dest,"stopped",str(exc)[:300])
                report("Direct upload stopped",active=False,error=str(exc))
                raise
            finally:
                self.progress={}

    def process_one(self):
        with self.lock:
            if self.get("upload_paused",False) or not(self.settings()["auto_upload"] or self.manual_upload) or self.stop_event.is_set():
                return False
            with self.db() as db:
                job=db.execute("SELECT * FROM jobs WHERE status='pending' ORDER BY id LIMIT 1").fetchone()
            if not job:
                self.manual_upload=False
                return False
            allowed,reason=self.can_upload()
            self.upload_blocker=reason if not allowed else ""
            if not allowed:
                self.message=reason
                return False
            with self.db() as db:
                claimed=db.execute("UPDATE jobs SET status='uploading', attempts=attempts+1, error='', updated=? WHERE id=? AND status='pending'",(time.time(),job["id"]))
                if claimed.rowcount!=1:
                    return True
            try:
                self.message="Uploading "+job["path"]
                verified=self.upload_job(job)
                with self.db() as db:
                    db.execute("UPDATE jobs SET status='uploaded',verification=?,updated=? WHERE id=?",(verified,time.time(),job["id"]))
                self.message="Uploaded: "+job["path"]
            except Exception as exc:
                status="pending" if isinstance(exc,InterruptedError) else "failed"
                with self.db() as db:
                    db.execute("UPDATE jobs SET status=?,error=?,updated=? WHERE id=?",(status,str(exc)[-800:],time.time(),job["id"]))
                self.message="Upload failed; local copy kept. Retry when ready."
            finally:
                self.progress={}
            return True

    def worker(self):
        while not self.stop_event.is_set():
            try:
                if self.process_one():
                    continue
            except Exception as exc:
                self.message="Upload queue: "+str(exc)
            self.wake.wait(10)
            self.wake.clear()

    def start(self):
        if self.thread is None:
            self.thread=threading.Thread(target=self.worker,daemon=True,name="sony-cloud-queue")
            self.thread.start()

    def shutdown(self):
        self.stop_event.set()
        self.wake.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=8)
        if self.get("recovery"):
            try:
                self.restore()
                print("Internet/VPN restoration complete.",flush=True)
            except Exception as exc:
                print("Automatic restoration needs attention: "+str(exc)+". Restart and use Restore internet.",flush=True)
        if self.instance_lock is not None and not (self.thread and self.thread.is_alive()):
            self.instance_lock.close()


class State:
    def __init__(self, output, address, port):
        self.output = Path(output).expanduser().resolve()
        self.address = address
        self.port = port
        self.camera = None
        self.lock = threading.Lock()
        self.history_file = self.output / ".sony-picker-history.json"
        self.history = {}
        self.history_warning = ""
        self.load_history()
        self.library_paths = {}
        self.dji = None
        self.desktop_window = None
        self._workflow = None
        self._workflow_init_lock = threading.Lock()

    @property
    def workflow(self):
        with self._workflow_init_lock:
            if self._workflow is None:
                self._workflow = Workflow(self.output)
                self._workflow.start()
            return self._workflow

    def load_history(self):
        self.history = {}
        self.history_warning = ""
        try:
            if self.history_file.is_symlink():
                raise ValueError("History file is a symbolic link.")
            with self.history_file.open(encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("photos"), dict):
                raise ValueError("Unrecognised history format.")
            self.history = data["photos"]
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            self.history_warning = f"Import history could not be read; existing history was left unchanged ({exc})."

    def record_save(self, photo, path):
        if self.history_warning:
            return self.history_warning
        key = photo_key(photo)
        self.history[key] = {"path": str(path.relative_to(self.output)), "bytes": path.stat().st_size, "date": photo.get("date", ""), "date_source":photo.get("date_source","capture")}
        temp = None
        try:
            if self.history_file.is_symlink():
                raise ValueError("History file is a symbolic link.")
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.output,
                                             prefix=".sony-history-", delete=False) as handle:
                temp = Path(handle.name)
                json.dump({"version": 1, "photos": self.history}, handle, ensure_ascii=False)
            os.replace(temp, self.history_file)
            return ""
        except (OSError, ValueError) as exc:
            return f"Photo saved, but import history could not be updated ({exc})."
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    def local_file_matches(self, path, size):
        try:
            return bool(size and path.resolve().is_relative_to(self.output) and path.is_file()
                        and path.stat().st_size == size)
        except (OSError, ValueError, RuntimeError):
            return False

    def import_status(self, photo):
        entry = self.history.get(photo_key(photo))
        if isinstance(entry, dict) and isinstance(entry.get("path"), str) and self.local_file_matches(
            self.output / entry["path"], int_or(entry.get("bytes"))
        ):
            return "saved"
        if photo_key(photo) in getattr(self,"cloud_keys",()):return "cloud"
        day = capture_day(photo["date"]) or "Unknown-date"
        candidates = (self.output / photo["name"], self.output / day / photo["name"])
        # Older picker versions did not write a history file. A filename and
        # advertised size match is useful but is not proof of identical bytes.
        if any(self.local_file_matches(path, photo["size"]) for path in candidates):
            return "match"
        return "new"

    def library_path(self, key):
        relative=self.library_paths.get(key)
        if not relative:
            raise ValueError("Unknown library file. Refresh the library.")
        path=self.output / relative
        if any(part.startswith(".") for part in Path(relative).parts) or path.suffix.lower() not in MEDIA_EXTENSIONS:
            raise ValueError("Invalid media file.")
        if path.resolve()!=path or not path.is_file():
            raise ValueError("Media file moved or is not a regular local file.")
        return path

    def library(self):
        self.load_history()
        known={}
        for entry in self.history.values():
            if isinstance(entry,dict) and isinstance(entry.get("path"),str):
                known[Path(entry["path"]).as_posix()]=entry
        rows=[]; paths={}
        with self.workflow.db() as db:
            cache={x["path"]:(x["stamp"],x["data"]) for x in db.execute("SELECT * FROM media_index")}
            annotations={x["path"]:dict(x) for x in db.execute("SELECT * FROM annotations")}
            jobs={Path(x["path"]).as_posix():dict(x) for x in db.execute("SELECT path,bytes,status,updated FROM jobs ORDER BY updated")}
        changes=[]
        for root, dirs, names in os.walk(self.output, followlinks=False):
            dirs[:]=[d for d in dirs if not d.startswith(".") and not (Path(root)/d).is_symlink()]
            for name in names:
                path=Path(root)/name
                if name.startswith(".") or path.suffix.lower() not in MEDIA_EXTENSIONS:
                    continue
                try:
                    if path.resolve()!=path or not path.is_file(): continue
                    st=path.stat()
                    relative=path.relative_to(self.output).as_posix()
                    entry=known.get(relative,{})
                    fingerprint=str((st.st_size,st.st_mtime_ns,entry.get("date"),entry.get("date_source")))
                    if relative in cache and cache[relative][0]==fingerprint:
                        row=json.loads(cache[relative][1])
                        rows.append(row);paths[row["key"]]=relative
                        continue
                    stamp=entry.get("date","") if entry.get("bytes")==st.st_size else ""
                    source=entry.get("date_source","capture")
                    if not capture_day(stamp) and path.suffix.lower() in (".jpg",".jpeg"):
                        try:
                            from PIL import Image
                            with Image.open(path) as image:
                                exif=image.getexif()
                                try: value=exif.get_ifd(34665).get(36867)
                                except (AttributeError, KeyError, TypeError): value=None
                                value=value or exif.get(36867)
                                if isinstance(value,str) and capture_day(value):
                                    stamp=datetime.strptime(value,"%Y:%m:%d %H:%M:%S").isoformat(timespec="seconds")
                        except Exception:
                            pass
                    if not capture_day(stamp):
                        stamp=next((part for part in Path(relative).parts[:-1] if re.fullmatch(r"\d{4}-\d{2}-\d{2}",part) and capture_day(part)),"")
                        source="folder"
                    if not capture_day(stamp):
                        stamp=datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
                        source="modified"
                    key=hashlib.sha256(relative.encode("utf-8", "surrogatepass")).hexdigest()
                    paths[key]=relative
                    ext=path.suffix.lower()
                    rows.append({"key":key,"name":name,"path":relative,"size":st.st_size,
                                 "date":stamp,"day":capture_day(stamp),"date_source":source,
                                 "media":media_type(name),"format":ext[1:].upper(),
                                 "preview":ext in (".jpeg",".jpg",".png"),"video":ext in (".mp4",".mov"),
                                 "modified":st.st_mtime})
                    changes.append((relative,fingerprint,json.dumps(rows[-1])))
                except (OSError, ValueError, OverflowError):
                    continue
        with self.workflow.db() as db:
            db.executemany("INSERT OR REPLACE INTO media_index VALUES(?,?,?)",changes)
            db.executemany("DELETE FROM media_index WHERE path=?",[(k,) for k in cache.keys()-set(paths.values())])
        companions={}
        for row in rows:
            row.update(annotations.get(row["path"],{}))
            job=jobs.get(row["path"],{})
            row["backup"]=job["status"] if job.get("bytes")==row["size"] and job["updated"]>=row["modified"] else ""
            if row["media"]=="raw" and importlib.util.find_spec("rawpy"):
                row["preview"]=True
            ext=Path(row["path"]).suffix.lower()
            if ext in (".jpg",".jpeg",".thm"):
                stem=str(Path(row["path"]).with_suffix("")).casefold()
                if stem not in companions or ext in (".jpg",".jpeg"):
                    companions[stem]=row["key"]
        for row in rows:
            if not row["preview"]:
                row["proxy_key"]=companions.get(str(Path(row["path"]).with_suffix("")).casefold(),"")
        self.library_paths=paths
        return {"files":rows,"folder":str(self.output)}

    def connect(self, address):
        candidates = [private_address(address)] if address else [private_address(self.address)] if self.address else camera_addresses()
        errors = []
        for ip in candidates:
            try:
                camera = Camera(private_address(ip), self.port)
                with camera.lock:
                    camera.catalogue()
                self.load_history()
                self.camera = camera
                return {"address": ip, "folder": str(self.output), "warning": self.history_warning, "photos": [
                    {"id": i, "day": capture_day(p["date"]), "import_status": self.import_status(p),
                     **{k: p[k] for k in ("name", "date", "quality", "size")}}
                    for i,p in enumerate(camera.photos)]}
            except Exception as exc:
                errors.append(f"{ip}: {exc}")
        self.camera = None
        raise RuntimeError("Cannot browse the camera. Join DIRECT Wi-Fi, choose Select on Smartphone (not camera selection), close Sony's mobile app and stop the old transfer script. Check local network access in your VPN.\n\n" + "\n".join(errors))

    def close_dji(self):
        if self.dji is not None:
            self.dji.close()
            if self.camera is self.dji:
                self.camera = None
            self.dji = None

    def dji_scan(self):
        flow = self.workflow
        if flow.camera_active and not (flow.get("recovery") or {}).get("dji"):
            raise RuntimeError("Restore internet before scanning for a different camera.")
        if self.dji is None:
            self.dji = DjiCamera()
        return {"devices": self.dji.discover()}

    def dji_connect(self, address, preferences):
        flow = self.workflow
        if self.dji is None:
            self.dji = DjiCamera()
        adapter = self.dji
        flow.import_cancel.clear()
        started = time.monotonic()
        def stage(message):
            flow.import_activity = {"active":True,"mode":"dji","stage":message,
                                    "elapsed":int(time.monotonic()-started),"bytes":0,"files":0,
                                    "log":"Bluetooth pairing and camera Wi-Fi are managed by Osmo Client."}
        stage("Preparing DJI wireless")
        try:
            if not flow.lock.acquire(blocking=False):
                raise RuntimeError("An upload is active. Pause uploads and wait for the current file to finish.")
            try:
                if not (flow.get("recovery") or {}).get("dji") and flow.get("recovery"):
                    raise RuntimeError("Restore the previous camera session first.")
                flow.configure(preferences)
                adapter.start()
                adapter.check(flow.import_cancel)
                flow.prepare(dji=True)
                warning = adapter.connect(address, stage, flow.import_cancel)
            finally:
                flow.lock.release()
            self.camera = adapter
            self.load_history()
            flow.import_activity = {**flow.import_activity,"active":False,"stage":"DJI library ready"}
            return {"address":"DJI Osmo", "folder":str(self.output),"mode":"dji",
                    "warning":" ".join(filter(None,(warning,self.history_warning))),"photos":[
                    {"id":i,"day":capture_day(p["date"]),"import_status":self.import_status(p),
                     **{k:p[k] for k in ("name","date","quality","size","media","previewable","thumb_available")}}
                    for i,p in enumerate(adapter.photos)]}
        except Exception as exc:
            flow.import_activity={**flow.import_activity,"active":False,"stage":"DJI connection failed","error":str(exc)}
            self.close_dji()
            if (flow.get("recovery") or {}).get("dji") and flow.settings()["restore_after"]:
                try:
                    flow.restore()
                except Exception as restore_error:
                    raise RuntimeError(f"{exc}; restore internet: {restore_error}") from exc
            raise

    def usb_connect(self, source, preferences):
        flow=self.workflow
        if flow.camera_active or flow.get("recovery"):
            raise RuntimeError("Restore internet from the previous wireless camera session first.")
        cfg=flow.configure(preferences)
        # A wired connection does not change Wi-Fi/VPN. Remember an unambiguous normal
        # network for the existing upload safety check, if none has been chosen yet.
        if not flow.manual_network:
            try:
                choices=[x for x in flow.profiles(True) if not x["camera"] and x["kind"] in ("wifi","ethernet")]
                if cfg["internet_uuid"] not in {x["uuid"] for x in choices}:
                    wifi=[x for x in choices if x["kind"]=="wifi"]
                    if len(wifi)==1:
                        flow.configure({"internet_uuid":wifi[0]["uuid"]})
                    elif len(choices)==1:
                        flow.configure({"internet_uuid":choices[0]["uuid"]})
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                pass
        flow.import_cancel.clear()
        start=time.monotonic()
        def progress(count):
            flow.import_activity={"active":True,"mode":"usb","stage":"Scanning USB storage",
                                  "files":count,"bytes":0,"elapsed":int(time.monotonic()-start)}
        self.camera=None
        progress(0)
        try:
            source_path=str(Path(source).expanduser().resolve())
            identity=next((v["identity"] for v in discover_mounts() if v["path"]==source_path),None)
            adapter=UsbCamera(source,self.output,USB_MEDIA_TYPES,identity)
            adapter.catalogue(flow.import_cancel,progress)
            self.load_history()
            for item in adapter.photos:
                if item["media"]=="raw" and importlib.util.find_spec("rawpy"):item["previewable"]=True
                if item["video"] and shutil.which("ffmpeg"):item["video_thumb"]=True
            self.camera=adapter
            with flow.db() as db:
                self.cloud_keys={row[0] for row in db.execute("SELECT DISTINCT source FROM receipts WHERE status='verified'")}
            flow.import_activity={**flow.import_activity,"active":False,"stage":"USB library ready"}
            warnings=[self.history_warning]
            if adapter.warnings:
                warnings.append(f"{adapter.warnings} unreadable entries were skipped. Check the USB connection.")
            if not adapter.photos:
                warnings.append("No supported media found. Check that the camera is in File Transfer / Mass Storage mode and the SD card is mounted.")
            return {"address":str(adapter.root),"folder":str(self.output),"mode":"usb",
                    "warning":" ".join(filter(None,warnings)),"photos":[
                    {"id":i,"day":capture_day(p["date"]),"import_status":self.import_status(p),
                    **{k:p[k] for k in ("name","date","date_source","quality","size","media","previewable","video","relative","thumb_available")},"video_thumb":p.get("video_thumb",False)}
                    for i,p in enumerate(adapter.photos)]}
        except Exception as exc:
            flow.import_activity={**flow.import_activity,"active":False,"stage":"USB scan stopped","error":str(exc)}
            raise

    def managed_connect(self, address, preferences):
        flow = self.workflow
        with flow.lock:
            flow.configure(preferences)
            flow.prepare()
            try:
                return self.connect(address)
            except Exception as exc:
                if flow.settings()["restore_after"]:
                    try:
                        flow.restore()
                    except Exception as restore_error:
                        raise RuntimeError(f"{exc}\nRestore internet: {restore_error}") from exc
                raise

    def airmtp_connect(self, config, preferences, browse=False):
        adapter = AirMTP(self.output)
        self.camera = None
        if not browse:
            flow = self.workflow
            flow.import_cancel.clear()
            flow.import_activity = {"active": True, "stage": "Preparing network and AirMTP", "bytes": 0, "files": 0}
            try:
                script = adapter.script(str(config.get("path", "")))
                args = adapter.options(config)
                if not flow.lock.acquire(blocking=False):
                    raise RuntimeError("Another transfer is active. Pause uploads and wait for the current file to finish, then retry.")
                try:
                    flow.configure(preferences)
                    flow.prepare(airmtp=True)
                    try:
                        if flow.import_cancel.is_set():
                            raise InterruptedError("Import cancelled before starting AirMTP.")
                        adapter.ingest(script, args, flow)
                    except Exception as exc:
                        if flow.settings()["restore_after"]:
                            flow.import_activity = {**flow.import_activity, "stage": "Restoring internet"}
                            try:
                                flow.restore()
                            except Exception as restore_error:
                                raise RuntimeError(f"{exc}\nRestore internet: {restore_error}") from exc
                        raise
                    else:
                        if flow.settings()["restore_after"]:
                            flow.import_activity = {**flow.import_activity, "active": True, "stage": "Restoring internet"}
                            flow.restore()
                finally:
                    flow.lock.release()
                flow.import_activity = {**flow.import_activity, "active": False, "stage": "Import complete"}
            except Exception as exc:
                flow.import_activity = {**flow.import_activity, "active": False,
                                        "stage": "Cancelled" if isinstance(exc, InterruptedError) else "Import failed",
                                        "error": str(exc), "speed": 0}
                raise
        adapter.catalogue()
        self.load_history()
        self.camera = adapter
        return {"address": "Local AirMTP inbox", "folder": str(self.output),
                "warning": self.history_warning, "mode": "airmtp", "photos": [
                    {"id": i, "day": capture_day(p["date"]), "import_status": self.import_status(p),
                     **{k: p[k] for k in ("name", "date", "quality", "size", "media", "previewable")}}
                    for i,p in enumerate(adapter.photos)]}

    def save(self, i, date_folders=False, queue_upload=False, album="", keep_tree=True, skip_identical=False, direct=False):
        camera = self.camera
        if camera is None or type(i) is not int or not 0 <= i < len(camera.photos):
            raise ValueError("Invalid photo selection.")
        if type(date_folders) is not bool or type(queue_upload) is not bool or type(direct) is not bool:
            raise ValueError("Invalid download setting.")
        if direct and (not isinstance(camera,UsbCamera) or queue_upload):
            raise ValueError("Direct cloud uploads require USB mode and no local backup queue.")
        photo = camera.photos[i]
        if isinstance(camera,UsbCamera):
            if type(keep_tree) is not bool or type(skip_identical) is not bool:
                raise ValueError("Invalid USB folder setting.")
            parts=album_parts(album)
            if date_folders:
                parts+=(capture_day(photo["date"]) or "Unknown-date",)
            if keep_tree:
                parent=photo["relative"].rpartition("/")[0]
                if parent:
                    parts+=album_parts(parent)
            if direct:
                return self.workflow.direct_usb(camera,photo,parts)
            target=safe_target(self.output,parts)
        else:
            parts=album_parts(album)
            if date_folders:parts+=(capture_day(photo["date"]) or "Unknown-date",)
            target=safe_target(self.output,parts)
        if not target.resolve().is_relative_to(self.output):
            raise ValueError("Destination would be outside the chosen output directory.")
        reused=False
        if isinstance(camera,(DjiCamera,UsbCamera)):
            flow = self.workflow
            mode="usb" if isinstance(camera,UsbCamera) else "dji"
            flow.import_cancel.clear()
            started = time.monotonic()
            def progress(count,total,speed):
                flow.import_activity={"active":True,"mode":mode,"stage":"Copying USB original" if mode=="usb" else "Downloading DJI original",
                                      "file":photo["name"],"bytes":count,"total":total,"speed":speed,"files":0,
                                      "elapsed":int(time.monotonic()-started)}
            try:
                progress(0,photo["size"],0)
                if isinstance(camera,UsbCamera) and skip_identical:
                    candidate=target/photo["name"]
                    def checking(count,total,speed):
                        progress(count,total,speed)
                        flow.import_activity={**flow.import_activity,"stage":"Checking existing local copy"}
                    reused=camera.identical(photo,candidate,checking,flow.import_cancel)
                name=photo["name"] if reused else camera.download(photo,target,progress,flow.import_cancel)
                flow.import_activity={**flow.import_activity,"active":False,"stage":"USB file saved" if mode=="usb" else "DJI file saved","files":1}
            except Exception as exc:
                flow.import_activity={**flow.import_activity,"active":False,"stage":"USB copy stopped" if mode=="usb" else "DJI download stopped","error":str(exc)}
                raise
        else:
            name = camera.download(photo, target)
        path = target / name
        warning = self.record_save(photo, path)
        relative = path.relative_to(self.output).as_posix()
        queued = False
        if queue_upload:
            try:
                flow = self.workflow
                cfg = flow.settings()
                if not cfg["queue_uploads"]:
                    raise RuntimeError("Cloud backup is not enabled.")
                queued = flow.enqueue(relative, cfg)
            except Exception as exc:
                warning = (warning + " " if warning else "") + f"Local file saved; could not queue cloud backup: {exc}"
        return {"saved": relative, "bytes": path.stat().st_size, "warning": warning, "queued": queued,"reused":reused}

class Handler(BaseHTTPRequestHandler):
    def valid(self):
        if self.headers.get("Host") not in (f"127.0.0.1:{self.server.server_port}",):
            return False
        return self.path.startswith(self.server.prefix)

    def reply(self, body, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self'; media-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def json_reply(self, data, status=200):
        self.reply(json.dumps(data).encode(), "application/json", status)

    def serve_library(self, key, kind):
        try:
            path=self.server.state.library_path(key)
        except (OSError,ValueError,OverflowError):
            self.send_error(404)
            return
        self.serve_media_path(path,kind)

    def serve_media_path(self,path,kind):
        try:
            ext=path.suffix.lower()
            mime={".jpg":"image/jpeg",".jpeg":"image/jpeg",".png":"image/png",".thm":"image/jpeg",
                  ".mp4":"video/mp4",".mov":"video/quicktime"}.get(ext)
            if kind!="file" and (kind=="thumb" or media_type(path.name)=="raw"):
                try:
                    data=media_tools.cached_preview(self.server.state,path,kind,media_type(path.name)=="raw")
                    self.reply(data,"image/jpeg")
                    return
                except Exception:
                    if not mime or not mime.startswith("image/"):
                        self.send_error(404)
                        return
            if kind=="thumb" and mime and mime.startswith("image/"):
                try:
                    from PIL import Image, ImageOps
                    with Image.open(path) as im:
                        im=ImageOps.exif_transpose(im)
                        im.thumbnail((480,480))
                        output=io.BytesIO()
                        im.convert("RGB").save(output,format="JPEG",quality=82)
                        self.reply(output.getvalue(),"image/jpeg")
                        return
                except ImportError:
                    pass
                except Exception:
                    pass
            if kind!="file" and not mime:
                raise ValueError("This format needs an external viewer.")
            with path.open("rb") as f:
                size=os.fstat(f.fileno()).st_size
                start,end=0,size-1
                header=self.headers.get("Range")
                if header and kind=="view":
                    m=re.fullmatch(r"bytes=(\d*)-(\d*)",header)
                    if not m or not size or not (m[1] or m[2]):
                        self.send_response(416);self.send_header("Content-Range",f"bytes */{size}");self.end_headers();return
                    if not m[1]:
                        start=max(0,size-int(m[2]))
                    else:
                        start=int(m[1]);end=min(end,int(m[2])) if m[2] else end
                    if start>end:
                        self.send_response(416);self.send_header("Content-Range",f"bytes */{size}");self.end_headers();return
                partial=bool(header and kind=="view")
                self.send_response(206 if partial else 200)
                self.send_header("Content-Type",mime if kind!="file" else "application/octet-stream")
                self.send_header("Content-Length",str(end-start+1))
                self.send_header("Cache-Control","no-store")
                self.send_header("X-Content-Type-Options","nosniff")
                self.send_header("Referrer-Policy","no-referrer")
                self.send_header("Accept-Ranges","bytes")
                if partial: self.send_header("Content-Range",f"bytes {start}-{end}/{size}")
                if kind=="file":
                    self.send_header("Content-Disposition","attachment; filename*=UTF-8''"+urllib.parse.quote(path.name))
                self.end_headers()
                f.seek(start)
                remaining=end-start+1
                while remaining:
                    data=f.read(min(remaining,1024*1024))
                    if not data: break
                    self.wfile.write(data);remaining-=len(data)
        except (BrokenPipeError,ConnectionResetError):
            return
        except (OSError,ValueError,OverflowError):
            self.send_error(404)

    def do_GET(self):
        if not self.valid():
            self.send_error(404)
            return
        tail = urllib.parse.urlsplit(self.path).path[len(self.server.prefix):]
        if not tail:
            self.reply(PAGE.encode(), "text/html; charset=utf-8")
            return
        if tail == "session-status":
            self.json_reply({"app": "sony-media-picker", "folder": str(self.server.state.output)})
            return
        library_match=re.fullmatch(r"library-file/([a-f0-9]{64})/(thumb|view|file)", tail)
        if library_match:
            self.serve_library(*library_match.groups())
            return
        match = re.fullmatch(r"photo/(\d+)/(thumb|preview|full|view)", tail)
        if not match:
            self.send_error(404)
            return
        camera = self.server.state.camera
        try:
            if camera is None:
                raise RuntimeError("Not connected.")
            photo = camera.photos[int(match[1])]
            kind = match[2]
            if isinstance(camera, UsbCamera):
                self.serve_media_path(camera.thumbnail_path(photo) if kind=="thumb" or (photo.get("thumb_available") and not photo.get("video") and not importlib.util.find_spec("rawpy")) else camera.path(photo),"thumb" if kind=="thumb" else "view")
                return
            if isinstance(camera, DjiCamera):
                self.reply(camera.preview(photo,kind), "image/jpeg")
                return
            if isinstance(camera, AirMTP):
                self.reply(camera.preview(photo), "image/jpeg")
                return
            # Cache small thumbnails in memory for responsive filter/sort
            # changes without repeatedly querying the camera over Wi-Fi.
            with camera.lock:
                key = photo[kind]
                data = camera.thumbnail_cache.get(key) if kind == "thumb" else None
                if data is not None:
                    camera.thumbnail_cache.move_to_end(key)
                else:
                    with camera.request(key, timeout=18) as response:
                        data = response.read(32*1024*1024+1)
                    if len(data) > 32*1024*1024 or not data.startswith(b"\xff\xd8"):
                        raise ValueError("Invalid JPEG or preview too large.")
                    if kind == "thumb" and len(data) <= 1024*1024:
                        camera.thumbnail_cache[key] = data
                        camera.thumbnail_bytes += len(data)
                        while camera.thumbnail_bytes > 48*1024*1024 or len(camera.thumbnail_cache) > 1600:
                            _, evicted = camera.thumbnail_cache.popitem(last=False)
                            camera.thumbnail_bytes -= len(evicted)
            self.reply(data, "image/jpeg")
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            self.json_reply({"error": str(exc)}, 502)

    def do_POST(self):
        if not self.valid() or self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}":
            self.send_error(403)
            return
        try:
            length = int_or(self.headers.get("Content-Length"))
            if not 0 < length < (270000 if self.path.endswith("/trip-save") else 16384):
                raise ValueError("Invalid request.")
            body = json.loads(self.rfile.read(length))
            state = self.server.state
            tail = self.path[len(self.server.prefix):]
            if tail == "desktop-focus":
                window=getattr(state,"desktop_window",None)
                if window is not None:
                    window.show()
                    window.restore()
                self.json_reply({"focused":window is not None})
                return
            if tail == "desktop-pick-folder":
                self.json_reply({"path":choose_folder(getattr(state,"desktop_window",None))})
                return
            if tail == "open-local":
                with state.lock:
                    path=state.library_path(body.get("key","")) if body.get("key") else state.output
                    open_local(path)
                self.json_reply({"message":"Opened in the operating system."})
                return
            if tail == "library":
                with state.lock:
                    self.json_reply(state.library())
                return
            if tail == "mode-setups":
                self.json_reply(state.workflow.mode_setups(body.get("action","list"),body.get("mode",""),body.get("values")))
                return
            if tail == "transfer-profiles":
                self.json_reply(state.workflow.transfer_profiles(body.get("action","list"),body.get("name",""),body.get("values")))
                return
            if tail == "connect" and state._workflow is not None and state._workflow.import_activity.get("active"):
                raise RuntimeError("An original import is already running. Watch the camera transfer panel or cancel it first.")
            if tail == "cancel-import":
                flow = state.workflow
                if flow.import_activity.get("active"):
                    flow.import_cancel.set()
                self.json_reply({"cancel_requested": flow.import_cancel.is_set()})
                return
            if tail == "workflow-status":
                self.json_reply(state.workflow.summary(body.get("status","all"),body.get("query",""),body.get("offset",0)))
                return
            if tail == "upload-pause":
                self.json_reply(state.workflow.set_paused(body.get("paused")))
                return
            if tail == "job-action":
                self.json_reply(state.workflow.job_action(body.get("id"),body.get("action")))
                return
            if tail == "local-media":
                self.json_reply(state.workflow.local_media(body.get("query",""),body.get("offset",0)))
                return
            if tail == "queue-local":
                relative=body.get("path")
                if not isinstance(relative,str):
                    raise ValueError("Invalid file path.")
                self.json_reply({"queued":state.workflow.enqueue(relative)})
                return
            if tail == "setup-drive":
                self.json_reply(state.workflow.setup_drive(str(body.get("name","SonyDrive"))))
                return
            if tail == "test-remote":
                self.json_reply(state.workflow.test_remote(str(body.get("remote",""))))
                return
            if tail == "next-output":
                with state.lock:
                    if state.workflow.camera_active or state.workflow.get("recovery") or state.workflow.summary()["counts"].get("uploading",0):
                        raise RuntimeError("Finish the active camera or upload session before changing folders.")
                    path=set_next_output_folder(body.get("path"))
                    self.json_reply({"path":str(path),"message":"Folder saved for next launch. Current files and queue are unchanged."})
                return
            if tail == "media-details":
                path=state.library_path(body["key"])
                try:
                    details=media_tools.details(path)
                except (ImportError,OSError,ValueError,subprocess.SubprocessError):
                    details={}
                self.json_reply(details)
                return
            if tail == "annotation":
                with state.lock:
                    self.json_reply(media_tools.annotate(state,body))
                return
            if tail == "cloud-media":
                self.json_reply(media_tools.cloud_action(state.workflow,body,MEDIA_EXTENSIONS))
                return
            if tail == "trips":
                self.json_reply(state.workflow.trips.list())
                return
            if tail == "trip-save":
                self.json_reply(state.workflow.trips.save(body.get("id",""),body.get("base",""),body.get("data"),body.get("resolve") is True))
                return
            if tail == "trip-batch":
                self.json_reply(state.workflow.trips.batch(body.get("id",""),body.get("base",""),body.get("batch")))
                return
            if tail == "trip-sync":
                self.json_reply(state.workflow.trips.sync(body.get("remote"),body.get("folder"),body.get("push",True)))
                return
            if tail == "cloud-list":
                self.json_reply(state.workflow.cloud_list(body.get("remote"),body.get("path","")))
                return
            if tail == "cloud-mkdir":
                self.json_reply(state.workflow.cloud_mkdir(body.get("remote"),body.get("path",""),body.get("name")))
                return
            if tail == "usb-discover":
                self.json_reply({"devices":discover_mounts(True)})
                return
            if tail == "usb-mount":
                self.json_reply({"path":mount_usb(body.get("device"))})
                return
            if tail == "system-status":
                self.json_reply(state.workflow.system_status())
                return
            with state.lock:
                if tail == "dji-scan":
                    result = state.dji_scan()
                elif tail == "dji-disconnect":
                    state.close_dji()
                    result = {"message":"DJI engine disconnected. Restore normal internet before uploading."}
                elif tail == "connect":
                    if body.get("mode") != "dji":
                        if state._workflow is not None and (state._workflow.get("recovery") or {}).get("dji"):
                            raise RuntimeError("Restore internet before changing camera mode.")
                        state.close_dji()
                    if body.get("mode") == "usb":
                        result = state.usb_connect(body.get("usb_source",""),body.get("preferences",{}))
                    elif body.get("mode") == "dji":
                        result = state.dji_connect(str(body.get("dji_address","")),body.get("preferences",{}))
                    elif body.get("mode") in ("airmtp", "inbox"):
                        result = state.airmtp_connect(body.get("airmtp", {}), body.get("preferences", {}), browse=body["mode"]=="inbox")
                    elif "preferences" in body:
                        result = state.managed_connect(str(body.get("address", "")), body["preferences"])
                    else:
                        result = state.connect(str(body.get("address", "")))
                elif tail == "save":
                    result = state.save(body.get("id"), body.get("date_folders", False), body.get("queue_upload", False),body.get("album",""),body.get("keep_tree",True),body.get("skip_identical",False),body.get("direct",False))
                elif tail == "configure":
                    result = state.workflow.configure(body.get("preferences", {}))
                elif tail == "restore":
                    state.close_dji()
                    result = state.workflow.restore(str(body.get("internet_uuid", "")),confirmed=body.get("confirmed") is True)
                elif tail == "retry-uploads":
                    state.workflow.retry()
                    result = state.workflow.summary()
                elif tail == "queue-existing":
                    result = state.workflow.enqueue_existing()
                else:
                    self.send_error(404)
                    return
            self.json_reply(result)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            self.json_reply({"error": str(exc)}, 400)

    def log_message(self, fmt, *args):
        # Don't print session token or image URLs.
        pass

SESSION_FILENAME = ".sony-picker-session.json"


def read_session(output):
    """Read only a private, local session descriptor; never follow redirects."""
    path = output / SESSION_FILENAME
    try:
        if path.is_symlink() or not path.is_file():
            return None
        info = path.stat()
        if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            return None
        with path.open(encoding="utf-8") as f:
            record = json.loads(f.read(4096))
        url = record["url"]
        match = re.fullmatch(r"http://127[.]0[.]0[.]1:([0-9]{1,5})/[A-Za-z0-9_-]{32}/", url)
        if not match or not 1 <= int(match[1]) <= 65535:
            return None
        return url
    except (OSError, ValueError, TypeError, KeyError):
        return None


def find_running_session(output, timeout=5):
    """Allow a simultaneous first launch time to publish and start serving."""
    deadline = time.monotonic() + timeout
    while True:
        url = read_session(output)
        if url:
            try:
                with OPENER.open(url + "session-status", timeout=0.5) as response:
                    data = json.loads(response.read(4096))
                if data == {"app": "sony-media-picker", "folder": str(output)}:
                    return url
            except (OSError, ValueError):
                pass
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.1)


def publish_session(output, url):
    path = output / SESSION_FILENAME
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=output, delete=False) as f:
            tmp = Path(f.name)
            json.dump({"url": url}, f)
        os.replace(tmp, path)
    finally:
        if tmp is not None and tmp.exists():
            tmp.unlink()


def remove_session(output, url):
    # Only remove our own record, while still holding the database lock.
    if read_session(output) == url:
        try:
            (output / SESSION_FILENAME).unlink()
        except OSError:
            pass


def verified_linux_lock_owner(output):
    """Return the same-user picker PID owning this exact flock, or None."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        lock = (output / ".sony-picker-v4.lock").stat()
        for line in Path("/proc/locks").read_text().splitlines():
            parts = line.split()
            if len(parts) < 8 or parts[1:4] != ["FLOCK", "ADVISORY", "WRITE"]:
                continue
            major, minor, inode = parts[5].split(":")
            if (int(major, 16), int(minor, 16), int(inode)) != (os.major(lock.st_dev), os.minor(lock.st_dev), lock.st_ino):
                continue
            pid = int(parts[4])
            if pid <= 1 or pid == os.getpid():
                return None
            proc = Path("/proc") / str(pid)
            if proc.stat().st_uid != os.getuid():
                return None
            args = (proc / "cmdline").read_bytes().split(b"\0")
            cwd = (proc / "cwd").resolve()
            # Only this installation, not another Python program or another
            # picker with its own independent lock.
            if len(args) < 2 or "python" not in Path(os.fsdecode(args[0])).name.lower():
                return None
            script = next((Path(os.fsdecode(a)) for a in args[1:] if Path(os.fsdecode(a)).name == "sony_gallery.py"), None)
            if script is None or (cwd / script).resolve() != Path(__file__).resolve():
                return None
            return pid
    except (OSError, ValueError, IndexError):
        pass
    return None


def request_old_instance_shutdown(output):
    # pidfd targets the verified process, not a recycled PID. Do not fall back
    # to a broad process-name kill, and never remove the lock file.
    if not sys.stdin.isatty() or not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        return False
    pid = verified_linux_lock_owner(output)
    if pid is None:
        return False
    try:
        fd = os.pidfd_open(pid)
    except OSError:
        return False
    try:
        print(f"Existing Sony Media Picker (PID {pid}) is not responding. Restart may interrupt active transfers.", flush=True)
        answer = input("Request graceful shutdown and reopen? [y/N] ").strip().lower()
        if answer not in ("y", "yes") or verified_linux_lock_owner(output) != pid:
            return False
        signal.pidfd_send_signal(fd, signal.SIGTERM)
        return True
    except (OSError, EOFError):
        return False
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description="Browse Sony JPEGs or import original media through AirMTP.")
    parser.add_argument("--address", default="", help="Camera IPv4 address; default auto-detect.")
    parser.add_argument("--port", type=int, default=64321, help="Camera SOAP port.")
    parser.add_argument("--output", type=Path, default=None, help="Override the saved download folder.")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--desktop", action="store_true", help="Open a native desktop window instead of a browser.")
    args = parser.parse_args()
    if args.desktop and args.no_browser:
        parser.error("Choose --desktop or --no-browser, not both.")
    try:
        webview=require_webview() if args.desktop else None
    except RuntimeError as exc:
        parser.error(str(exc))
    if args.address:
        private_address(args.address)
    try:
        output=args.output.expanduser().resolve() if args.output is not None else next_output_folder()
    except ValueError as exc:
        parser.error(str(exc))
    state = State(output, args.address, args.port)
    server = None
    url = None
    def terminate(signum,frame):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,terminate)
    try:
        # Acquire the existing per-folder lock before opening any UI.
        try:
            state.workflow
        except InstanceAlreadyRunning:
            existing = find_running_session(state.output)
            if existing is not None:
                print(f"Sony Media Picker is already running. Reusing:\n{existing}", flush=True)
                if args.desktop:
                    if not focus_existing(existing,OPENER):
                        open_window(existing,webview)
                elif not args.no_browser:
                    if not focus_existing(existing,OPENER):
                        webbrowser.open(existing)
                return 0
            if not args.no_browser and request_old_instance_shutdown(state.output):
                print("Waiting for the old process to finish safely…", flush=True)
                deadline = time.monotonic() + 25
                while True:
                    try:
                        state.workflow
                        break
                    except InstanceAlreadyRunning:
                        if time.monotonic() >= deadline:
                            print("The old process has not stopped. Finish any transfers and close its terminal; no force kill was attempted.", file=sys.stderr, flush=True)
                            return 1
                        time.sleep(.25)
            else:
                print("Sony Media Picker is already running for this folder, but its session could not be reached. Finish any transfers and close the previous app terminal before trying again.", file=sys.stderr, flush=True)
                return 1
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.state = state
        server.prefix = "/" + secrets.token_urlsafe(24) + "/"
        url = f"http://127.0.0.1:{server.server_port}{server.prefix}"
        publish_session(state.output, url)
        print(f"Open this address in your laptop browser:\n{url}\nKeep this terminal open. Ctrl+C to exit.", flush=True)
        if args.desktop:
            thread=threading.Thread(target=server.serve_forever,daemon=True,name="picker-http")
            thread.start()
            try:
                open_window(url,webview,state)
            finally:
                server.shutdown()
                thread.join(timeout=5)
        else:
            if not args.no_browser:
                threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"Cannot start Sony Media Picker: {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        if server is not None:
            server.server_close()
        if state._workflow is not None:
            if url is not None:
                remove_session(state.output, url)
            state._workflow.import_cancel.set()
            state._workflow.stop_event.set()
            state.close_dji()
            state._workflow.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
