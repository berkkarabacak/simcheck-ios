import hashlib
import http.client
import json
import tempfile
import os
from pathlib import Path
import unittest
from unittest.mock import Mock,patch
from test_visual_choice import screen
import scenario
from simcheck import COMMAND_IDLE_SECONDS,LocalServer,Mirror
import threading


BID="org.example"
TAG="XCUIElementTypeButton"
FRAME=screen("Open").replace("XCUIElementTypeSwitch",TAG)
DIGEST=hashlib.sha256((TAG+"\nOpen").encode()).hexdigest()


class Scenario(unittest.TestCase):
    def test_lookup_is_off_by_default_and_never_forwards_destinations(self):
        class Quiet(Mirror):
            def log_message(self,*args): pass
        with LocalServer(('127.0.0.1',0),Quiet) as srv:
            srv.channel=Mock()
            srv.channel.request.return_value=(200,'application/json',b'{}')
            th=threading.Thread(target=srv.serve_forever,daemon=True)
            th.start()
            def post(path,body=b'{}'):
                c=http.client.HTTPConnection('127.0.0.1',srv.server_port,timeout=5)
                try:
                    c.request('POST',path,body,{'Content-Type':'application/json','Cookie':'example'})
                    return c.getresponse().status
                finally:
                    c.close()
            try:
                self.assertEqual(post('/search'),403)
                srv.lookup='/search'
                self.assertEqual(post('/other'),403)
                self.assertEqual(post('/search?to=foo'),403)
                self.assertEqual(post('/search',b'x'*8193),413)
                self.assertEqual(post('/search'),200)
                srv.channel.request.assert_called_once_with('/lookup',b'{}')
            finally:
                srv.shutdown()
                th.join()

    def test_revalidate_control(self):
        for invalid in (FRAME.replace('x="20"','x="12"'),FRAME.replace('enabled="true"','enabled="false"'),
                        FRAME.replace('Open','Closed'),FRAME.replace('x="20"','x="350"'),
                        FRAME.replace('org.example','other'),FRAME.replace(TAG,'XCUIElementTypeTextField')):
            driver=Mock(return_value=invalid)
            with self.assertRaises(ValueError):
                scenario.apply('tap:'+DIGEST, FRAME,BID,driver,'/session',Mock())
            driver.assert_called_once_with('/session/source')

    @patch('scenario.time.sleep')
    def test_fixed_gestures_only(self,_):
        wd=Mock(return_value=FRAME)
        scenario.apply("swipe_up",FRAME,BID,wd,"",Mock())
        cmd=wd.call_args.args[1]
        self.assertGreater(cmd['args'][0]['fromY'],cmd['args'][0]['toY'])
        self.assertEqual(cmd['script'],'mobile: dragFromToForDuration')
        for command in ('mobile: tap','tap:123','pass;send','type:hello','tap:0,0'):
            self.assertIsNone(scenario.COMMAND.fullmatch('a'*64+':'+command))

    def wait_for_decision(self,answer_after):
        # A fake clock: every pending reply is followed by the driver's own sleep.
        clock=[1000.0]
        def request(path,body=None):
            if body is not None:
                return 201,None,b''
            if clock[0]-1000>=answer_after:
                return 200,None,b'a'*64+b':pass'
            return 204,None,b''
        with patch('scenario.time.monotonic',side_effect=lambda:clock[0]), \
                patch('scenario.time.sleep',side_effect=lambda s:clock.__setitem__(0,clock[0]+s)):
            return scenario.decide(Mock(request=request),'55555',1,FRAME,b'png')

    def test_slow_decision_is_accepted_and_wait_is_bounded(self):
        self.assertEqual(self.wait_for_decision(400),('a'*64,'pass'))
        with self.assertRaises(TimeoutError):
            self.wait_for_decision(430)

    def test_driver_session_outlives_the_longest_decision(self):
        # Leave room for repeated 25 s transfers before and after the wait.
        self.assertGreaterEqual(COMMAND_IDLE_SECONDS,scenario.DECISION_SECONDS+150)

    @patch('scenario.time.sleep')
    def test_end_to_end(self,_):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,GITHUB_RUN_ID='55555'):
            here=os.getcwd()
            os.chdir(tmp)
            try:
                Path('first.xml').write_bytes(FRAME.encode())
                Path('first.png').write_bytes(b'first')
                def capture(*args):
                    Path(args[-1]).write_bytes(b'next')
                channel=Mock()
                channel.request.side_effect=[(201,None,b''),(200,None,('a'*64+':tap:'+DIGEST).encode()),
                                             (201,None,b''),(200,None,b'a'*64+b':pass')]
                changed=FRAME.replace('Open','Closed')
                wd=Mock(side_effect=[FRAME,None,FRAME,FRAME,changed,changed,changed])
                scenario.exercise(channel,wd,'/session',BID,Mock(),capture,'device')
                self.assertEqual(wd.call_args_list[1].args[1]['args'],[dict(x=60,y=132)])
                proof=json.loads(Path('scenario.json').read_text())
                self.assertEqual(proof['steps'][1]['png'],hashlib.sha256(b'next').hexdigest())
                self.assertEqual(proof['steps'][1]['action'],'pass')
                self.assertEqual(wd.call_count,7)
            finally:
                os.chdir(here)

    @patch('scenario.time.sleep')
    def test_changed_target_skips_tap_and_requests_another_decision(self,_):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,GITHUB_RUN_ID='55555'):
            here=os.getcwd()
            os.chdir(tmp)
            try:
                Path('first.xml').write_bytes(FRAME.encode())
                Path('first.png').write_bytes(b'first')
                channel=Mock()
                channel.request.side_effect=[(201,None,b''),(200,None,('a'*64+':tap:'+DIGEST).encode()),
                                             (201,None,b''),(200,None,b'a'*64+b':pass')]
                wd=Mock(return_value=FRAME.replace('Open','Closed'))
                scenario.exercise(channel,wd,'/session',BID,Mock(),lambda *a:Path(a[-1]).write_bytes(b'next'),'sim')
                self.assertTrue(json.loads(channel.request.call_args_list[2].args[1])['skipped'])
                self.assertTrue(all(call.args==('/session/source',) for call in wd.call_args_list))
                self.assertEqual(json.loads(Path('scenario.json').read_text())['steps'][0]['action'],'skipped:'+DIGEST)
            finally:
                os.chdir(here)

    @patch('scenario.time.sleep')
    def test_transition_during_capture_needs_another_image(self,_):
        with tempfile.TemporaryDirectory() as tmp:
            here=os.getcwd()
            os.chdir(tmp)
            try:
                middle=FRAME.replace('Open','Loading')
                done=FRAME.replace('Open','Done')
                wd=Mock(side_effect=[middle,middle,done,done,done,done])
                capture=Mock(side_effect=lambda *a:Path(a[-1]).write_bytes(b'final'))
                xml,_=scenario.stable_frame(wd,'',BID,FRAME,True,capture,'sim',Mock())
                self.assertEqual(xml,done.encode())
                self.assertEqual(capture.call_count,2)
            finally:
                os.chdir(here)
