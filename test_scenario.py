import hashlib
import json
import tempfile
import os
from pathlib import Path
import unittest
from unittest.mock import Mock,patch
from test_visual_choice import screen
import scenario


BID="org.example"
TAG="XCUIElementTypeButton"
FRAME=screen("Open").replace("XCUIElementTypeSwitch",TAG)
DIGEST=hashlib.sha256((TAG+"\nOpen").encode()).hexdigest()


class Scenario(unittest.TestCase):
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
                wd=Mock(side_effect=[FRAME,None,FRAME.replace('Open','Closed')])
                scenario.exercise(channel,wd,'/session',BID,Mock(),capture,'device')
                self.assertEqual(wd.call_args_list[1].args[1]['args'],[dict(x=60,y=132)])
                proof=json.loads(Path('scenario.json').read_text())
                self.assertEqual(proof['steps'][1]['png'],hashlib.sha256(b'next').hexdigest())
                self.assertEqual(proof['steps'][1]['action'],'pass')
            finally:
                os.chdir(here)
