"""Read-only import from mounted USB cameras, cards and explicitly chosen folders."""
import ctypes
import errno
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote


def discover_mounts(include_unmounted=False):
    """Only advertise mounted removable/USB devices, not arbitrary system disks."""
    rows = {}
    def add(path, label, identity="", device=""):
        try:
            root = Path(path).resolve(strict=True)
            if not root.is_dir() or root == Path.home().resolve() or (os.name != "nt" and root == Path("/")):
                return
            rows[str(root)] = {"path": str(root), "label": str(label or root.name or root), "identity": str(identity or root), "device":device}
        except (OSError, ValueError, RuntimeError):
            pass

    if sys.platform.startswith("linux"):
        try:
            result = subprocess.run(["lsblk", "--json", "-o", "NAME,PATH,TRAN,RM,TYPE,FSTYPE,LABEL,UUID,MOUNTPOINTS"],
                                    capture_output=True, text=True, timeout=6, check=True)
            def walk(node, removable=False):
                removable = removable or node.get("tran")=="usb" or str(node.get("rm")).lower() in ("1","true")
                if removable:
                    points=[p for p in (node.get("mountpoints") or []) if p]
                    device=node.get("path") or ""
                    for path in points:
                        add(path,node.get("label") or node.get("name"),node.get("uuid"),device)
                    if (include_unmounted and not points and device.startswith("/dev/") and
                            node.get("type") in ("part","disk") and not node.get("children") and
                            node.get("fstype") in ("vfat","exfat","ntfs","ext2","ext3","ext4","btrfs","xfs","msdos","udf")):
                        rows[device]={"path":"","device":device,"label":node.get("label") or node.get("name"),
                                      "identity":node.get("uuid") or device}
                for child in node.get("children") or []:
                    walk(child, removable)
            for node in json.loads(result.stdout).get("blockdevices", []):
                walk(node)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        # GNOME/KDE applications may mount MTP through a GVFS FUSE path.
        try:
            base = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{getattr(os, 'getuid', lambda: 0)()}")) / "gvfs"
            for path in base.iterdir():
                if path.name.startswith(("mtp:","gphoto2:")):
                    add(path, "Mounted camera / "+path.name, path.name)
        except OSError:
            pass
    elif os.name == "nt":
        try:
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            for i in range(26):
                drive = chr(65+i)+":\\"
                if mask & (1<<i) and ctypes.windll.kernel32.GetDriveTypeW(drive)==2:
                    add(drive, "Removable drive "+drive)
        except (OSError, AttributeError):
            pass
        try:
            command = "Get-Disk | Where-Object BusType -eq USB | Get-Partition | Where-Object DriveLetter | ForEach-Object { [string]$_.DriveLetter + ':\\' }"
            result = subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",command],
                                    capture_output=True,text=True,timeout=8,check=True)
            for line in result.stdout.splitlines():
                if re.fullmatch(r"[A-Z]:\\",line.strip(),re.I):
                    add(line.strip(),"USB drive "+line.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    elif sys.platform == "darwin":
        try:
            for path in Path("/Volumes").iterdir():
                if not path.is_symlink():
                    add(path, path.name)
        except OSError:
            pass
    return sorted(rows.values(), key=lambda x:(not bool(x["path"]),x["label"].casefold()))


def mount_usb(device):
    """Use UDisks for an explicitly selected removable filesystem, read-only."""
    if not sys.platform.startswith("linux") or not isinstance(device,str):
        raise ValueError("Open the camera drive in your file manager first.")
    row=next((r for r in discover_mounts(True) if r.get("device")==device),None)
    if not row:
        raise ValueError("USB device no longer detected; refresh connected storage.")
    if row["path"]:
        return row["path"]
    try:
        subprocess.run(["udisksctl","mount","--block-device",device,"--options","ro","--no-user-interaction"],
                       stdin=subprocess.DEVNULL,capture_output=True,timeout=25,check=True)
    except (OSError,subprocess.SubprocessError) as exc:
        raise RuntimeError("Could not mount the camera read-only. Open it in your file manager, or install udisks2 and retry.") from exc
    mounted=next((r["path"] for r in discover_mounts(True) if r.get("device")==device and r["path"]),None)
    if not mounted:
        raise RuntimeError("Mount succeeded but its folder was not detected. Open the camera in your file manager.")
    return mounted


def album_parts(value):
    """Portable, relative destination; never accept absolute or hidden paths."""
    if not isinstance(value,str) or len(value)>180:
        raise ValueError("Enter a folder name of up to 180 characters.")
    value = value.strip()
    if not value:
        return ()
    parts = value.split("/")
    for part in parts:
        if (not part or part.startswith(".") or part.endswith((" ",".")) or
                re.search(r'[\\:*?"<>|\x00-\x1f]',part) or
                re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?",part)):
            raise ValueError("Use a normal relative folder name, e.g. Venezuela/Day 1.")
    return tuple(parts)


def safe_target(root, parts):
    target = root.joinpath(*parts)
    if target.resolve()!=target or not target.is_relative_to(root):
        raise ValueError("Destination escapes the library or contains a symbolic link.")
    return target


class UsbCamera:
    def __init__(self, source, output, media_types, identity=None):
        if not isinstance(source,str) or not source.strip():
            raise ValueError("Choose a detected camera/card or enter its mounted folder.")
        self.root = Path(source).expanduser().resolve(strict=True)
        self.output = Path(output).resolve()
        if not self.root.is_dir() or self.root==Path(self.root.anchor) and os.name!="nt":
            raise ValueError("Choose a camera/card folder, not the system root.")
        if self.root.is_relative_to(self.output) or self.output.is_relative_to(self.root):
            raise ValueError("The source and the saved library must be separate folders.")
        if os.name=="nt" and self.root==Path(os.environ.get("SystemDrive","C:")+"\\").resolve():
            raise ValueError("Choose a USB drive, not the Windows system drive.")
        self.identity = identity or str(self.root)
        self.types = {ext:kind for kind, values in media_types.items() for ext in values}
        self.photos = []
        self.thumbnail_sources = {}
        self.warnings = 0

    def catalogue(self, cancel, progress):
        self.photos = []
        def error(_):
            self.warnings += 1
        seen = 0
        for directory, dirs, files in os.walk(self.root, followlinks=False, onerror=error):
            if cancel.is_set():
                raise InterruptedError("USB scan cancelled.")
            base = Path(directory)
            dirs[:] = [d for d in dirs if not d.startswith(".") and
                       not (base/d).is_symlink() and (base/d).resolve()==base/d and
                       d.casefold() not in ("system volume information","$recycle.bin","recycler")]
            for name in files:
                if cancel.is_set():
                    raise InterruptedError("USB scan cancelled.")
                ext = Path(name).suffix.lower()
                kind = self.types.get(ext)
                if not kind or name.startswith("."):
                    continue
                path=base/name
                try:
                    if path.is_symlink() or not path.is_file() or path.resolve()!=path:
                        continue
                    st=path.stat()
                    if st.st_size<=0:
                        continue
                    relative=path.relative_to(self.root).as_posix()
                    stamp=datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
                    # Read optional EXIF capture date, otherwise the original file timestamp.
                    date_source="modified"
                    if kind=="jpeg":
                        try:
                            from PIL import Image
                            with Image.open(path) as img:
                                exif=img.getexif()
                                value=exif.get(36867)
                                if not value:
                                    value=exif.get_ifd(34665).get(36867)
                                stamp=datetime.strptime(value,"%Y:%m:%d %H:%M:%S").isoformat(timespec="seconds")
                                date_source="capture"
                        except Exception:
                            pass
                    identity=quote(self.identity+"/"+relative,safe="/")
                    self.photos.append({"name":name,"relative":relative,"date":stamp,"date_source":date_source,
                                        "size":st.st_size,"mtime_ns":st.st_mtime_ns,"identity":(st.st_dev,st.st_ino),
                                        "quality":ext[1:].upper(),"media":kind,"previewable":ext in (".jpeg",".jpg",".png"),
                                        "video":ext in (".mp4",".mov"),"full":"usb://source/"+identity})
                    seen+=1
                    if seen==1 or seen%50==0:
                        progress(seen)
                except (OSError, ValueError, OverflowError, RuntimeError):
                    self.warnings+=1
        progress(seen)
        # Match camera-generated JPEG companions/THM to originals without decoding RAW.
        previews={}
        for photo in self.photos:
            ext=Path(photo["relative"]).suffix.lower()
            if ext in (".jpg",".jpeg",".thm"):
                key=str(Path(photo["relative"]).with_suffix("")).casefold()
                if key not in previews or ext in (".jpg",".jpeg"):
                    previews[key]=photo
        self.thumbnail_sources=previews
        for photo in self.photos:
            key=str(Path(photo["relative"]).with_suffix("")).casefold()
            photo["thumb_available"]=not photo["previewable"] and key in previews
        return self.photos

    def thumbnail_path(self,photo):
        if photo.get("thumb_available"):
            key=str(Path(photo["relative"]).with_suffix("")).casefold()
            return self.path(self.thumbnail_sources[key])
        return self.path(photo)

    def path(self, photo):
        path=self.root.joinpath(*photo["relative"].split("/"))
        if path.resolve()!=path or not path.is_relative_to(self.root) or not path.is_file():
            raise ValueError("USB file is no longer accessible. Reconnect the camera and refresh.")
        st=path.stat()
        if (st.st_size!=photo["size"] or st.st_mtime_ns!=photo["mtime_ns"] or
                (st.st_dev,st.st_ino)!=photo["identity"]):
            raise ValueError("USB file changed since scanning. Refresh the library.")
        return path

    def identical(self,photo,candidate,progress,cancel):
        """Reuse only a byte-for-byte identical original at the exact destination."""
        if candidate.is_symlink() or not candidate.is_file() or candidate.stat().st_size!=photo["size"]:
            return False
        source=self.path(photo)
        before=candidate.stat()
        count=0
        start=time.monotonic()
        with source.open("rb") as a,candidate.open("rb") as b:
            while True:
                if cancel.is_set():
                    raise InterruptedError("USB comparison cancelled.")
                left=a.read(1024*1024)
                right=b.read(1024*1024)
                if left!=right:
                    return False
                if not left:
                    break
                count+=len(left)
                progress(count,photo["size"],count/max(.001,time.monotonic()-start))
        self.path(photo)
        after=candidate.stat()
        return count==photo["size"] and (before.st_ino,before.st_size,before.st_mtime_ns)==(after.st_ino,after.st_size,after.st_mtime_ns)

    def download(self, photo, target, progress, cancel):
        path=self.path(photo)
        target.mkdir(parents=True,exist_ok=True)
        if shutil.disk_usage(target).free < photo["size"]:
            raise RuntimeError("Not enough free space for this original.")
        temp=None
        try:
            start=time.monotonic()
            count=0
            progress(0,photo["size"],0)
            with path.open("rb") as src, tempfile.NamedTemporaryFile(dir=target,prefix=".usb-transfer-",delete=False) as dst:
                temp=Path(dst.name)
                while True:
                    if cancel.is_set():
                        raise InterruptedError("USB transfer cancelled. Incomplete file removed.")
                    block=src.read(1024*1024)
                    if not block:
                        break
                    count+=len(block)
                    if count>photo["size"]:
                        raise RuntimeError("Source changed during copying. Refresh and retry.")
                    dst.write(block)
                    progress(count,photo["size"],count/max(.001,time.monotonic()-start))
                if count!=photo["size"]:
                    raise RuntimeError("Incomplete USB copy. Reconnect and retry.")
                dst.flush()
                os.fsync(dst.fileno())
            self.path(photo)
            if cancel.is_set():
                raise InterruptedError("USB transfer cancelled.")
            os.utime(temp,ns=(photo["mtime_ns"],photo["mtime_ns"]))
            for n in range(10000):
                name=photo["name"] if not n else f'{Path(photo["name"]).stem}-{n}{Path(photo["name"]).suffix}'
                dest=target/name
                try:
                    if os.name=="nt":
                        os.rename(temp,dest)  # Windows rename refuses existing destinations.
                    else:
                        try:
                            os.link(temp,dest)
                        except OSError as exc:
                            if not sys.platform.startswith("linux") or exc.errno not in (errno.EPERM,errno.EOPNOTSUPP,errno.EMLINK,errno.EXDEV):
                                raise
                            # FAT/exFAT may not support hard links. Linux renameat2
                            # provides atomic no-overwrite publication on supported filesystems.
                            libc=ctypes.CDLL(None,use_errno=True)
                            rename=getattr(libc,"renameat2",None)
                            if rename is None:
                                raise RuntimeError("Destination filesystem does not support safe file publication.") from exc
                            rename.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint]
                            rename.restype=ctypes.c_int
                            if rename(-100,os.fsencode(temp),-100,os.fsencode(dest),1)!=0:
                                error=ctypes.get_errno()
                                raise OSError(error,os.strerror(error),str(dest))
                    return name
                except FileExistsError:
                    continue
            raise RuntimeError("Too many duplicate names.")
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
