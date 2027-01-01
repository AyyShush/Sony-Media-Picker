import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import media_tools
import sony_gallery as app
from test_workflow import Runner, HOME


class TestMedia(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name).resolve()
        self.src=root/"camera"
        self.src.mkdir()
        self.photo=self.src/"a.ARW"
        self.photo.write_bytes(b"original")
        self.runner=Runner()
        self.state=app.State(root/"gallery","",0)
        self.flow=self.state._workflow=app.Workflow(self.state.output,self.runner)
        self.flow.configure(dict(remote="gdrive",remote_folder="Trip",internet_uuid=HOME))

    def test_receipt_after_rescan(self):
        with patch("sony_gallery.discover_mounts",return_value=[]):
            self.state.usb_connect(str(self.src),{})
            self.state.save(0,direct=True)
            data=self.state.usb_connect(str(self.src),{})
        self.assertEqual(data["photos"][0]["import_status"],"cloud")
        self.assertEqual(self.flow.summary()["receipts"][0]["status"],"verified")
        self.assertFalse((self.state.output/"a.ARW").exists())

    def test_annotations_and_index(self):
        p=self.state.output/"a.JPG"
        p.write_bytes(b"mock")
        key=self.state.library()["files"][0]["key"]
        media_tools.annotate(self.state,dict(key=key,rating=4,favorite=True,note="test"))
        self.assertEqual(self.state.library()["files"][0]["rating"],4)
        p.unlink()
        self.assertFalse(self.state.library()["files"])
        with self.flow.db() as db:
            self.assertEqual(db.execute("select count(*) from media_index").fetchone()[0],0)

    def test_download_move_and_archive(self):
        files={"gdrive:Trip/a.ARW":b"original","gdrive:Trip/taken.ARW":b"existing"}
        def runner(args,timeout=15):
            if args[1]=="mkdir":return ""
            if args[1]=="lsjson":
                prefix=args[2]+"/"
                return json.dumps([dict(Name=k[len(prefix):],Size=len(v),IsDir=False) for k,v in files.items() if k.startswith(prefix)])
            if args[1]=="copyto":
                Path(args[3]).write_bytes(files[args[2]])
                return ""
            if args[1]=="moveto":
                self.assertIn("--immutable",args)
                files[args[3]]=files.pop(args[2])
                return ""
            return self.runner(args,timeout)
        self.flow.runner=runner
        def action(a,name="a.ARW",target=""):
            return media_tools.cloud_action(self.flow,dict(remote="gdrive",path="Trip",name=name,action=a,target=target),app.MEDIA_EXTENSIONS)
        action("download");action("download")
        self.assertEqual((self.state.output/"Cloud imports"/"a-1.ARW").read_bytes(),b"original")
        with self.assertRaises(ValueError):action("move",target="Trip/taken.ARW")
        with self.assertRaises(ValueError):action("move",target="../outside.ARW")
        action("move",target="Trip/renamed.ARW")
        action("archive","renamed.ARW")
        self.assertTrue(any(k.startswith("gdrive:Media Picker Archive/") for k in files))
        self.assertEqual(files["gdrive:Trip/taken.ARW"],b"existing")


if __name__=="__main__":
    unittest.main()
