"""Bounded, private accessibility-driven scenarios in the installed integration app."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import time
import xml.etree.ElementTree as ET

MAX_TURNS = 12
COMMAND = re.compile(r'([a-f0-9]{64}):(tap:[a-f0-9]{64}|swipe_up|swipe_down|wait|pass|fail|stop)')


def viewport(xml, bundle):
    root = ET.fromstring(xml)
    app, = [n for n in root.iter('XCUIElementTypeApplication')
            if n.get('visible') == 'true' and n.get('bundleId') == bundle]
    if any(n.get('visible') == 'true' for k in ('Alert','Sheet','Keyboard')
           for n in root.iter('XCUIElementType'+k)):
        raise ValueError('System overlay')
    view = next(n for n in app.iter('XCUIElementTypeWebView') if n.get('visible') == 'true')
    x,y,w,h = (int(view.get(k)) for k in ('x','y','width','height'))
    if not (0<=x<x+w<=int(app.get('width')) and 0<=y<y+h<=int(app.get('height'))):
        raise ValueError('Invalid viewport')
    return view,(x,y,w,h)


def control(xml, bundle, digest):
    view,(left,top,width,height) = viewport(xml,bundle)
    matches = []
    for n in view.iter():
        if n.tag not in ('XCUIElementTypeButton','XCUIElementTypeSwitch','XCUIElementTypeLink'):
            continue
        label = n.get('label','')
        if not label or n.get('visible')!='true' or n.get('enabled')!='true':
            continue
        if hashlib.sha256((n.tag+'\n'+label).encode()).hexdigest()==digest:
            matches.append(n)
    n, = matches
    x,y,w,h = (int(n.get(k)) for k in ('x','y','width','height'))
    if not (left<=x<x+w<=left+width and top<=y<y+h<=top+height):
        raise ValueError('Control outside application')
    return (x,y,w,h,n.get('value'))


def apply(action, source, bundle, wd, path, foreground):
    foreground(path,bundle)
    if action == 'wait':
        time.sleep(1.5)
        return
    current = wd(path+'/source')
    if action.startswith('tap:'):
        digest = action.split(':')[1]
        rect = control(source,bundle,digest)
        if control(current,bundle,digest) != rect:
            raise ValueError('Stale control')
        x,y,w,h,_ = rect
        script, args = 'mobile: tap',dict(x=x+w/2,y=y+h/2)
    elif action in ('swipe_up','swipe_down'):
        _,bounds = viewport(source,bundle)
        if viewport(current,bundle)[1] != bounds:
            raise ValueError('Viewport changed')
        x,y,w,h = bounds
        a,b = (.73,.28) if action=='swipe_up' else (.28,.73)
        script = 'mobile: dragFromToForDuration'
        args = dict(duration=.5,fromX=x+w/2,fromY=y+h*a,toX=x+w/2,toY=y+h*b)
    else:
        raise ValueError('Unknown action')
    foreground(path,bundle)
    wd(path+'/execute/sync',{'script':script,'args':[args]})
    time.sleep(1)


def decide(channel, run, turn, source, png):
    payload = dict(run=run,turn=turn,xml=source,png=base64.b64encode(png).decode())
    if channel.request('/observe',json.dumps(payload).encode())[0]!=201:
        raise RuntimeError('Observation rejected')
    deadline = time.monotonic()+200
    while time.monotonic()<deadline:
        status,_,reply = channel.request('/decision/'+run+'/'+str(turn))
        if status==200:
            m=COMMAND.fullmatch(reply.decode('ascii'))
            if not m:
                raise ValueError('Invalid decision')
            return m.groups()
        if status!=204:
            raise RuntimeError('Decision rejected')
        time.sleep(2)
    raise TimeoutError('Decision deadline exceeded')


def exercise(channel, wd, path, bundle, foreground, capture, device):
    run = os.environ['GITHUB_RUN_ID']
    log = dict(run=run,steps=[])
    deadline = time.monotonic()+900
    for turn in range(1,MAX_TURNS+1):
        if time.monotonic() >= deadline:
            raise TimeoutError('Scenario deadline exceeded')
        foreground(path,bundle)
        if turn==1:
            xml = Path('first.xml').read_bytes()
            png = Path('first.png').read_bytes()
            Path('next.xml').write_bytes(xml)
            Path('next.png').write_bytes(png)
        else:
            xml = wd(path+'/source').encode('utf-8')
            Path('next.xml').write_bytes(xml)
            capture('io',device,'screenshot','next.png')
            png = Path('next.png').read_bytes()
        source = xml.decode('utf-8')
        viewport(source,bundle)
        foreground(path,bundle)
        binding,action = decide(channel,run,turn,source,png)
        if log.setdefault('binding',binding)!=binding:
            raise ValueError('Scenario changed')
        log['steps'].append(dict(xml=hashlib.sha256(xml).hexdigest(),
                                 png=hashlib.sha256(png).hexdigest(),action=action))
        Path('scenario.json').write_text(json.dumps(log),encoding='utf-8')
        if action=='pass':
            return
        if action in ('fail','stop') or turn==MAX_TURNS:
            raise RuntimeError('Scenario stopped')
        apply(action,source,bundle,wd,path,foreground)
