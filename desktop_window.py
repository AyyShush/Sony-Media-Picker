"""Native window for the existing authenticated loopback app (optional pywebview)."""
import json
import sys
import os
import subprocess
from pathlib import Path
import threading
import urllib.request


def require_webview():
    try:
        import webview
        return webview
    except ImportError as exc:
        hint = "sudo apt install python3-webview" if sys.platform.startswith("linux") else "py -3 -m pip install pywebview"
        raise RuntimeError("Desktop mode requires pywebview. Install it with: "+hint) from exc


def focus_existing(url, opener):
    origin=url.split("/",3)[0]+"//"+url.split("/",3)[2]
    request=urllib.request.Request(url+"desktop-focus",data=b"{}",headers={"Origin":origin,"Content-Type":"application/json"})
    try:
        with opener.open(request,timeout=3) as response:
            return bool(json.load(response).get("focused"))
    except Exception:
        return False


def can_close(state):
    """Don't terminate a backend in the middle of a disk/network operation."""
    if state is None:
        return True
    if not state.lock.acquire(blocking=False):
        return False
    try:
        flow=state.workflow
        if not flow.lock.acquire(blocking=False):
            return False
        try:
            return not (flow.import_activity.get("active") or flow.cloud_setup.get("state")=="running")
        finally:
            flow.lock.release()
    finally:
        state.lock.release()


def open_window(url, webview, state=None):
    # No privileged JavaScript/Python bridge is exposed; the existing tokenized
    # localhost API provides the same security boundary as browser mode.
    if hasattr(webview,"settings"):
        webview.settings["ALLOW_DOWNLOADS"]=True
    window=webview.create_window("Sony Media Picker",url,width=1360,height=880,min_size=(800,600),
                                 confirm_close=False)
    if state is not None:
        state.desktop_window=window
        def closing():
            if can_close(state):
                return True
            def warn():
                try:
                    window.evaluate_js("alert('A transfer or cloud operation is active. Cancel the import or pause uploads, then wait for the current file to finish before closing.')")
                except Exception:
                    pass
            threading.Thread(target=warn,daemon=True).start()
            return False
        window.events.closing += closing
    try:
        webview.start(gui="gtk" if sys.platform.startswith("linux") else None,debug=False,private_mode=True)
    finally:
        if state is not None:
            state.desktop_window=None

def choose_folder(window):
    if window is None:
        raise RuntimeError("Use desktop mode for the native folder picker, or enter a folder path manually.")
    webview=require_webview()
    kind=getattr(webview,"FOLDER_DIALOG",None)
    if kind is None:
        kind=webview.FileDialog.FOLDER
    selected=window.create_file_dialog(kind,allow_multiple=False)
    return str(Path(selected[0]).resolve()) if selected else ""


def open_local(path):
    path=Path(path).resolve(strict=True)
    if os.name=="nt":
        os.startfile(str(path))
    else:
        command="open" if sys.platform=="darwin" else "xdg-open"
        subprocess.Popen([command,str(path)],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
