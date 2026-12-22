from pathlib import Path
import tempfile, json, hashlib
import sony_gallery as app

CAM='11111111-1111-1111-1111-111111111111'
HOME='22222222-2222-2222-2222-222222222222'
class Runner:
    def __init__(self):
        self.active=HOME;self.vpn='connected';self.log=[];self.fail_switch=False;self.fail_vpn=False;self.cloud={};self.bad_md5=False
    def __call__(self,args,timeout=15):
        self.log.append(args.copy())
        if args[0]=='nmcli':
            if 'up' in args:
                uid=args[-1]
                if self.fail_switch and uid==CAM: raise RuntimeError('simulated Wi-Fi failure')
                self.active=uid;return ''
            rows=[(CAM,'DIRECT-A6000'),(HOME,'Home WiFi')]
            if '--active' in args:rows=[x for x in rows if x[0]==self.active]
            return '\n'.join(f'{uid}:802-11-wireless:wlp1s0:{name}' for uid,name in rows)
        if args[:2]==['nordvpn','status']:
            return f'Status: {self.vpn.capitalize()}\nHostname: uk123.nordvpn.com'
        if args[:2]==['nordvpn','disconnect']:self.vpn='disconnected';return ''
        if args[:2]==['nordvpn','connect']:
            if self.fail_vpn: raise RuntimeError('simulated VPN restore failure')
            self.vpn='connected';return ''
        if args[:2]==['rclone','listremotes']:return 'gdrive:'
        if args[:2]==['rclone','copyto']:
            assert '--immutable' in args and '--checksum' in args
            path=Path(args[2]);dest=args[3];data=path.read_bytes()
            if dest in self.cloud and self.cloud[dest]!=data: raise RuntimeError('immutable conflict')
            self.cloud[dest]=data;return ''
        if args[:2]==['rclone','lsjson']:
            data=self.cloud[args[2]];return json.dumps({'Size':len(data),'IsDir':False,'Hashes':{'MD5':'bad' if self.bad_md5 else hashlib.md5(data).hexdigest()}})
        raise AssertionError(args)
with tempfile.TemporaryDirectory() as tmp:
    out=Path(tmp);r=Runner();wf=app.Workflow(out,r)
    cfg=wf.configure(dict(camera_uuid=CAM,internet_uuid=HOME,remote='gdrive',remote_folder='Sony/Trip',queue_uploads=True,auto_upload=True))
    assert wf.system_status()['remotes']==['gdrive']
    wf.prepare()
    assert r.active==CAM and r.vpn=='disconnected' and wf.get('recovery')['vpn_was_connected']
    p=out/'test.jpg';p.write_bytes(b'first JPEG')
    assert wf.enqueue('test.jpg')
    assert not wf.enqueue('test.jpg')
    assert not wf.process_one() and not r.cloud
    # Refresh must preserve original recovery point.
    wf.prepare();assert wf.get('recovery')['internet_uuid']==HOME
    wf.restore()
    assert r.active==HOME and r.vpn=='connected' and not wf.get('recovery')
    assert wf.process_one()
    assert wf.summary()['counts']=={'uploaded':1}
    assert wf.summary()['jobs'][0]['verification']=='MD5 verified'
    # Changed local file after enqueue does not upload.
    (out/'other.jpg').write_bytes(b'one')
    wf.enqueue('other.jpg');(out/'other.jpg').write_bytes(b'two')
    assert wf.process_one() and wf.summary()['counts']['failed']==1
    # VPN restore failure leaves recovery persisted; no upload.
    wf.prepare();r.fail_vpn=True
    try:wf.restore()
    except RuntimeError:pass
    else:raise AssertionError('restore should fail')
    assert wf.get('recovery') and not wf.can_upload()[0]
    r.fail_vpn=False;wf.restore();assert not wf.get('recovery')
    # Network failure rolls back to original connection and VPN.
    r.fail_switch=True
    try:wf.prepare()
    except RuntimeError:pass
    else:raise AssertionError('switch should fail')
    assert r.active==HOME and r.vpn=='connected' and not wf.get('recovery')
    # New object with cloud conflict is immutable.
    r.fail_switch=False
    (out/'conflict.jpg').write_bytes(b'our photo');wf.enqueue('conflict.jpg')
    r.cloud['gdrive:Sony/Trip/conflict.jpg']=b'different cloud photo'
    assert wf.process_one() and r.cloud['gdrive:Sony/Trip/conflict.jpg']==b'different cloud photo'
    assert wf.summary()['counts']['failed']==2
    # Narrow scope and persisted data.
    try:wf.enqueue('../outside.jpg')
    except ValueError:pass
    else:raise AssertionError('path traversal')
    try:wf.configure({'remote_folder':'../bad'})
    except ValueError:pass
    else:raise AssertionError('remote folder traversal')
    wf2=app.Workflow(out,r);assert wf2.summary()['counts']==wf.summary()['counts']
    assert wf2.settings()['remote']=='gdrive'
print('PASS: saved profiles, VPN pause and restore, persistent recovery, rollback, queue persistence, dedupe, no camera-network uploads, MD5 verification, local change and cloud conflict protection.')
