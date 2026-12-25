"""Build a Capacitor shell and exercise it in a clean iPhone simulator."""
import base64
import functools
import http.client
import http.server
import json
import os
from pathlib import Path
import plistlib
import re
import ssl
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from fit_safe_area import fit_webview

ROOT = Path(__file__).resolve().parent
ORIGIN = 'http://127.0.0.1:19300'
DRIVER = 'http://127.0.0.1:4723'
stage = 'setup'
events = []
console = sys.stdout


def mark(name):
    global stage
    stage = name
    events.append(name)
    print(name, file=console, flush=True)


def call(*args, timeout=120):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=sys.stderr,
                          timeout=timeout, check=True).stdout


COMMAND_IDLE_SECONDS = 600
# Appium prepares the simulator for several minutes on a slow Mac before the agent's own
# launch limit starts. Wait for its explicit rejection, otherwise the retry never runs.
AGENT_LAUNCH_SECONDS = 240
SESSION_SECONDS = 600


class AgentStartupTimeout(Exception):
    """The server rejected session creation before returning a session ID."""


def wd(path, body=None, method=None, timeout=165):
    req = urllib.request.Request(DRIVER + path,
        json.dumps(body).encode() if body is not None else None,
        {'Content-Type': 'application/json'}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)['value']
    except urllib.error.HTTPError as e:
        detail = e.read(6000)
        print(detail, file=sys.stderr)
        if (path == '/session' and e.code == 500 and
                b'Failed to start the preinstalled WebDriverAgent in ' in detail):
            raise AgentStartupTimeout() from e
        raise


def new_session(caps):
    # No command reaches Appium while a scenario waits for its next decision, or
    # during a simctl screenshot of up to 165 s on a busy hosted simulator.
    payload = {'capabilities':{'alwaysMatch':{**caps, 'appium:newCommandTimeout':COMMAND_IDLE_SECONDS}}}
    try:
        return wd('/session',payload,timeout=SESSION_SECONDS)['sessionId']
    except AgentStartupTimeout:
        # Only repeat an explicitly rejected cold start. A network timeout
        # could leave a running session, so it must propagate to the caller.
        if not caps.get('appium:usePreinstalledWDA'):
            raise
        print('Retrying preinstalled WebDriverAgent startup once',file=sys.stderr)
        time.sleep(5)
        return wd('/session',payload,timeout=SESSION_SECONDS)['sessionId']


class Channel:
    """An optional short-lived client identity for a private test origin."""
    def __init__(self, encoded):
        cfg = json.loads(base64.b64decode(encoded.strip(), validate=True))
        self.host, self.port = cfg['host'], int(cfg['port'])
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        self.ctx.load_verify_locations(cadata=cfg['ca'])
        with tempfile.TemporaryDirectory() as directory:
            identity = Path(directory)/'client.pem'
            identity.write_text(cfg['identity'])
            self.ctx.load_cert_chain(identity)

    def request(self, path, body=None):
        # Retry only reads and an identical, numbered observation. Never rerun
        # device commands, queries or final submissions on a lost connection.
        attempts = 3 if body is None or path == "/observe" else 1
        for i in range(attempts):
            try:
                return self._request(path, body)
            except (TimeoutError, ConnectionError, http.client.IncompleteRead):
                if i+1 == attempts:
                    raise
                time.sleep(i+1)

    def _request(self, path, body):
        conn = http.client.HTTPSConnection(self.host, self.port, context=self.ctx, timeout=25)
        try:
            conn.request('GET' if body is None else 'POST', path, body)
            r = conn.getresponse()
            return r.status, r.getheader('Content-Type', 'application/octet-stream'), r.read()
        finally:
            conn.close()

    def get_input(self):
        status, _, data = self.request('/input')
        if status != 200:
            raise RuntimeError('Missing fixture')
        return json.loads(data)


class LocalServer(http.server.ThreadingHTTPServer):
    def server_bind(self):
        # Avoid reverse DNS delays on fresh macOS VMs.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


class Mirror(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        # Optional, single read-only JSON query. The remote end selects a fixed
        # fixture operation. It never receives a destination, cookies or headers.
        lookup=getattr(self.server,'lookup',None)
        n=self.headers.get('Content-Length','')
        if not lookup or self.path!=lookup or self.headers.get_content_type()!='application/json':
            return self.send_error(403)
        if not n.isdigit() or not 0<int(n)<=8192:
            return self.send_error(413)
        status,_,body=self.server.channel.request('/lookup',self.rfile.read(int(n)))
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.path.startswith('/') or self.path.startswith('//'):
            return self.send_error(400)
        status, content_type, body = self.server.channel.request('/site' + self.path)
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def prepare(channel):
    if channel:
        cfg = channel.get_input()
        handler = Mirror
    else:
        cfg = dict(config={'appId':'org.simcheck.example','appName':'SimCheck','webDir':'www'},
                   path='/', label='Example store', button='Add item', expected='Selection saved',
                   files={'index.html':base64.b64encode((ROOT/'example/index.html').read_bytes()).decode()})
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT/'example'))
    server = LocalServer(('127.0.0.1',19300), handler)
    server.channel = channel
    if channel and cfg.get('scenario') is True and cfg.get('lookupPath'):
        if not re.fullmatch(r'/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*',cfg['lookupPath']):
            raise ValueError('Unexpected lookup path')
        server.lookup=cfg['lookupPath']
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = cfg['config']
    if not re.fullmatch(r'[a-zA-Z][\w.-]+', config['appId']) or not cfg['path'].startswith('/'):
        raise ValueError('Unexpected application configuration')
    config['server'] = {'url':ORIGIN + cfg['path'], 'cleartext':True,
                        'allowNavigation':['127.0.0.1']}
    if 'offline.html' in cfg['files']:
        config['server']['errorPath'] = 'offline.html'
    config['webDir'] = 'www'
    Path('www').mkdir()
    for name, content in cfg['files'].items():
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*',name):
            raise ValueError('Invalid asset name')
        (Path('www')/name).write_bytes(base64.b64decode(content, validate=True))
    Path('capacitor.config.json').write_text(json.dumps(config))
    return cfg


def build():
    Path('package.json').write_text('{"name":"simcheck","version":"1.0.0","private":true}')
    version = '8.6.2'
    call('npm','install','--prefer-offline','--ignore-scripts','--no-audit','--no-fund',
         *['@capacitor/'+name+'@'+version for name in ('core','cli','ios')],timeout=360)
    call('node_modules/.bin/cap','add','ios','--packagemanager','SPM',timeout=180)
    plist = Path('ios/App/App/Info.plist')
    fit_webview(plist.parent)
    v = plistlib.loads(plist.read_bytes())
    v['NSAppTransportSecurity'] = {'NSAllowsLocalNetworking':True}
    plist.write_bytes(plistlib.dumps(v))
    mark('compile')
    with open('build.log','wb') as log:
        subprocess.run(['xcodebuild','-project','ios/App/App.xcodeproj','-scheme','App',
                        '-sdk','iphonesimulator','-destination','generic/platform=iOS Simulator',
                        '-configuration','Debug','-derivedDataPath','DerivedData',
                        'CODE_SIGNING_ALLOWED=NO','build'],stdout=log,stderr=log,check=True,timeout=420)
    return Path('DerivedData/Build/Products/Debug-iphonesimulator/App.app').resolve()


def sim(*args):
    return call('xcrun','simctl',*args,timeout=360 if args[0]=='install' else 165)


def create():
    data = json.loads(sim('list','-j'))
    major = os.getenv('SIMCHECK_IOS_MAJOR')
    newest = max((r for r in data['runtimes'] if r.get('isAvailable') and '.iOS-' in r['identifier']
                  and (not major or r['version'].split('.')[0] == major)),
                 key=lambda r:tuple(map(int,r['version'].split('.'))))
    if os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted':
        for m in data['devices'].get(newest['identifier'], []):
            if m.get('isAvailable') and m['name'].startswith('iPhone'):
                print('iOS',newest['version'],m['name'],file=console,flush=True)
                return m['udid']
    models = newest.get('supportedDeviceTypes') or data['devicetypes']
    model = next(m['identifier'] for m in models if m['name'].startswith('iPhone'))
    print('iOS',newest['version'],model,file=console,flush=True)
    return call('xcrun','simctl','create','SimCheck',model,newest['identifier'],timeout=240).decode().strip()


def wait_element(path, label, output, *, require_time_choice=False):
    # A cold WebView can spend longer than the entire polling interval
    # producing its first (empty) tree. Start the interval on the first reply.
    deadline = None
    while True:
        source = wd(path+'/source')
        if deadline is None:
            deadline = time.monotonic() + 65
        Path(output).write_text(source, encoding='utf-8')
        matches = []
        ready = not require_time_choice
        for node in ET.fromstring(source).iter():
            if node.get('visible')!='true':
                continue
            if (node.tag == 'XCUIElementTypeSwitch' and node.get('enabled') == 'true'
                    and re.search(r'(?:^|\s)(?:[01]\d|2[0-3]):[0-5]\d$', node.get('label',''))):
                ready = True
            for field in ('name','label','value'):
                value = node.get(field,'')
                if label.casefold() in value.casefold():
                    matches.append((len(value),node))
        if matches and ready:
            return min(matches,key=lambda item:item[0])[1]
        if time.monotonic() > deadline:
            raise RuntimeError('Element timeout')
        time.sleep(1)


def wait_ready(proc):
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError('Appium exited during startup')
        try:
            if wd('/status',timeout=5).get('ready'):
                return
        except OSError:
            pass
        time.sleep(1)
    raise TimeoutError('Appium was not ready')


def require_app(path,bid):
    info=wd(path+'/execute/sync',{'script':'mobile: activeAppInfo','args':[]})
    if info.get('bundleId') != bid:
        raise RuntimeError('App did not stay in foreground')


def first_screen(path,cfg,device,bid):
    wait_element(path,cfg['label'],'first.xml')
    # The heading can appear while the service list is still a placeholder.
    at = wait_element(path,cfg['button'],'first.xml')
    require_app(path,bid)
    time.sleep(.8)
    sim('io',device,'screenshot','first.png')
    return at


def launch(device,bid):
    try:
        sim('launch',device,bid)
        return True
    except subprocess.TimeoutExpired:
        # The installed bundle can still be launched through XCUITest on cold simulators.
        print('simctl launch timeout, requesting XCUITest launch',file=sys.stderr)
        return False


def exercise(cfg, device, bid, proc, launched, channel=None):
    mark('driver')
    wait_ready(proc)
    caps = {'platformName':'iOS','appium:automationName':'XCUITest','appium:udid':device,
            'appium:bundleId':bid,'appium:noReset':True,'appium:showXcodeLog':True,
            'appium:wdaLaunchTimeout':180000,'appium:wdaStartupRetries':1,
            'appium:waitForIdleTimeout':3}
    if not launched:
        caps['appium:forceAppLaunch']=True
    # Keep simctl's booted phone. A GUI restart loses the running app and costs a second cold boot.
    if os.getenv('RUNNER_ENVIRONMENT')=='github-hosted':
        caps['appium:isHeadless']=True
        caps['appium:usePreinstalledWDA']=True
        caps['appium:wdaLaunchTimeout']=AGENT_LAUNCH_SECONDS*1000
        caps['appium:prebuiltWDAPath']=os.environ['SIMCHECK_WDA']
    path = '/session/'+new_session(caps)
    try:
        mark('first screen')
        at = first_screen(path,cfg,device,bid)
        mark('interaction')
        if channel is not None and cfg.get('scenario') is True:
            import scenario
            scenario.exercise(channel,wd,path,bid,require_app,sim,device)
        else:
            visual = channel is not None and cfg.get('visualChoice') is True
            if visual:
                import visual_choice
                visual_choice.choose(channel,1,'first',wd,path,bid,require_app)
            else:
                pos = {axis:float(at.get(axis)) + float(at.get(size))/2 for axis,size in [('x','width'),('y','height')]}
                wd(path+'/execute/sync',{'script':'mobile: tap','args':[pos]})
            wait_element(path,cfg['expected'],'next.xml',
                         require_time_choice=cfg.get('requireTimeChoice') is True)
            require_app(path,bid)
            time.sleep(.8)
            sim('io',device,'screenshot','next.png')
            if visual:
                choice = visual_choice.choose(channel,2,'next',wd,path,bid,require_app)
                visual_choice.verify_selection(channel,choice,wd,path,bid,require_app,sim,device)
    finally:
        wd(path,method='DELETE')
    mark('maestro')
    # JSON is valid YAML. Keep the test declarative without executing scripts from input.
    label=json.dumps('(?is).*'+re.escape(cfg['label']).replace(r'\ ',' ')+'.*',ensure_ascii=False)
    Path('flow.yaml').write_text('appId: '+bid+'\n---\n- launchApp:\n    stopApp: true\n'
        '- extendedWaitUntil:\n    visible: '+label+'\n    timeout: 100000\n- scroll\n')
    with open('maestro.log','wb') as out:
        subprocess.run(['maestro','--device',device,'test','--format','junit','--output',
                        'maestro.xml','flow.yaml'],stdout=out,stderr=out,check=True,timeout=660)


def main():
    token = os.environ.pop('SIMCHECK_CHANNEL','example')
    channel = None if token=='example' else Channel(token)
    proc = device = boot = None
    ok = False
    try:
        mark('fixture')
        cfg = prepare(channel)
        mark('generate')
        proc = subprocess.Popen(['appium','--address','127.0.0.1','--port','4723'],
                                stdout=open('appium.log','wb'),stderr=subprocess.STDOUT)
        app = build()
        bid = cfg['config']['appId']
        if plistlib.loads((app/'Info.plist').read_bytes())['CFBundleIdentifier'] != bid:
            raise ValueError('Build mismatch')
        mark('boot')
        device = create()
        boot = subprocess.Popen(['xcrun','simctl','bootstatus',device,'-b'],
                                stdout=open('boot.log','wb'),stderr=subprocess.STDOUT)
        if boot.wait(timeout=450) != 0:
            raise RuntimeError('Simulator did not boot')
        mark('install')
        sim('install',device,str(app))
        launched=launch(device,bid)
        exercise(cfg,device,bid,proc,launched,channel)
        mark('verified')
        ok = True
    except Exception as error:
        print('Stopped at',stage,type(error).__name__,file=console,flush=True)
        traceback.print_exc()
        if device and stage in ('install','driver','first screen','interaction','maestro'):
            try: sim('io',device,'screenshot','failure.png')
            except Exception: pass
    finally:
        if boot and boot.poll() is None: boot.terminate()
        if proc: proc.terminate()
        if device:
            try:
                call('xcrun','simctl','shutdown',device,timeout=25)
                if os.environ.get('RUNNER_ENVIRONMENT')!='github-hosted':
                    call('xcrun','simctl','delete',device,timeout=20)
            except Exception: pass
        sys.stderr.flush()
        if channel:
            files = {}
            for name in ['first.png','next.png','failure.png','first.xml','next.xml','maestro.xml',
                         'scenario.json','build.log','boot.log','maestro.log','appium.log','private.log']:
                f = Path(name)
                if f.is_file():
                    raw = f.read_bytes()
                    if name.endswith('.log'): raw=raw[-60000:]
                    if len(raw)<=4000000: files[name]=base64.b64encode(raw).decode()
            doc = {'ok':ok,'run':os.environ.get('GITHUB_RUN_ID','local'),'events':events,'files':files}
            status,_,_ = channel.request('/result',json.dumps(doc).encode())
            if status!=201: raise RuntimeError('No receipt')
    return 0 if ok else 1


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        os.chdir(tmp)
        # Runner logs show only fixed stage names, never tool output, labels or screenshots.
        with open('private.log','w',buffering=1) as log:
            os.dup2(log.fileno(),2)
            sys.stderr=log
            sys.stdout=log
            try: code=main()
            except Exception:
                traceback.print_exc()
                code=2
            if code and os.environ.get('SIMCHECK_EXAMPLE')=='1':
                print('Check toolchain and simulator availability.',file=console)
        sys.exit(code)
