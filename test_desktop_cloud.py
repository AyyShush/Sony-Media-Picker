"""Test native window lifecycle and cloud folder navigation without real hardware/account."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
import urllib.request

import sony_gallery as app
from desktop_window import can_close, focus_existing, open_window, choose_folder
from test_workflow import Runner
from usb_import import UsbCamera


class CloudRunner(Runner):
    def __init__(self):
        super().__init__()
        self.folders={"", "Travel"}

    def __call__(self,args,timeout=15):
        if args[:2]==["rclone","lsjson"] and "--no-mimetype" in args:
            self.log.append(args.copy())
            path=args[2].split(":",1)[1]
            if path not in self.folders:
                raise RuntimeError("Folder not found")
            rows=[{"Name":x.rpartition("/")[2],"IsDir":True,"Size":-1}
                  for x in self.folders if x and x.rpartition("/")[0]==path]
            rows.append({"Name":"photo.JPG","IsDir":False,"Size":123,"ModTime":"2026-12-24T10:00:00Z"})
            return json.dumps(rows)
        if args[:2]==["rclone","mkdir"]:
            self.log.append(args.copy())
            self.folders.add(args[2].split(":",1)[1])
            return ""
        return super().__call__(args,timeout)


class DesktopCloudTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name).resolve()
        self.state=app.State(self.root/"library","",0)
        self.runner=CloudRunner()
        self.state._workflow=app.Workflow(self.state.output,self.runner)

    def tearDown(self):
        self.tmp.cleanup()

    def test_cloud_folder_navigation_and_creation(self):
        flow=self.state.workflow
        root=flow.cloud_list("gdrive")
        self.assertEqual(root["entries"][0]["path"],"Travel")
        self.assertEqual(root["entries"][1]["size"],123)
        self.assertEqual(flow.cloud_mkdir("gdrive","Travel","Action 4")["path"],"Travel/Action 4")
        self.assertEqual(flow.cloud_list("gdrive","Travel")["entries"][0]["name"],"Action 4")
        for bad in ("../escape","/foo","a:b","a\\b"):
            with self.assertRaises(ValueError):
                flow.cloud_mkdir("gdrive","Travel",bad)
        with self.assertRaises(ValueError):
            flow.cloud_list("unknown")
        flow.prepare()
        with self.assertRaises(RuntimeError):
            flow.cloud_list("gdrive")
        flow.restore()
        self.assertFalse(any(x[:2] in (["rclone","delete"],["rclone","purge"]) for x in self.runner.log))

    def test_authenticated_desktop_focus_and_folder_picker(self):
        window=MagicMock()
        self.state.desktop_window=window
        server=app.ThreadingHTTPServer(("127.0.0.1",0),app.Handler)
        server.state=self.state;server.prefix="/test/"
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        url=f"http://127.0.0.1:{server.server_port}/test/"
        try:
            self.assertTrue(focus_existing(url,app.OPENER))
            window.show.assert_called_once()
            window.restore.assert_called_once()
            self.state.desktop_window=None
            self.assertFalse(focus_existing(url,app.OPENER))
            with self.assertRaises(urllib.error.HTTPError):
                app.OPENER.open(urllib.request.Request(url+"desktop-focus",data=b"{}"))
        finally:
            server.shutdown();server.server_close()
        webview=MagicMock()
        webview.FOLDER_DIALOG=1
        window.create_file_dialog.return_value=(str(self.root),)
        with patch("desktop_window.require_webview",return_value=webview):
            self.assertEqual(choose_folder(window),str(self.root))

    def test_desktop_lifecycle_guards_transfers(self):
        self.assertTrue(can_close(self.state))
        self.state.lock.acquire()
        try:
            self.assertFalse(can_close(self.state))
        finally:
            self.state.lock.release()
        self.state.workflow.import_activity={"active":True}
        self.assertFalse(can_close(self.state))
        self.state.workflow.import_activity={}
        webview=MagicMock()
        window=webview.create_window.return_value
        open_window("http://127.0.0.1:1234/test/",webview,self.state)
        webview.start.assert_called_once()
        self.assertIsNone(self.state.desktop_window)

    def test_identical_usb_file_is_reused_only_if_equal(self):
        source=self.root/"camera";source.mkdir()
        original=source/"DSC001.ARW";original.write_bytes(b"RAW original")
        camera=UsbCamera(str(source),self.state.output,app.USB_MEDIA_TYPES)
        camera.catalogue(threading.Event(),lambda n:None)
        self.state.camera=camera
        first=self.state.save(0,False,False,"Album",False,True)
        self.assertFalse(first["reused"])
        second=self.state.save(0,False,False,"Album",False,True)
        self.assertTrue(second["reused"])
        self.assertEqual(first["saved"],second["saved"])
        dest=self.state.output/first["saved"]
        dest.write_bytes(b"RAW different"[:len(b"RAW original")])
        third=self.state.save(0,False,False,"Album",False,True)
        self.assertFalse(third["reused"])
        self.assertNotEqual(first["saved"],third["saved"])
        self.assertEqual((self.state.output/third["saved"]).read_bytes(),original.read_bytes())

if __name__=="__main__":
    unittest.main()
