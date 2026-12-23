import tempfile, ast
from pathlib import Path
import sony_gallery as app
from test_workflow import Runner, CAM, HOME

with tempfile.TemporaryDirectory() as tmp:
    out = (Path(tmp) / "media").resolve()
    r = Runner()
    flow = app.Workflow(out, r)
    prefs = dict(camera_uuid=CAM, internet_uuid=HOME, remote="gdrive", remote_folder="Trip",
                 queue_uploads=True, auto_upload=True)
    flow.configure(prefs)
    flow.prepare(airmtp=True)
    assert r.active == HOME and r.vpn == "disconnected"
    assert not any(a[0] == "nmcli" and "up" in a for a in r.log)
    assert not flow.can_upload()[0]
    script = Path(tmp) / "airmtp.py"
    script.write_text("""
import sys
from pathlib import Path
a=sys.argv
assert a[a.index('--action')+1]=='getfiles'
assert a[a.index('--startdate')+1]=='12/20/26'
assert a[a.index('--enddate')+1]=='12/22/26'
assert a[a.index('--ipaddress')+1]=='auto'
assert a[a.index('--downloadhistory')+1]=='ignore'
assert a[a.index('--camerasleepwhendone')+1]=='yes'
p=Path(a[a.index('--outputdir')+1])/'20261221'/'142030'/'1'
p.mkdir(parents=True)
for n,b in [('DSC00001.JPG',b'\\xff\\xd8jpeg'),('DSC00001.ARW',b'RAWoriginal'),('C0001.MP4',b'videooriginal'),('C0002.MTS',b'AVCHD')]:
    (p/n).write_bytes(b)
print('Transferred four')
""")
    a = app.AirMTP(out)
    args = a.options(dict(ip="auto", start="2026-12-20", end="2026-12-22", types=["jpeg","raw","video"]))
    a.ingest(a.script(str(script)), args, flow)
    flow.restore()
    assert r.active == HOME and r.vpn == "connected"
    assert flow.can_upload()[0]
    a.catalogue()
    assert len(a.photos) == 4
    assert {p["media"] for p in a.photos} == {"jpeg","raw","video"}
    assert all(p["date"] == "2026-12-21T14:20:30" for p in a.photos)
    assert flow.enqueue_existing()["queued"] == 0
    for p in a.photos:
        try: flow.enqueue(str(p["local"].relative_to(out)))
        except ValueError: pass
        else: raise AssertionError("Inbox must never be queued")
    state = app.State(out, "", 64321)
    state._workflow = flow
    result = state.airmtp_connect({}, {}, browse=True)
    assert result["mode"] == "airmtp"
    raw = next(p for p in result["photos"] if p["media"] == "raw")
    video = next(p for p in result["photos"] if p["media"] == "video")
    jpeg = next(p for p in state.camera.photos if p["media"] == "jpeg")
    assert state.camera.preview(jpeg).startswith(b"\xff\xd8")
    for p in [raw, video]:
        got = state.save(p["id"], True, True)
        assert (out / got["saved"]).read_bytes() == state.camera.photos[p["id"]]["local"].read_bytes()
        assert got["queued"]
    assert flow.summary()["counts"] == {"pending": 2}
    state.save(raw["id"], True, False)
    assert len(list((out / "2026-12-21").glob("*.ARW"))) == 2
    assert flow.process_one() and flow.process_one()
    assert len(r.cloud) == 2
    # Failed partial files stay quarantined.
    script.write_text("import sys; from pathlib import Path; (Path(sys.argv[sys.argv.index('--outputdir')+1])/'bad.MP4').write_bytes(b'partial'); sys.exit(1)")
    try: a.ingest(script, args, flow)
    except RuntimeError: pass
    else: raise AssertionError("Failed import")
    assert len(a.catalogue()) == 4
    assert list(a.inbox.glob("partial-*"))
    try: a.options(dict(ip="8.8.8.8"))
    except ValueError: pass
    else: raise AssertionError("External address")
    try: a.options(dict(start="2026-12-22",end="2026-12-21"))
    except ValueError: pass
    else: raise AssertionError("Inverted dates")

print("PASS: AirMTP command, originals, inbox, network and failure handling.")

# Live progress and cancellation must work while the import holds flow.lock.
import threading, time
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    flow = app.Workflow(root / "media", Runner())
    state = app.State(flow.output, "", 64321)
    state._workflow = flow
    script = root / "airmtp.py"
    script.write_text("""
import sys, time
from pathlib import Path
p = Path(sys.argv[sys.argv.index('--outputdir')+1])/'slow.ARW'
print('Camera connected; receiving slow.ARW', flush=True)
with p.open('wb') as f:
    for _ in range(200):
        f.write(b'x'*4096); f.flush(); time.sleep(.05)
""")
    errors = []
    def run():
        try: state.airmtp_connect({"path":str(script)}, {})
        except Exception as exc: errors.append(exc)
    th = threading.Thread(target=run)
    th.start()
    try:
        deadline = time.monotonic()+10
        while time.monotonic()<deadline:
            activity = flow.summary()["import_activity"]
            if activity.get("bytes",0)>0: break
            time.sleep(.1)
        assert activity["active"] and activity["bytes"]>0, activity
        assert activity["file"]=="slow.ARW" and "Camera connected" in activity["log"]
        flow.import_cancel.set()
        th.join(12)
        assert not th.is_alive()
        assert errors and isinstance(errors[0],InterruptedError), errors
        assert flow.summary()["import_activity"]["stage"]=="Cancelled"
        assert not flow.summary()["import_activity"]["active"]
        assert not list((flow.output / app.STAGING_NAME).glob("batch-*"))
        assert list((flow.output / app.STAGING_NAME).glob("partial-*"))
        assert not flow.get("recovery")
    finally:
        flow.import_cancel.set()
        th.join(15)
print("PASS: live byte/file/log polling and cancellation, with network restoration and quarantined partials.")
