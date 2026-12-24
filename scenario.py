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
# The operator's model can need several minutes on a busy server. The Appium command
# timeout in simcheck.py must stay longer, because no command is sent while waiting.
DECISION_SECONDS = 420
SCENARIO_SECONDS = 1200
COMMAND = re.compile(r'([a-f0-9]{64}):(tap:[a-f0-9]{64}|swipe_up|swipe_down|wait|pass|fail|stop)')


class StaleTarget(ValueError):
    """The app completed a transition while the observation was being evaluated."""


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
        viewport(current,bundle)
        try:
            fresh = control(current,bundle,digest)
        except ValueError as exc:
            raise StaleTarget('Control no longer available') from exc
        if fresh != rect:
            raise StaleTarget('Control changed')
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


def signature(source,bundle):
    view,bounds=viewport(source,bundle)
    return bounds,tuple((n.tag,*(n.get(k) for k in ('label','value','enabled','x','y','width','height')))
                        for n in view.iter() if n.get('visible')=='true' and
                        n.tag.endswith(('Button','Switch','StaticText','Link')))


def stable_frame(wd,path,bundle,previous,await_change,capture,device,foreground):
    # A successful tap can return before a slow WebView begins rendering.
    before=signature(previous,bundle)
    start=time.monotonic()
    last=None
    for _ in range(30):
        source=wd(path+'/source')
        now=signature(source,bundle)
        if now==last and (not await_change or now!=before or time.monotonic()-start>=18):
            foreground(path,bundle)
            capture('io',device,'screenshot','next.png')
            after=wd(path+'/source')
            if signature(after,bundle)==now:
                return after.encode('utf-8'),Path('next.png').read_bytes()
        if time.monotonic()-start>60:
            break
        last=now
        time.sleep(1)
    raise TimeoutError('No stable screen')


def decide(channel, run, turn, source, png, skipped=False):
    payload = dict(run=run,turn=turn,xml=source,png=base64.b64encode(png).decode())
    if skipped:
        payload['skipped']=True
    if channel.request('/observe',json.dumps(payload).encode())[0]!=201:
        raise RuntimeError('Observation rejected')
    deadline = time.monotonic()+DECISION_SECONDS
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
    deadline = time.monotonic()+SCENARIO_SECONDS
    skipped=False
    action=''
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
            xml,png = stable_frame(wd,path,bundle,source,action.startswith('tap:') and not skipped,
                                   capture,device,foreground)
            Path('next.xml').write_bytes(xml)
        source = xml.decode('utf-8')
        viewport(source,bundle)
        foreground(path,bundle)
        binding,action = decide(channel,run,turn,source,png,skipped)
        if log.setdefault('binding',binding)!=binding:
            raise ValueError('Scenario changed')
        log['steps'].append(dict(xml=hashlib.sha256(xml).hexdigest(),
                                 png=hashlib.sha256(png).hexdigest(),action=action))
        Path('scenario.json').write_text(json.dumps(log),encoding='utf-8')
        if action=='pass':
            return
        if action in ('fail','stop') or turn==MAX_TURNS:
            raise RuntimeError('Scenario stopped')
        skipped=False
        try:
            apply(action,source,bundle,wd,path,foreground)
        except StaleTarget:
            # No tap took place. Preserve its requested digest, then re-observe.
            log['steps'][-1]['action']='skipped:'+action.split(':')[1]
            Path('scenario.json').write_text(json.dumps(log),encoding='utf-8')
            skipped=True
