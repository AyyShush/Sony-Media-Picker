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
    root=Path(tmp)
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
