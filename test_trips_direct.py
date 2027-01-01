"""Offline trip revision sync across PCs and USB cloud-only original verification."""
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest

import sony_gallery as app
from test_workflow import Runner, HOME
from usb_import import UsbCamera


class MetadataRunner(Runner):
    def __init__(self):
        super().__init__()
        self.folders=set()
    def __call__(self,args,timeout=15):
        if args[:2]==["rclone","mkdir"]:
            self.folders.add(args[2]);self.log.append(args.copy());return ""
        if args[:2]==["rclone","lsjson"] and "--files-only" in args:
            self.log.append(args.copy())
            if args[2] not in self.folders:raise RuntimeError("Missing metadata folder")
            prefix=args[2]+"/"
            return json.dumps([{"Name":k[len(prefix):],"Size":len(v),"Hashes":{"MD5":hashlib.md5(v).hexdigest()}}
                               for k,v in self.cloud.items() if k.startswith(prefix) and "/" not in k[len(prefix):]])
        if args[:2]==["rclone","cat"]:
            self.log.append(args.copy());return self.cloud[args[2]].decode("ascii")
        return super().__call__(args,timeout)


class TripsDirectTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name).resolve()
        self.runner=MetadataRunner()
        self.a=app.Workflow(self.root/"computerA",self.runner)
        self.b=app.Workflow(self.root/"computerB",self.runner)
        for flow in (self.a,self.b):
            flow.configure({"remote":"gdrive","remote_folder":"Camera Library","internet_uuid":HOME})
    def tearDown(self):
        self.tmp.cleanup()
    def sync(self,flow,push=True):
        return flow.trips.sync("gdrive","Shared Trip Metadata",push)
    def test_cross_pc_metadata_and_concurrent_edits(self):
        doc=self.a.trips.save("","",{"name":"Venezuela","album":"Venezuela/Caracas","cloud_parent":"Camera Library",
                                    "notes":[{"id":"note1","kind":"folder","target":"Caracas","text":"Family holiday 🏝"}]})["trip"]
        first=self.sync(self.a)
        self.assertEqual(first["uploaded"],1)
        self.assertEqual(self.sync(self.b,False)["downloaded"],1)
        self.assertEqual(self.b.trips.list()["trips"][0]["versions"][0],doc)
        aa=self.a.trips.save(doc["trip_id"],doc["revision"],{**doc["data"],"description":"Computer A notes"})["trip"]
        bb=self.b.trips.save(doc["trip_id"],doc["revision"],{**doc["data"],"description":"Computer B notes"})["trip"]
        self.sync(self.a);self.sync(self.b);both=self.sync(self.a)["trips"][0]["versions"]
        self.assertEqual({d["revision"] for d in both},{aa["revision"],bb["revision"]})
        with self.assertRaises(ValueError):
            self.a.trips.save(doc["trip_id"],aa["revision"],aa["data"])
        merged=self.a.trips.save(doc["trip_id"],aa["revision"],aa["data"],True)["trip"]
        self.assertEqual(set(merged["parents"]),{aa["revision"],bb["revision"]})
        self.sync(self.a);self.sync(self.b,False)
        self.assertEqual(self.b.trips.list()["trips"][0]["versions"],[merged])
        self.assertEqual(len(self.runner.cloud),4)
        self.assertFalse(any(v for k,v in self.runner.cloud.items() if str(self.root).encode() in v))
    def test_batch_and_bad_metadata(self):
        doc=self.a.trips.save("","",{"name":"Trip"})["trip"]
        saved=self.a.trips.batch(doc["trip_id"],doc["revision"],{"mode":"usb","destination":"direct","selected":3,"completed":2,"failed":1,
                             "bytes":1234,"album":"Trip","cloud_parent":"Camera Library","note":"Originals"})["trip"]
        self.assertEqual(saved["data"]["batches"][0]["completed"],2)
        self.sync(self.a)
        key=next(iter(self.runner.cloud))
        self.runner.cloud[key]=b'{"bad":true}'
        with self.assertRaises(ValueError):self.sync(self.a)
        with self.assertRaises(ValueError):self.a.trips.save("","",{"name":"Bad","album":"../bad"})
    def test_cloud_only_originals(self):
        src=self.root/"camera";src.mkdir();dcim=src/"DCIM";dcim.mkdir()
        raw=dcim/"DSC0001.ARW";raw.write_bytes(b"original raw bytes")
        state=app.State(self.a.output,"",0);state._workflow=self.a
        camera=UsbCamera(str(src),self.a.output,app.USB_MEDIA_TYPES)
        camera.catalogue(threading.Event(),lambda n:None);state.camera=camera
        d=state.save(0,False,False,"Venezuela",True,True,True)
        dest="gdrive:Camera Library/Venezuela/DCIM/DSC0001.ARW"
        self.assertEqual(self.runner.cloud[dest],raw.read_bytes())
        self.assertEqual(d["verification"],"MD5 verified")
        self.assertFalse(list(self.a.output.rglob("*.ARW")))
        self.assertEqual(self.a.summary()["total"],0)
        state.save(0,False,False,"Venezuela",True,True,True)
        self.runner.cloud[dest]=b"different bytes"
        with self.assertRaises(RuntimeError):state.save(0,False,False,"Venezuela",True,True,True)
        self.assertEqual(self.runner.cloud[dest],b"different bytes")
        self.assertEqual(raw.read_bytes(),b"original raw bytes")
        self.a.camera_active=True
        with self.assertRaises(RuntimeError):state.save(0,False,False,"New",True,True,True)
        self.a.camera_active=False
        with self.assertRaises(ValueError):state.save(0,False,True,"Trip",True,True,True)
        # A cloud upload must never create a local copy or call removal commands.
        self.assertFalse(list(self.a.output.rglob("*.ARW")))
        self.assertFalse(any(x[:2] in (["rclone","delete"],["rclone","move"],["rclone","purge"]) for x in self.runner.log))

if __name__=="__main__":
    unittest.main()
