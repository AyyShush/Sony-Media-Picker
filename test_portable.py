"""Portable manual-network and guided OAuth behavior without real credentials."""
import tempfile
from pathlib import Path
import time
import sony_gallery as app
from test_workflow import Runner

class CloudRunner(Runner):
    def __init__(self):
        super().__init__()
        self.names=["gdrive"]
    def __call__(self,args,timeout=15):
        if args[:2]==["rclone","listremotes"]:
            return "\n".join(n+":" for n in self.names)
        if args[:3]==["rclone","config","create"]:
            assert args[4:]==["drive","scope","drive.file","config_is_local","true"]
            self.names.append(args[3])
            return "SECRET_TOKEN_SHOULD_NOT_BE_DISPLAYED"
        if args[:2]==["rclone","lsd"]:
            assert args[2].rstrip(":") in self.names
            return ""
        return super().__call__(args,timeout)

with tempfile.TemporaryDirectory() as tmp:
    flow=app.Workflow(Path(tmp),CloudRunner())
    flow.manual_network=True
    assert not flow.settings()["manage_wifi"]
    assert not flow.settings()["manage_vpn"]
    flow.prepare()
    assert not flow.can_upload()[0]
    try: flow.restore()
    except RuntimeError:pass
    else:raise AssertionError("manual restoration must be confirmed")
    flow.restore(confirmed=True)
    assert flow.can_upload()[0]
    flow.prepare(airmtp=True)
    flow.restore()
    assert flow.can_upload()[0]
    flow.setup_drive("SonyDrive")
    for _ in range(100):
        if flow.cloud_setup["state"]!="running":break
        time.sleep(.01)
    assert flow.cloud_setup["state"]=="ready"
    assert "SECRET_TOKEN" not in str(flow.cloud_setup)
    assert "reachable" in flow.test_remote("SonyDrive")["message"]
    try:flow.setup_drive("SonyDrive")
    except ValueError:pass
    else:raise AssertionError("existing remote must not be replaced")
print("PASS: manual network guard, confirmation, AirMTP manual restore, guided Drive setup and secret-free status.")

with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp).resolve()
    flow=app.Workflow(root / "media",CloudRunner())
    flow.configure({"remote":"gdrive","ui":{"setup_complete":True,"theme":"light","accent":"blue","tile":300,"mode":"airmtp","range":"week","date_folders":True}})
    reopened=app.Workflow(root / "media",CloudRunner())
    assert reopened.settings()["remote"]=="gdrive"
    assert reopened.settings()["ui"]["setup_complete"]
    assert reopened.settings()["ui"]["tile"]==300
    before=reopened.settings()
    for invalid in ({"theme":"bad"},{"tile":999},{"group":"false"},{"air_ip":"8.8.8.8"},{"air_start":"invalid"},{"unknown":True}):
        try: reopened.configure({"ui":invalid})
        except ValueError: pass
        else: raise AssertionError(invalid)
        assert reopened.settings()==before
    reopened.configure({"ui":{"accent":"green"}})
    assert reopened.settings()["ui"]["theme"]=="light"
    config=root / "config" / "launcher.json"
    assert app.set_next_output_folder(str(root / "media"),config)==root / "media"
    assert app.next_output_folder(config)==root / "media"
    for invalid in ("relative",str(root / "missing")):
        try: app.set_next_output_folder(invalid,config)
        except ValueError: pass
        else: raise AssertionError(invalid)
        assert app.next_output_folder(config)==root / "media"
print("PASS: persisted setup and preferences, invalid values rejected, partial updates and next-launch folder.")

with tempfile.TemporaryDirectory() as tmp:
    flow=app.Workflow(Path(tmp),CloudRunner())
    profile={"ui":{"mode":"airmtp","air_preset":"all","air_raw":True,"air_video":True},
             "remote":"gdrive","remote_folder":"Vacation/Caracas","queue_uploads":True,"auto_upload":False}
    saved=flow.transfer_profiles("save","Holiday RAW",profile)["profiles"]["Holiday RAW"]
    assert saved["remote_folder"]=="Vacation/Caracas" and saved["ui"]["mode"]=="airmtp"
    assert not flow.settings()["queue_uploads"] # saving a preset must not activate it
    assert app.Workflow(Path(tmp),CloudRunner()).transfer_profiles()["profiles"]["Holiday RAW"]==saved
    try: flow.transfer_profiles("save","Unsafe",{"remote_folder":"../outside"})
    except ValueError: pass
    else: raise AssertionError("invalid destination")
    assert flow.transfer_profiles("delete","Holiday RAW")["profiles"]=={}
print("PASS: named transfer profiles, validation, persistence and removal without changing active setup.")

# Exercise the real OS lock and HTTP server using separate processes.
import json
import os
import subprocess
import sys

def launch(root):
    command = [sys.executable, "-u", str(Path(app.__file__).resolve()),
               "--output", str(root), "--no-browser"]
    return command, subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

def stop_process(process, abrupt=False):
    if process.poll() is None:
        if abrupt:
            process.kill()
        else:
            process.terminate()
    try:
        return process.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        return process.communicate(timeout=5)

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    media = root / "DSC00001.jpg"
    media.write_bytes(b"existing photo")
    descriptor = root / app.SESSION_FILENAME
    # A stale descriptor must never redirect a new launch.
    descriptor.write_text('{"url":"https://example.com/"}',encoding="utf-8")
    assert app.read_session(root) is None
    command, first = launch(root)
    try:
        # Launch immediately, not only after the first app is fully ready.
        second = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 15
            while first.poll() is None and second.poll() is None and time.monotonic() < deadline:
                time.sleep(.05)
            assert (first.poll() is None) != (second.poll() is None), "Exactly one instance must remain active"
            active, duplicate = (first, second) if first.poll() is None else (second, first)
            out, err = duplicate.communicate(timeout=5)
            assert duplicate.returncode == 0, (out, err)
            url = app.find_running_session(root, timeout=5)
            assert url and url in out and "Reusing" in out, (out, err)
            with app.OPENER.open(url, timeout=3) as response:
                assert response.status == 200
            # Exercise the real authenticated HTTP endpoint, not only the
            # direct Workflow method, before testing restart persistence.
            origin = url.split("/", 3)[0] + "//" + url.split("/", 3)[2]
            request = app.urllib.request.Request(url+"mode-setups", data=json.dumps({
                "action":"save-and-apply","mode":"inbox","values":{"ui":{"mode":"inbox"},"queue_uploads":False}
            }).encode(), headers={"Origin":origin,"Content-Type":"application/json"})
            with app.OPENER.open(request, timeout=3) as response:
                result=json.load(response)
            assert result["settings"]["ui"]["mode"]=="inbox"
            assert result["setups"]["inbox"]["queue_uploads"] is False
            flow = app.Workflow(root, CloudRunner())
            flow.configure({"ui":{"theme":"light"}})
            assert media.read_bytes() == b"existing photo"
            # Force an abrupt exit and leave the stale descriptor behind.
            stop_process(active, abrupt=True)
            assert descriptor.exists()
            _, restarted = launch(root)
            try:
                deadline = time.monotonic() + 15
                restarted_url = None
                while time.monotonic() < deadline and restarted.poll() is None:
                    candidate = app.find_running_session(root, timeout=.2)
                    if candidate and candidate != url:
                        restarted_url = candidate
                        break
                assert restarted_url, "Restart must replace stale session"
                assert app.Workflow(root, CloudRunner()).settings()["ui"]["theme"] == "light"
                assert app.Workflow(root, CloudRunner()).mode_setups()["setups"]["inbox"]["ui"]["mode"]=="inbox"
                assert media.read_bytes() == b"existing photo"
            finally:
                stop_process(restarted)
            if os.name != "nt":
                assert not descriptor.exists(), "Graceful shutdown must remove session descriptor"
        finally:
            stop_process(second)
    finally:
        stop_process(first)
print("PASS: simultaneous duplicate launch, valid session reuse, crash recovery, saved media and settings preserved.")

# Saved mode setups are isolated, survive reopening, and don't edit named profiles.
with tempfile.TemporaryDirectory() as tmp:
    flow=app.Workflow(Path(tmp),CloudRunner())
    jpeg={"ui":{"mode":"smartphone","range":"today"},"queue_uploads":True,"auto_upload":False,"remote":"gdrive","remote_folder":"Travel/JPEG"}
    raw={"ui":{"mode":"airmtp","air_preset":"month","air_jpeg":False,"air_raw":True,"air_video":True},"queue_uploads":False,"remote_folder":"RAW"}
    flow.transfer_profiles("save","Holiday",jpeg)
    before=flow.settings()
    flow.mode_setups("save","smartphone",jpeg)
    assert flow.settings()==before
    result=flow.mode_setups("save-and-apply","airmtp",raw)
    assert result["settings"]["ui"]["mode"]=="airmtp"
    assert result["settings"]["ui"]["setup_complete"]
    assert not result["settings"]["queue_uploads"]
    assert result["setups"]["smartphone"]["remote_folder"]=="Travel/JPEG"
    assert result["setups"]["airmtp"]["ui"]["air_preset"]=="month"
    reopened=app.Workflow(Path(tmp),CloudRunner())
    assert reopened.mode_setups()["setups"]==result["setups"]
    assert reopened.transfer_profiles()["profiles"]["Holiday"]["remote_folder"]=="Travel/JPEG"
    unchanged=reopened.mode_setups()
    prefs=reopened.settings()
    for invalid in ({"ui":{"mode":"inbox"}},{"ui":{"mode":"airmtp","air_raw":False,"air_jpeg":False,"air_video":False,"air_other":False}},{"ui":{"mode":"airmtp"},"queue_uploads":True}):
        try: reopened.mode_setups("save-and-apply","airmtp",invalid)
        except ValueError: pass
        else: raise AssertionError("Invalid mode preset was accepted")
        assert reopened.mode_setups()==unchanged and reopened.settings()==prefs
    reopened.camera_active=True
    try: reopened.mode_setups("save-and-apply","smartphone",jpeg)
    except RuntimeError: pass
    else: raise AssertionError("A preset must not activate during camera use")
    assert reopened.mode_setups()==unchanged and reopened.settings()==prefs
    reopened.camera_active=False
    changed=reopened.mode_setups("save-and-apply","smartphone",jpeg)
    assert changed["settings"]["queue_uploads"] and not changed["settings"]["auto_upload"]
    assert changed["settings"]["remote_folder"]=="Travel/JPEG"
    assert changed["setups"]["airmtp"]==result["setups"]["airmtp"]
print("PASS: independent mode setups, atomic activation, validation, persistence and active-transfer guard.")
