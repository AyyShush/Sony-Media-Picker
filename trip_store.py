"""Portable, append-only trip metadata. No media, credentials or local paths are synced."""
import hashlib
import json
import re
import tempfile
import time
import uuid
from datetime import date
from pathlib import Path
from threading import RLock
from usb_import import album_parts

LIMIT = 256 * 1024
ID = re.compile(r"^[0-9a-f]{32}$")
REV = re.compile(r"^[0-9a-f]{64}$")
FILE = re.compile(r"^([0-9a-f]{32})-([0-9a-f]{64})\.json$")


def clean(value, limit, required=False):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise ValueError("Invalid or overly long trip text.")
    if required and not value.strip():
        raise ValueError("Enter a name or note first.")
    return value.strip()


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")


def trip_data(data):
    if not isinstance(data, dict):
        raise ValueError("Invalid trip data.")
    result = {key: clean(data.get(key, ""), limit, key == "name") for key, limit in
              (("name", 120), ("start", 10), ("end", 10), ("location", 300), ("tags", 300),
               ("description", 4000), ("album", 180), ("cloud_parent", 180))}
    for key in ("start", "end"):
        if result[key]:
            result[key] = date.fromisoformat(result[key]).isoformat()
    if result["start"] and result["end"] and result["start"] > result["end"]:
        raise ValueError("Trip end must be after its start.")
    for k in ("album", "cloud_parent"):
        v = result[k]
        if v and (any(p in ("", ".", "..") for p in v.split("/")) or re.search(r"[\\:\x00-\x1f]", v)):
            raise ValueError("Use a relative folder path.")
    if result["album"]:
        result["album"]="/".join(album_parts(result["album"]))
    notes = data.get("notes", [])
    if not isinstance(notes, list) or len(notes) > 200:
        raise ValueError("Maximum 200 notes per trip.")
    result["notes"] = []
    for note in notes:
        if not isinstance(note, dict) or note.get("kind") not in ("trip", "folder", "file", "upload"):
            raise ValueError("Invalid trip note.")
        result["notes"].append({"id":clean(note.get("id",""), 32, True), "kind":note["kind"],
                                "target":clean(note.get("target",""), 300), "text":clean(note.get("text",""), 2000, True)})
    batches = data.get("batches", [])
    if not isinstance(batches,list) or len(batches)>200:
        raise ValueError("Maximum 200 recorded batches per trip.")
    result["batches"] = []
    for batch in batches:
        if not isinstance(batch,dict) or batch.get("mode") not in ("usb","smartphone","airmtp","inbox","dji") or batch.get("destination") not in ("local","drive","later","direct"):
            raise ValueError("Invalid import record.")
        b = {k:clean(batch.get(k,""),n) for k,n in (("id",32),("date",40),("mode",20),("destination",20),("album",180),("cloud_parent",180),("note",1000))}
        for k in ("selected","completed","bytes","failed"):
            v=batch.get(k)
            if type(v) is not int or not 0<=v<=10**15:
                raise ValueError("Invalid import counts.")
            b[k]=v
        result["batches"].append(b)
    return result


def validate(doc):
    if not isinstance(doc,dict) or doc.get("schema")!=1 or not ID.fullmatch(str(doc.get("trip_id",""))):
        raise ValueError("Unknown trip metadata format.")
    parents=doc.get("parents")
    if not isinstance(parents,list) or len(parents)>100 or any(not isinstance(p,str) or not REV.fullmatch(p) for p in parents) or len(set(parents))!=len(parents):
        raise ValueError("Invalid revision ancestry.")
    if type(doc.get("updated")) is not int or not 0<=doc["updated"]<=10**13:
        raise ValueError("Invalid revision date.")
    normal={"schema":1,"trip_id":doc["trip_id"],"parents":sorted(parents),
            "updated":doc["updated"],"data":trip_data(doc.get("data"))}
    digest=hashlib.sha256(canonical(normal)).hexdigest()
    if doc.get("revision")!=digest or len(canonical(normal))>LIMIT:
        raise ValueError("Trip revision is damaged or too large.")
    return {**normal,"revision":digest}


class Trips:
    def __init__(self, flow):
        self.flow=flow
        self.lock=RLock()
        with flow.db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS trip_revisions(revision TEXT PRIMARY KEY,trip_id TEXT NOT NULL,document TEXT NOT NULL)")

    def get_docs(self):
        with self.flow.db() as db:
            return {r["revision"]:json.loads(r["document"]) for r in db.execute("SELECT revision,document FROM trip_revisions")}

    def insert(self, docs):
        with self.flow.db() as db:
            for doc in docs:
                doc=validate(doc)
                db.execute("INSERT OR IGNORE INTO trip_revisions VALUES(?,?,?)",
                           (doc["revision"],doc["trip_id"],canonical(doc).decode("ascii")))

    @staticmethod
    def heads(docs, trip_id):
        matches={key:d for key,d in docs.items() if d["trip_id"]==trip_id}
        parents={p for d in matches.values() for p in d["parents"]}
        return sorted((d for key,d in matches.items() if key not in parents),
                      key=lambda d:(d["updated"],d["revision"]),reverse=True)

    def list(self):
        docs=self.get_docs()
        return {"trips":[{"id":tid,"versions":self.heads(docs,tid)} for tid in sorted({d["trip_id"] for d in docs.values()})],
                "sync":self.flow.get("trip_sync_location",{"folder":"Camera Library/Trip metadata","remote":""})}

    def save(self, trip_id, base, values, resolve=False):
        with self.lock:
            docs=self.get_docs()
            if not trip_id:
                trip_id=uuid.uuid4().hex
                if base or resolve:
                    raise ValueError("Invalid new trip.")
                heads=[]
            else:
                heads=self.heads(docs,trip_id)
                if not heads or base not in {h["revision"] for h in heads}:
                    raise ValueError("Trip changed. Refresh and review its newest version.")
                if len(heads)>1 and not resolve:
                    raise ValueError("Conflicting trip versions. Review and explicitly choose a version first.")
            normal={"schema":1,"trip_id":trip_id,"parents":sorted(h["revision"] for h in heads),
                    "updated":int(time.time()*1000),"data":trip_data(values)}
            doc={**normal,"revision":hashlib.sha256(canonical(normal)).hexdigest()}
            self.insert([doc])
            return {"trip":doc,**self.list()}

    def batch(self, trip_id, base, values):
        with self.lock:
            heads=self.heads(self.get_docs(),trip_id)
            if len(heads)!=1 or heads[0]["revision"]!=base:
                raise ValueError("Trip changed; import files were not deleted. Refresh before recording a batch.")
            data=heads[0]["data"].copy()
            batch={**values,"id":uuid.uuid4().hex,"date":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())}
            data["batches"]=[*data["batches"],batch]
            return self.save(trip_id,base,data)

    def sync(self,remote,folder,push=True):
        if type(push) is not bool:
            raise ValueError("Invalid sync mode.")
        with self.lock, self.flow.lock:
            root=self.flow.cloud_location(remote,folder)
            if not folder:
                raise ValueError("Choose a dedicated trip metadata folder.")
            runner=self.flow.runner
            if push:
                runner(["rclone","mkdir",root],45)
            entries=json.loads(runner(["rclone","lsjson",root,"--files-only","--no-mimetype","--hash"],60))
            if not isinstance(entries,list) or len(entries)>10000:
                raise RuntimeError("Invalid or overly large trip metadata directory.")
            known=self.get_docs(); remote_ids=set(); incoming=[]
            for entry in entries:
                if not isinstance(entry,dict):continue
                name=entry.get("Name","")
                match=FILE.fullmatch(name) if isinstance(name,str) else None
                if not match:continue
                tid,revision=match.groups()
                if revision in remote_ids:
                    raise RuntimeError("Duplicate remote revision names. Review the Drive folder before syncing.")
                remote_ids.add(revision)
                size=entry.get("Size")
                if type(size) is not int or not 0<size<=LIMIT+1024:
                    raise RuntimeError("Unexpected trip metadata size: "+name)
                if revision in known:
                    if known[revision]["trip_id"]!=tid:
                        raise RuntimeError("Trip metadata identifier mismatch.")
                    md5=next((str(v).lower() for k,v in (entry.get("Hashes") or {}).items() if k.lower()=="md5"),"")
                    if md5 and md5==hashlib.md5(canonical(known[revision]),usedforsecurity=False).hexdigest():
                        continue
                raw=runner(["rclone","cat",root+"/"+name,"--count",str(LIMIT+1024)],60)
                doc=validate(json.loads(raw))
                if doc["revision"]!=revision or doc["trip_id"]!=tid:
                    raise RuntimeError("Trip metadata filename mismatch.")
                if revision not in known:incoming.append(doc)
            self.insert(incoming)
            all_docs=self.get_docs()
            # An append-only history preserves simultaneous edits. A separate head
            # is visible on either computer until the user explicitly resolves it.
            sent=0
            if push:
                with tempfile.TemporaryDirectory() as tmp:
                    for revision,doc in all_docs.items():
                        if revision in remote_ids:continue
                        name=doc["trip_id"]+"-"+revision+".json"
                        local=Path(tmp)/name
                        local.write_bytes(canonical(doc))
                        dest=root+"/"+name
                        runner(["rclone","copyto",str(local),dest,"--immutable","--checksum"],90)
                        received=validate(json.loads(runner(["rclone","cat",dest,"--count",str(LIMIT+1024)],60)))
                        if received!=doc:
                            raise RuntimeError("Metadata verification failed.")
                        sent+=1
            self.flow.put("trip_sync_location",{"remote":remote,"folder":folder})
            return {"downloaded":len(incoming),"uploaded":sent,**self.list()}
