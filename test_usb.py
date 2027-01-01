"""Mounted-camera import, HTTP access and cloud queue tests (no physical device)."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import Request
from urllib.error import HTTPError

import sony_gallery as app
from usb_import import UsbCamera, album_parts, discover_mounts, mount_usb
from test_workflow import Runner, HOME


class USBTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name).resolve()
        self.source=self.root/"camera"
        self.output=self.root/"library"
        self.output.mkdir()
        (self.source/"DCIM"/"100MSDCF").mkdir(parents=True)
        (self.source/"PRIVATE"/"AVCHD").mkdir(parents=True)
        self.originals={
            "DCIM/100MSDCF/DSC0001.JPG":b"\xff\xd8mock jpeg",
            "DCIM/100MSDCF/DSC0001.ARW":b"raw data",
            "PRIVATE/AVCHD/CLIP.MP4":b"mp4 original bytes"*100000,
            "PRIVATE/AVCHD/CLIP.LRF":b"proxy bytes",
            "PRIVATE/AVCHD/CLIP.SRT":b"subtitles",
        }
        for name,data in self.originals.items():
            (self.source/name).write_bytes(data)
        (self.source/"ignore.txt").write_text("not media")
        (self.source/".private.JPG").write_bytes(b"private")
        self.runner=Runner()
        self.state=app.State(self.output,"",0)
        self.state._workflow=app.Workflow(self.output,self.runner)
        self.flow=self.state.workflow

    def tearDown(self):
        self.tmp.cleanup()

    def connect(self):
        with patch("sony_gallery.discover_mounts",return_value=[]):
            return self.state.usb_connect(str(self.source),{"remote":"gdrive","remote_folder":"Trips","queue_uploads":True,
                    "auto_upload":False,"ui":{"mode":"usb","usb_album":"Venezuela","usb_tree":True}})

    def test_import_all_preserve_tree_queue_and_history(self):
        data=self.connect()
        self.assertEqual(data["mode"],"usb")
        self.assertEqual(len(data["photos"]),5)
        self.assertTrue(next(p for p in data["photos"] if p["media"]=="raw")["thumb_available"])
        self.assertEqual(self.flow.settings()["internet_uuid"],HOME)
        self.assertIsNone(self.flow.get("recovery"))
        self.assertTrue(self.flow.can_upload()[0])
        self.assertFalse(any(x[:2]==["nordvpn","disconnect"] or "up" in x for x in self.runner.log))
        for row in data["photos"]:
            result=self.state.save(row["id"],False,True,"Venezuela",True)
            self.assertEqual(result["saved"],"Venezuela/"+row["relative"])
            self.assertEqual((self.output/result["saved"]).read_bytes(),self.originals[row["relative"]])
            self.assertTrue(result["queued"])
        jobs=self.flow.summary()["jobs"]
        self.assertEqual(len(jobs),5)
        self.assertTrue(all(j["dest"].startswith("Trips/Venezuela/") for j in jobs))
        self.flow.manual_upload=True
        for _ in jobs:
            self.assertTrue(self.flow.process_one())
        self.assertEqual(self.flow.summary()["counts"],{"uploaded":5})
        for relative,original in self.originals.items():
            self.assertEqual(self.runner.cloud["gdrive:Trips/Venezuela/"+relative],original)
        self.assertTrue(all(p["import_status"]=="saved" for p in self.connect()["photos"]))
        self.assertEqual(len(self.state.library()["files"]),5)
        self.assertEqual(dict((k,(self.source/k).read_bytes()) for k in self.originals),self.originals)

    def test_duplicates_cancellation_and_invalid_paths(self):
        self.connect()
        camera=self.state.camera
        p=camera.photos[0]
        result=self.state.save(0,False,False,"Album",False)
        duplicate=self.state.save(0,False,False,"Album",False)
        self.assertNotEqual(result["saved"],duplicate["saved"])
        self.assertEqual((self.output/result["saved"]).read_bytes(),(self.output/duplicate["saved"]).read_bytes())
        for bad in ("../escape","/absolute","C:\\evil","a/.hidden","CON","a//b"):
            with self.assertRaises(ValueError):
                album_parts(bad)
        cancel=threading.Event()
        def progress(count,*_):
            if count:cancel.set()
        with self.assertRaises(InterruptedError):
            camera.download(p,self.output/"Cancelled",progress,cancel)
        self.assertFalse(list((self.output/"Cancelled").iterdir()))
        (self.source/p["relative"]).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            camera.path(p)
        with self.assertRaises(ValueError):
            UsbCamera(str(self.output),self.output,app.USB_MEDIA_TYPES)

    def test_http_video_seek_and_image(self):
        data=self.connect()
        server=app.ThreadingHTTPServer(("127.0.0.1",0),app.Handler)
        server.state=self.state;server.prefix="/test/"
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        url=f"http://127.0.0.1:{server.server_port}/test/"
        try:
            jpeg=next(p for p in data["photos"] if p["media"]=="jpeg")
            video=next(p for p in data["photos"] if p["video"])
            with app.OPENER.open(url+f'photo/{jpeg["id"]}/preview') as response:
                self.assertEqual(response.read(),self.originals[jpeg["relative"]])
            with app.OPENER.open(Request(url+f'photo/{video["id"]}/view',headers={"Range":"bytes=0-9"})) as response:
                self.assertEqual(response.status,206)
                self.assertEqual(response.read(),self.originals[video["relative"]][:10])
            (self.source/video["relative"]).unlink()
            with self.assertRaises(HTTPError):
                app.OPENER.open(url+f'photo/{video["id"]}/view')
        finally:
            server.shutdown();server.server_close()

    def test_mount_requires_detected_device_and_read_only(self):
        import usb_import
        unmounted={"path":"","device":"/dev/sdb1","label":"CAM","identity":"123"}
        with patch.object(usb_import.sys,"platform","linux"),patch.object(usb_import,"discover_mounts",side_effect=[[unmounted],[{**unmounted,"path":str(self.source)}]]),patch.object(usb_import.subprocess,"run") as run:
            self.assertEqual(mount_usb("/dev/sdb1"),str(self.source))
            self.assertEqual(run.call_args.args[0],["udisksctl","mount","--block-device","/dev/sdb1","--options","ro","--no-user-interaction"])
        with patch.object(usb_import.sys,"platform","linux"),patch.object(usb_import,"discover_mounts",return_value=[unmounted]),patch.object(usb_import.subprocess,"run") as run:
            with self.assertRaises(ValueError):
                mount_usb("/dev/sda1")
            run.assert_not_called()

    def test_mount_discovery_filters_system_drives(self):
        import usb_import
        result={"blockdevices":[{"name":"sda","tran":"sata","rm":False,"mountpoints":[str(self.output)]},
            {"name":"sdb","tran":"usb","rm":False,"children":[{"name":"sdb1","label":"SONY","uuid":"123","mountpoints":[str(self.source)]}]}]}
        with patch.object(usb_import.sys,"platform","linux"),patch.object(usb_import.subprocess,"run") as run:
            run.return_value.stdout=json.dumps(result)
            devices=discover_mounts()
        self.assertTrue(any(d["path"]==str(self.source) for d in devices))
        self.assertFalse(any(d["path"]==str(self.output) for d in devices))

if __name__=="__main__":
    unittest.main()
