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
