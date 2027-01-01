import http.server, threading, tempfile, json, urllib.request, xml.etree.ElementTree as ET
from pathlib import Path
import sony_gallery as app

jpg=b'\xff\xd8mock photo\xff\xd9'
class Mock(http.server.BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def do_POST(self):
        data=ET.fromstring(self.rfile.read(int(self.headers['Content-Length'])))
        assert self.headers['SOAPACTION'].endswith('#Browse"')
        assert app.field(data,'BrowseFlag')=='BrowseDirectChildren'
        root=app.field(data,'ObjectID')
        host=f'http://127.0.0.1:{self.server.server_port}'
        d=ET.Element('DIDL-Lite', {'xmlns:dc':'http://purl.org/dc/elements/1.1/'})
        if root=='PhotoRoot':
            c=ET.SubElement(d,'container',id='folder')
            ET.SubElement(c,'dc:title').text='Photos'
        else:
            assert root=='folder'
            item=ET.SubElement(d,'item',id='photo')
            ET.SubElement(item,'dc:title').text='DSC00001.JPG'
            ET.SubElement(item,'dc:date').text='2026-12-22'
            for path,protocol,attrs in [('thumb','JPEG_TN',{'resolution':'160x120'}),('preview','JPEG_LRG',{'resolution':'1600x1200'}),('full','JPEG_LRG',{'size':str(len(jpg)),'resolution':'6000x4000'})]:
                ET.SubElement(item,'res',{'protocolInfo':'http-get:*:image/jpeg:DLNA.ORG_PN='+protocol,**attrs}).text=f'{host}/{path}'
        ret=ET.Element('Envelope')
        ET.SubElement(ret,'Result').text=ET.tostring(d,encoding='unicode')
        ET.SubElement(ret,'NumberReturned').text='1'
        ET.SubElement(ret,'TotalMatches').text='1'
        body=ET.tostring(ret)
        self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    def do_GET(self):
        assert self.path in ('/thumb','/preview','/full')
        self.send_response(200);self.send_header('Content-Length',str(len(jpg)));self.end_headers();self.wfile.write(jpg)
mock=http.server.ThreadingHTTPServer(('127.0.0.1',0),Mock)
threading.Thread(target=mock.serve_forever,daemon=True).start()
camera=app.Camera('127.0.0.1',mock.server_port)
photos=camera.catalogue()
assert len(photos)==1
p=photos[0]
assert p['thumb'].endswith('/thumb') and p['full'].endswith('/full') and p['preview'].endswith('/preview')
with tempfile.TemporaryDirectory() as t:
    output=Path(t).resolve()
    state=app.State(output,'',mock.server_port)
    # Use mock loopback solely inside test, production rejects manual loopback IP.
    app.private_address=lambda ip:ip
    server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
    server.state=state; server.prefix='/test/'
    threading.Thread(target=server.serve_forever,daemon=True).start()
    origin=f'http://127.0.0.1:{server.server_port}'
    base=origin+server.prefix
    def post(path,data):
        r=urllib.request.Request(base+path,data=json.dumps(data).encode(),headers={'Origin':origin,'Content-Type':'application/json'})
        try:
            with urllib.request.urlopen(r) as ret:return json.load(ret)
        except urllib.error.HTTPError as exc:
            raise AssertionError(exc.read().decode()) from exc
    assert b'<title>Sony Media Picker</title>' in urllib.request.urlopen(base).read()
    assert len(post('connect',{'address':'127.0.0.1'})['photos'])==1
    assert urllib.request.urlopen(base+'photo/0/thumb').read()==jpg
    assert urllib.request.urlopen(base+'photo/0/preview?v=2').read()==jpg
    assert urllib.request.urlopen(base+'photo/0/full?v=2').read()==jpg
    assert list(output.iterdir())==[]
    assert post('save',{'id':0})['saved']=='DSC00001.jpg'
    assert post('save',{'id':0})['saved']=='DSC00001-1.jpg'
    assert (output/'DSC00001.jpg').read_bytes()==jpg
    assert len(list(output.glob('*.jpg')))==2
    assert (output/'.sony-picker-history.json').exists()
    assert post('connect',{'address':'127.0.0.1'})['photos'][0]['import_status']=='saved'
    assert post('save',{'id':0,'date_folders':True})['saved']=='2026-12-22/DSC00001.jpg'
    assert (output/'2026-12-22'/'DSC00001.jpg').read_bytes()==jpg
    assert app.State(output,'',mock.server_port).import_status(camera.photos[0])=='saved'
    (output/'old.MP4').write_bytes(b"0123456789")
    (output/'old.ARW').write_bytes(b"raw")
    (output/'.airmtp-inbox').mkdir()
    (output/'.airmtp-inbox'/'hidden.JPG').write_bytes(jpg)
    (output/'not-media.txt').write_text('private')
    local=post('library',{})
    assert len(local['files'])==5
    files={f['path']:f for f in local['files']}
    assert files['2026-12-22/DSC00001.jpg']['day']=='2026-12-22'
    assert files['2026-12-22/DSC00001.jpg']['date_source']=='capture'
    assert files['old.ARW']['media']=='raw' and not files['old.ARW']['preview']
    assert urllib.request.urlopen(base+'library-file/'+files['DSC00001.jpg']['key']+'/view').read()==jpg
    vid=base+'library-file/'+files['old.MP4']['key']+'/view'
    with urllib.request.urlopen(urllib.request.Request(vid,headers={'Range':'bytes=2-5'})) as response:
        assert response.status==206 and response.read()==b'2345'
        assert response.headers['Content-Range']=='bytes 2-5/10'
    with urllib.request.urlopen(base+'library-file/'+files['old.ARW']['key']+'/file') as response:
        assert response.read()==b'raw'
        assert response.headers['Content-Disposition'].startswith('attachment')
    for missing in ('library-file/'+'0'*64+'/view','library-file/'+files['old.ARW']['key']+'/view'):
        try: urllib.request.urlopen(base+missing)
        except urllib.error.HTTPError as e: assert e.code==404
        else: raise AssertionError('must not serve arbitrary or unsupported media inline')
    (output/'old.MP4').unlink()
    try: urllib.request.urlopen(vid)
    except urllib.error.HTTPError as e: assert e.code==404
    else: raise AssertionError('deleted file cannot be served')
    (output/'.sony-picker-history.json').unlink()
    assert app.State(output,'',mock.server_port).import_status(camera.photos[0])=='match'
    server.shutdown()
    server.server_close()
    state.workflow.shutdown()
    assert state.workflow.instance_lock.closed
mock.shutdown()
print('PASS: listing, recursive folder, thumbnails, preview, selected-only download, duplicate preservation.')
