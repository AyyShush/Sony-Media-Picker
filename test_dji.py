"""Hardware-free DJI protocol integration tests."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.parse import urlsplit
from dji_wireless import DjiCamera
from dji_bridge import protect_handler

RAW = b"original DJI bytes" * 200000
ADDRESS = "AA:BB:CC:DD:EE:FF"
ROW = {"name":"DJI_001.MP4","path":"/DCIM/DJI_001.MP4","thumb":"/DCIM/DJI_001.THM","storage":0,
       "size":len(RAW),"date":"2026-12-24T10:00:00"}

class Mock(BaseHTTPRequestHandler):
    def do_GET(self):
        path=urlsplit(self.path).path
        if path=="/api/cameras":
            value={"known":[{"address":ADDRESS,"name":"Osmo Action 4","seen":True}],"nearby":[],
                   "link":"on","target":ADDRESS}
        elif path=="/api/media":
            value={"state":"idle","updated":self.server.updated,"files":[ROW],"stores":{"sd":"ok"}}
        elif path=="/api/media/file":
            self.send_response(200)
            self.send_header("Content-Length",str(len(RAW)))
            self.end_headers()
            try:self.wfile.write(RAW if not self.server.truncate else RAW[:100])
            except OSError:pass
            return
        elif path=="/api/media/thumb":
            value=None
            self.send_response(200);self.end_headers();self.wfile.write(b"\xff\xd8test");return
        else:
            self.send_error(404);return
        self.send_response(200);self.end_headers();self.wfile.write(json.dumps(value).encode())

    def do_POST(self):
        if self.path=="/api/media/refresh":self.server.updated+=1
        self.send_response(200);self.end_headers();self.wfile.write(b'{"ok":true}')

class TestDji(unittest.TestCase):
    def setUp(self):
        self.camera=DjiCamera()
        self.server=ThreadingHTTPServer(("127.0.0.1",0),protect_handler(Mock,self.camera.token))
        self.server.updated=1;self.server.truncate=False
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.camera.port=self.server.server_port
        self.camera.start=lambda:None

    def tearDown(self):
        self.camera.close();self.server.shutdown();self.server.server_close()

    def test_discovery_catalogue_thumbnail_and_original(self):
        self.assertEqual(self.camera.discover(0)[0]["address"],ADDRESS)
        progress=[]
        self.assertEqual(self.camera.connect(ADDRESS,progress.append,threading.Event()),"")
        p=self.camera.photos[0]
        self.assertEqual(p["media"],"video");self.assertTrue(p["thumb_available"])
        self.assertEqual(self.camera.preview(p,"thumb"),b"\xff\xd8test")
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); updates=[]
            for filename in ("DJI_001.MP4","DJI_001-1.MP4"):
                name=self.camera.download(p,root,lambda *a:updates.append(a),threading.Event())
                self.assertEqual(name,filename);self.assertEqual((root/name).read_bytes(),RAW)
            self.assertEqual(updates[-1][0],len(RAW));self.assertEqual(updates[-1][1],len(RAW))
            self.assertFalse(list(root.glob(".dji-transfer-*")))

    def test_cancel_truncated_and_no_overwrite(self):
        p=self.camera.manifest([ROW],ADDRESS)[0]
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            cancel=threading.Event()
            def progress(count,*args):
                if count:cancel.set()
            with self.assertRaises(InterruptedError):
                self.camera.download(p,root,progress,cancel)
            self.assertFalse(list(root.iterdir()))
            self.server.truncate=True
            with self.assertRaises(Exception):
                self.camera.download(p,root,lambda *a:None,threading.Event())
            self.assertFalse(list(root.iterdir()))

    def test_network_recovery(self):
        from sony_gallery import Workflow
        from test_workflow import Runner, CAM, HOME
        with tempfile.TemporaryDirectory() as folder:
            runner=Runner()
            flow=Workflow(Path(folder),runner)
            flow.configure({"camera_uuid":CAM,"internet_uuid":HOME})
            flow.prepare(dji=True)
            self.assertEqual(runner.active,HOME)
            self.assertEqual(runner.vpn,"disconnected")
            self.assertTrue(flow.get("recovery")["dji"])
            self.assertFalse(flow.can_upload()[0])
            with self.assertRaises(RuntimeError):
                flow.prepare()
            flow.restore()
            self.assertEqual(runner.vpn,"connected")
            self.assertIsNone(flow.get("recovery"))
            result=flow.mode_setups("save-and-apply","dji",{"ui":{"mode":"dji"},"remote_folder":"DJI"})
            self.assertEqual(result["settings"]["ui"]["mode"],"dji")

    def test_api_restriction_and_unsafe_manifest(self):
        with self.assertRaises(HTTPError) as failure:
            self.camera.request("/api/media/delete",{})
        self.assertEqual(failure.exception.code,403)
        self.camera.token="bad"
        with self.assertRaises(HTTPError) as failure:
            self.camera.request("/api/cameras")
        self.assertEqual(failure.exception.code,403)
        self.assertEqual(self.camera.manifest([{**ROW,"name":"../bad.mp4"}, ROW,ROW],ADDRESS).__len__(),1)

if __name__=="__main__":
    unittest.main()
