"""Library previews, cloud media operations and transfer receipts."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import uuid

from usb_import import album_parts

preview_slots = threading.BoundedSemaphore(2)


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS receipts (
            id INTEGER PRIMARY KEY, source TEXT, name TEXT, remote TEXT, dest TEXT,
            bytes INTEGER, status TEXT, detail TEXT, updated REAL);
        CREATE INDEX IF NOT EXISTS receipt_source ON receipts(source,status);
        CREATE TABLE IF NOT EXISTS media_index (
            path TEXT PRIMARY KEY, stamp TEXT, data TEXT);
        CREATE TABLE IF NOT EXISTS annotations (
            path TEXT PRIMARY KEY, rating INTEGER, favorite INTEGER, note TEXT);
    """)


def receipt(flow, key, photo, remote, dest, status, detail):
    with flow.db() as db:
        db.execute("INSERT INTO receipts VALUES(NULL,?,?,?,?,?,?,?,?)",
                   (key, photo["name"], remote, dest, photo["size"], status, detail, time.time()))


def annotate(state, body):
    path = state.library_path(body["key"]).relative_to(state.output).as_posix()
    rating, favorite, note = body["rating"], body["favorite"], body["note"]
    if type(rating) is not int or not 0 <= rating <= 5 or type(favorite) is not bool or not isinstance(note,str) or len(note)>2000:
        raise ValueError("Invalid rating or note.")
    with state.workflow.db() as db:
        db.execute("INSERT OR REPLACE INTO annotations VALUES(?,?,?,?)",(path,rating,favorite,note))
    return {"rating":rating,"favorite":favorite,"note":note}


def preview(path, kind, raw):
    from PIL import Image, ImageOps
    with preview_slots:
        if raw:
            import rawpy
            with rawpy.imread(str(path)) as frame:
                image=Image.fromarray(frame.postprocess(half_size=kind=="thumb",use_camera_wb=True))
        elif path.suffix.lower() in (".mp4",".mov",".mts",".m2ts",".avi",".mkv"):
            result=subprocess.run(["ffmpeg","-v","error","-nostdin","-protocol_whitelist","file,pipe",
                                   "-i",str(path),"-frames:v","1","-vf","scale=480:-2",
                                   "-f","image2pipe","-vcodec","mjpeg","pipe:1"],
                                  capture_output=True,check=True,timeout=20)
            if not result.stdout:
                raise ValueError("No video frame")
            return result.stdout
        else:
            with Image.open(path) as original:
                original.draft("RGB",(960,960))
                image=ImageOps.exif_transpose(original)
        if kind=="thumb":
            image.thumbnail((480,480))
        out=io.BytesIO()
        image.convert("RGB").save(out,format="JPEG",quality=85 if kind=="thumb" else 94)
        return out.getvalue()


def cloud_action(flow, body, extensions):
    """Only operate on one existing, unambiguous media file per request."""
    remote, folder, name = body["remote"], body["path"], body["name"]
    action=body["action"]
    if len(album_parts(name))!=1 or name!=name.strip() or Path(name).suffix.lower() not in extensions:
        raise ValueError("Choose a supported media file.")
    with flow.lock:
        root=flow.cloud_location(remote,folder)
        matches=[e for e in flow.cloud_list(remote,folder)["entries"] if e["name"]==name]
        if len(matches)!=1 or matches[0]["directory"]:
            raise ValueError("File missing or duplicate names. Refresh the folder.")
        source=root+("/" if folder else "")+name
        size=matches[0]["size"]
        if action in ("download","preview"):
            if action=="preview" and (size>32*1024*1024 or Path(name).suffix.lower() not in (".jpg",".jpeg",".png")):
                raise ValueError("Preview supports JPEG and PNG up to 32 MB. Download the original to view other formats.")
            target=flow.output/"Cloud imports"
            if action=="download":
                if target.is_symlink() or target.resolve()!=target:
                    raise ValueError("Invalid library destination.")
                target.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=target if action=="download" else None) as tmp:
                file=Path(tmp)/name
                flow.runner(["rclone","copyto",source,str(file),"--immutable","--checksum"],21600)
                if file.is_symlink() or not file.is_file() or file.stat().st_size!=size:
                    raise RuntimeError("Incomplete cloud download.")
                if action=="preview":
                    import base64
                    return {"image":"data:image/jpeg;base64,"+base64.b64encode(preview(file,"thumb",False)).decode()}
                for n in range(10000):
                    dest=target/(name if not n else f"{file.stem}-{n}{file.suffix}")
                    try:
                        os.link(file,dest)
                        return {"message":"Saved in Cloud imports/"+dest.name}
                    except FileExistsError:
                        continue
                raise RuntimeError("Too many duplicate names.")
        if action=="archive":
            new="Media Picker Archive/"+uuid.uuid4().hex+"/"+name
        elif action=="move":
            new=body["target"]
            if not album_parts(new) or new!=new.strip() or Path(new).suffix.lower()!=Path(name).suffix.lower():
                raise ValueError("Enter a destination including the original file extension.")
        else:
            raise ValueError("Unknown action.")
        dest=flow.cloud_location(remote,new)
        if source.casefold()==dest.casefold():
            raise ValueError("Choose a different destination.")
        parent,_,leaf=new.rpartition("/")
        if parent:
            flow.runner(["rclone","mkdir",remote+":"+parent],45)
        if any(e["name"].casefold()==leaf.casefold() for e in flow.cloud_list(remote,parent)["entries"]):
            raise ValueError("Destination already exists.")
        flow.runner(["rclone","moveto",source,dest,"--immutable","--ignore-existing"],21600)
        if any(e["name"]==name for e in flow.cloud_list(remote,folder)["entries"]):
            raise RuntimeError("Source still present. Refresh both folders.")
        return {"message":"Moved to "+new}


def cached_preview(state,path,kind,raw):
    # Never retain camera-only previews. Bound local thumbnails to 1,000 entries.
    if kind!="thumb" or not path.is_relative_to(state.output):
        return preview(path,kind,raw)
    st=path.stat()
    key=hashlib.sha256(str((str(path),st.st_size,st.st_mtime_ns)).encode()).hexdigest()
    with state.workflow.db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS thumbs(id INTEGER PRIMARY KEY, key TEXT UNIQUE, data BLOB)")
        row=db.execute("SELECT data FROM thumbs WHERE key=?",(key,)).fetchone()
    if row:
        return row[0]
    data=preview(path,kind,raw)
    with state.workflow.db() as db:
        db.execute("INSERT OR IGNORE INTO thumbs(key,data) VALUES(?,?)",(key,data))
        db.execute("DELETE FROM thumbs WHERE id <= (SELECT max(id)-1000 FROM thumbs)")
    return data


def details(path):
    """Read details lazily for the open preview only."""
    if path.suffix.lower() in (".mp4",".mov",".mts",".m2ts",".avi",".mkv"):
        if not shutil.which("ffprobe"):
            return {}
        result=subprocess.run(["ffprobe","-v","error","-protocol_whitelist","file,pipe",
                               "-select_streams","v:0","-show_entries","stream=width,height,codec_name:format=duration",
                               "-of","json",str(path)],capture_output=True,timeout=10,check=True)
        data=json.loads(result.stdout)
        stream=(data.get("streams") or [{}])[0]
        seconds=int(float(data.get("format",{}).get("duration") or 0))
        return {"Duration":f"{seconds//60}:{seconds%60:02d}","Codec":stream.get("codec_name"),
                "Resolution":f"{stream.get('width','?')} × {stream.get('height','?')}"}
    from PIL import Image
    with Image.open(path) as image:
        base=image.getexif()
        exif=base.get_ifd(34665) if 34665 in base else base
        result={"Resolution":f"{image.width} × {image.height}","Camera":base.get(272),"Lens":exif.get(42036),
                "ISO":exif.get(34855),"Captured":exif.get(36867)}
        for key,label,prefix,suffix in [(33437,"Aperture","f/",""),(37386,"Focal length",""," mm"),(33434,"Shutter",""," s")]:
            if exif.get(key):
                number=float(exif[key])
                value=f"1/{round(1/number)}" if key==33434 and 0<number<1 else f"{number:g}"
                result[label]=prefix+value+suffix
        return {k:str(v)[:150] for k,v in result.items() if v}
