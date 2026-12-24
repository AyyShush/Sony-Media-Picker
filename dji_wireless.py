"""Optional DJI Osmo wireless import via the MIT-licensed Osmo Client."""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from urllib.error import URLError


def engine_path():
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return base / "sony-media-picker" / "osmo-client"


def engine_python(root):
    return root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def engine_ready():
    root = engine_path()
    return (root / "osmo_client.py").is_file() and engine_python(root).is_file()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class DjiCamera:
    def __init__(self):
        self.photos = []
        self.process = None
        self.temp = None
        self.port = None
        self.token = secrets.token_urlsafe(32)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.stop = threading.Event()
        self.keepalive = None
        self.address = ""

    def start(self):
        if self.process and self.process.poll() is None:
            return
        if not engine_ready():
            raise RuntimeError("DJI wireless engine not installed. Run bash install-dji.sh on Debian, then restart the app.")
        self.close()
        self.stop = threading.Event()
        self.temp = tempfile.TemporaryDirectory(prefix="picker-dji-")
        ready = Path(self.temp.name) / "ready.json"
        env = {k:v for k,v in os.environ.items() if not k.lower().endswith("_proxy")}
        env.update(PICKER_DJI_READY=str(ready), PICKER_DJI_TOKEN=self.token, NO_PROXY="127.0.0.1,localhost,192.168.2.1")
        root = engine_path()
        try:
            self.process = subprocess.Popen([str(engine_python(root)), str(Path(__file__).with_name("dji_bridge.py").resolve()), str(root)],
                                            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name=="nt" else 0)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError("DJI engine stopped during startup. Check Bluetooth, Python dependencies and the installation.")
                if ready.is_file():
                    self.port = int(json.loads(ready.read_text())["port"])
                    try:
                        self.request("/api/cameras")
                        return
                    except URLError:
                        pass
                time.sleep(.2)
            raise RuntimeError("DJI engine did not start within 20 seconds.")
        except Exception:
            self.close()
            raise

    def open(self, path, body=None, timeout=20):
        if not self.port or self.stop.is_set():
            raise RuntimeError("DJI engine is disconnected.")
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data,
            headers={"X-Media-Picker-Token": self.token, "Content-Type": "application/json"})
        return self.opener.open(request, timeout=timeout)

    def request(self, path, body=None):
        with self.open(path, body) as response:
            result = json.load(response)
        if result.get("ok") is False:
            raise RuntimeError(result.get("error") or "DJI engine rejected the request.")
        return result

    @staticmethod
    def devices(snapshot):
        rows = {}
        for item in snapshot.get("known", []) + snapshot.get("nearby", []):
            address = str(item.get("address", "")).upper()
            if re.fullmatch(r"[A-F0-9:.-]{12,36}", address):
                rows[address] = {"address": address, "name": str(item.get("name") or "DJI camera"),
                                 "seen": bool(item.get("seen"))}
        return list(rows.values())

    def discover(self, seconds=9):
        self.start()
        self.request("/api/cameras/scan", {})
        until = time.monotonic() + seconds
        while True:
            rows = self.devices(self.request("/api/cameras"))
            if any(r["seen"] for r in rows) or time.monotonic() >= until:
                return rows
            time.sleep(.5)

    @staticmethod
    def check(cancel):
        if cancel.is_set():
            raise InterruptedError("DJI transfer cancelled.")

    def connect(self, address, progress, cancel):
        self.start()
        address = address.upper()
        if address not in {row["address"] for row in self.devices(self.request("/api/cameras"))}:
            raise ValueError("Select a discovered DJI camera first. Turn it on and scan again.")
        self.address = address
        self.request("/api/cameras/connect", {"address": address})
        until = time.monotonic() + 150
        while time.monotonic() < until:
            self.check(cancel)
            s = self.request("/api/cameras")
            if s.get("stage_error"):
                raise RuntimeError("DJI connection: " + str(s["stage_error"]))
            progress(str(s.get("stage_note") or s.get("stage") or "Waiting for Bluetooth and camera Wi-Fi")[:300])
            if s.get("link") == "on" and s.get("target") == address:
                break
            time.sleep(.7)
        else:
            raise RuntimeError("DJI connection timed out. Approve pairing on the camera, close DJI Mimo and check Bluetooth/Wi-Fi.")
        progress("Connected. Reading camera storage")
        self.request("/api/media/mode/on", {})
        self.keepalive = threading.Thread(target=self.renew, args=(self.stop,), daemon=True)
        self.keepalive.start()
        before = self.request("/api/media").get("updated")
        self.request("/api/media/refresh", {})
        until = time.monotonic() + 90
        while time.monotonic() < until:
            self.check(cancel)
            m = self.request("/api/media")
            if m.get("state") == "error":
                raise RuntimeError("DJI catalogue: " + str(m.get("error") or "Camera refused media listing."))
            if m.get("state") == "idle" and not m.get("cached") and m.get("updated") and m.get("updated") != before:
                self.photos = self.manifest(m.get("files", []), address)
                if m.get("stores") and not any(value=="ok" for value in m["stores"].values()):
                    raise RuntimeError("Camera storage did not respond. Check that a memory card is inserted and the camera is idle.")
                return "Camera returned a partial catalogue. Refresh to try again." if m.get("partial") else ""
            progress("Reading camera storage (waiting for a fresh catalogue)")
            time.sleep(.6)
        raise RuntimeError("Camera media listing timed out. Reconnect and try again.")

    def renew(self, stop):
        while not stop.wait(10):
            try:
                self.request("/api/media/mode/on", {})
            except Exception:
                if stop.is_set():
                    return

    @staticmethod
    def manifest(rows, address):
        kinds = {".jpg":"jpeg", ".jpeg":"jpeg", ".dng":"raw", ".mp4":"video", ".mov":"video", ".png":"other"}
        result = []
        seen = set()
        for row in rows:
            name = str(row.get("name", ""))
            path = str(row.get("path", ""))
            kind = kinds.get(Path(name).suffix.lower())
            store = row.get("storage")
            size = row.get("size")
            if (not kind or not name or name.startswith(".") or re.search(r'[\\/:*?"<>|\x00-\x1f]', name)
                or not path or any(p == ".." for p in path.split("/")) or "\\" in path
                or type(store) is not int or store not in (0,1) or type(size) is not int or size < 0):
                continue
            key = (store, path)
            if key in seen:
                continue
            seen.add(key)
            thumb = row.get("thumb")
            if not isinstance(thumb,str) or not thumb or ".." in thumb.split("/") or "\\" in thumb:
                thumb = ""
            identity = urllib.parse.quote(address + "/" + str(store) + "/" + path, safe="/")
            result.append({"name":name,"date":str(row.get("stamp") or row.get("date") or ""),"size":size,"quality":Path(name).suffix[1:].upper(),
                           "media":kind,"previewable":kind=="jpeg","thumb_available":bool(thumb) or kind=="jpeg",
                           "storage":store,"path":path,"thumb_path":thumb,"full":"dji://camera/"+identity})
        return result

    def media_url(self, photo, thumb=False):
        if thumb and photo["thumb_path"]:
            path = photo["thumb_path"]
            route = "/api/media/thumb"
        else:
            path = photo["path"]
            route = "/api/media/file"
        return route + "?" + urllib.parse.urlencode({"s": photo["storage"], "p":path})

    def preview(self, photo, kind):
        if kind != "thumb" and not photo["previewable"]:
            raise ValueError("Save this original to view it.")
        with self.open(self.media_url(photo, kind=="thumb")) as response:
            data = response.read(32*1024*1024+1)
        if len(data)>32*1024*1024 or not data.startswith(b"\xff\xd8"):
            raise ValueError("Camera did not return a JPEG preview.")
        return data

    def download(self, photo, target, progress, cancel):
        target.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            self.check(cancel)
            with self.open(self.media_url(photo), timeout=25) as response:
                length = response.headers.get("Content-Length")
                expected = int(length) if length and length.isdigit() else photo["size"]
                if expected <= 0 or (photo["size"] and expected % (2**32) != photo["size"] % (2**32)):
                    raise RuntimeError("Camera file size differs from catalogue. Refresh the library.")
                if shutil.disk_usage(target).free < expected:
                    raise RuntimeError("Not enough space to save the DJI original.")
                with tempfile.NamedTemporaryFile(dir=target, prefix=".dji-transfer-", delete=False) as f:
                    temp = Path(f.name)
                    count = 0
                    started = time.monotonic()
                    progress(count, expected, 0)
                    while True:
                        self.check(cancel)
                        self.check(self.stop)
                        chunk = response.read(1024*1024)
                        if not chunk:
                            break
                        count += len(chunk)
                        if count > expected:
                            raise RuntimeError("Camera returned more bytes than expected.")
                        f.write(chunk)
                        progress(count, expected, count/max(.1,time.monotonic()-started))
                    if count != expected:
                        raise RuntimeError("Incomplete DJI download. Retry the file.")
                    f.flush()
                    os.fsync(f.fileno())
            self.check(cancel)
            name = photo["name"]
            for i in range(10000):
                p = target / (name if i==0 else f"{Path(name).stem}-{i}{Path(name).suffix}")
                try:
                    # A same-directory hardlink publishes a complete file without overwriting anything.
                    os.link(temp,p)
                    return p.name
                except FileExistsError:
                    continue
            raise RuntimeError("Too many files with the same name.")
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    def close(self):
        self.stop.set()
        process = self.process
        if process and process.poll() is None:
            try:
                if os.name == "nt":
                    process.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    process.terminate()
                process.wait(timeout=25)
            except (OSError, subprocess.TimeoutExpired):
                process.kill()
                process.wait(timeout=5)
        self.process = None
        self.port = None
        if self.temp:
            self.temp.cleanup()
            self.temp = None
