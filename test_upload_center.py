"""Upload dashboard backend regression tests using a simulated rclone and network."""
from pathlib import Path
import tempfile
import sony_gallery as app
from test_workflow import Runner, CAM, HOME

with tempfile.TemporaryDirectory() as tmp:
    out=Path(tmp)
    flow=app.Workflow(out,Runner())
    flow.configure(dict(camera_uuid=CAM,internet_uuid=HOME,remote="gdrive",remote_folder="Trip",auto_upload=True))
    (out/"photo.JPG").write_bytes(b"photo")
    (out/"clip.MP4").write_bytes(b"video content")
    (out/"image.ARW").write_bytes(b"raw original")
    inbox=out/app.STAGING_NAME
    inbox.mkdir()
    (inbox/"hidden.JPG").write_bytes(b"not selected")
    assert flow.local_media()["total"]==3
    assert flow.local_media("clip")["files"][0]["path"]=="clip.MP4"
    for path in ("photo.JPG","clip.MP4","image.ARW"):
        assert flow.enqueue(path)
    report=flow.summary()
    assert report["stats"]["pending"]=={"count":3,"bytes":30}
    assert flow.summary(query="clip")["total"]==1
    assert flow.summary("uploaded")["total"]==0
    flow.set_paused(True)
    assert not flow.process_one()
    assert app.Workflow(out,flow.runner).summary()["paused"]
    removable=flow.summary(query="image")["jobs"][0]["id"]
    flow.job_action(removable,"remove")
    assert (out/"image.ARW").is_file()
    flow.set_paused(False)
    assert flow.process_one()
    assert flow.summary("uploaded")["total"]==1
    uploaded=flow.summary("uploaded")["jobs"][0]["id"]
    try: flow.job_action(uploaded,"remove")
    except ValueError: pass
    else: raise AssertionError("verified job must not be removed")
    (out/"clip.MP4").write_bytes(b"modified")
    assert flow.process_one()
    failed=flow.summary("failed")["jobs"][0]["id"]
    flow.job_action(failed,"retry")
    assert flow.summary("pending")["total"]==1
    assert flow.summary("failed")["total"]==0
    try: flow.enqueue(str(inbox/"hidden.JPG"))
    except ValueError: pass
    else: raise AssertionError("inbox must not be queued")
print("PASS: upload totals, filtering, local media picker, persistent pause, requeue/remove, and file protection.")
