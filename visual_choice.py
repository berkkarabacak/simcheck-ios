"""Optional two-choice visual CI test. Only validated application switches are tappable."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import time
import xml.etree.ElementTree as ET


def target(source, bundle, label_digest, turn, selected=False):
    if not re.fullmatch('[a-f0-9]{64}', label_digest):
        raise ValueError('Invalid decision')
    root = ET.fromstring(source)
    apps = [n for n in root.iter("XCUIElementTypeApplication")
            if n.get("visible")=="true" and n.get("bundleId")==bundle]
    app, = apps
    # XCUITest exposes nested WebView wrappers for a single visible page.
    view = next(n for n in app.iter("XCUIElementTypeWebView") if n.get("visible")=="true")
    matches = []
    for n in view.iter('XCUIElementTypeSwitch'):
        if any(n.get(a)!='true' for a in ('visible','enabled')):
            continue
        label = n.get('label','')
        is_time = bool(re.search(r'(?:^|\s)(?:[01]\d|2[0-3]):[0-5]\d$',label))
        if not label or (turn==2) != is_time:
            continue
        if hashlib.sha256(label.encode()).hexdigest() == label_digest:
            matches.append(n)
    n, = matches
    if n.get('value') != ('1' if selected else '0'):
        raise ValueError('Unexpected switch state')
    pos = {}
    for axis,size in [('x','width'),('y','height')]:
        a,b = int(n.get(axis)),int(n.get(size))
        v,w = int(view.get(axis)),int(view.get(size))
        if not (b>0 and 0<=v<=a<a+b<=v+w<=int(app.get(size))):
            raise ValueError('Control is outside web view')
        pos[axis] = a+b/2
    return pos


def observe(channel, turn, stem):
    run = os.environ['GITHUB_RUN_ID']
    payload = {'run':run, 'turn':turn, 'xml':Path(stem+'.xml').read_text(encoding='utf-8'),
               'png':base64.b64encode(Path(stem+'.png').read_bytes()).decode()}
    if channel.request('/observe',json.dumps(payload).encode())[0]!=201:
        raise RuntimeError("Observation rejected")
    if turn==3:
        return
    stop=time.monotonic()+115
    while time.monotonic()<stop:
        status,_,reply=channel.request('/decision/'+run+'/'+str(turn))
        if status==200:
            return reply.decode('ascii')
        if status!=204:
            raise RuntimeError("Decision unavailable")
        time.sleep(2)
    raise TimeoutError('Choice deadline exceeded')


def choose(channel, turn, stem, wd, path, bundle, foreground):
    foreground(path,bundle)
    digest=observe(channel,turn,stem)
    previous=target(Path(stem+'.xml').read_text(encoding='utf-8'),bundle,digest,turn)
    current=target(wd(path+'/source'),bundle,digest,turn)
    if previous!=current:
        raise RuntimeError("Control moved before tap")
    foreground(path,bundle)
    wd(path+'/execute/sync',{'script':'mobile: tap','args':[current]})
    return digest


def verify_selection(channel, digest, wd, path, bundle, foreground, capture, device):
    stop=time.monotonic()+40
    while True:
        xml=wd(path+'/source')
        try:
            target(xml,bundle,digest,2,selected=True)
            break
        except ValueError:
            if time.monotonic()>=stop:
                raise
            time.sleep(1)
    foreground(path,bundle)
    Path('selected.xml').write_text(xml,encoding='utf-8')
    capture('io',device,'screenshot','selected.png')
    observe(channel,3,'selected')
