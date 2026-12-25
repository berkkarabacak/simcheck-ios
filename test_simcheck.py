import base64
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

import simcheck as sc


class Tests(unittest.TestCase):
    @patch.object(sc.time, "sleep")
    def test_transfer_retries_are_bounded_and_preserve_the_payload(self, sleep):
        client = object.__new__(sc.Channel)
        ok = (201, "text/plain", b"")
        client._request = Mock(side_effect=[TimeoutError(), ConnectionResetError(), ok])
        self.assertEqual(client.request("/observe", b"same frame"), ok)
        self.assertEqual([c.args for c in client._request.call_args_list], [("/observe", b"same frame")]*3)
        self.assertEqual(sleep.call_count, 2)
        client._request = Mock(side_effect=TimeoutError())
        with self.assertRaises(TimeoutError):
            client.request("/decision/123456/1")
        self.assertEqual(client._request.call_count, 3)

    def test_no_retry_of_submissions_or_rejected_requests(self):
        client = object.__new__(sc.Channel)
        for path in ("/result", "/lookup"):
            client._request = Mock(side_effect=TimeoutError())
            with self.assertRaises(TimeoutError):
                client.request(path, b"data")
            self.assertEqual(client._request.call_count, 1)
        client._request = Mock(return_value=(400, "text/plain", b""))
        self.assertEqual(client.request("/observe", b"bad payload")[0], 400)
        self.assertEqual(client._request.call_count, 1)

    def test_first_snapshot_latency_does_not_consume_poll_window(self):
        now = [0]
        def source(path):
            if now[0] == 0:
                now[0] += 123
                return '<app/>'
            return '<app><node visible="true" label="Continue"/></app>'
        with tempfile.TemporaryDirectory() as folder, patch.object(sc,'wd',side_effect=source), \
             patch.object(sc.time,'monotonic',side_effect=lambda:now[0]), patch.object(sc.time,'sleep'):
            found = sc.wait_element('/session/demo','Continue',Path(folder)/'first.xml')
            self.assertEqual(found.get('label'),'Continue')

    def test_missing_control_still_fails_after_deadline(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(sc,'wd',return_value='<app/>') as wd, \
             patch.object(sc.time,'monotonic',side_effect=[123,123,189]), patch.object(sc.time,'sleep'):
            with self.assertRaisesRegex(RuntimeError,'Element timeout'):
                sc.wait_element('/session/demo','Continue',Path(folder)/'first.xml')
            self.assertEqual(wd.call_count,2)

    def test_wait_for_ready_control_in_same_tree_as_expected_label(self):
        def tree(enabled,visible,heading='Next'):
            return (f'<app><node visible="true" label="{heading}"/>'
                    f'<XCUIElementTypeSwitch visible="{visible}" enabled="{enabled}" label="Today 10:30"/></app>')
        ready = tree("true","true")
        series = [tree("false","true"),tree("true","false"),tree("true","true","Other"),ready]
        with tempfile.TemporaryDirectory() as folder, patch.object(sc,'wd',side_effect=series) as wd, \
             patch.object(sc.time,'sleep'):
            output = Path(folder)/'next.xml'
            sc.wait_element('/session/demo','Next',output,require_time_choice=True)
            self.assertEqual(wd.call_count,4)
            self.assertEqual(output.read_text(),ready)

    def test_retry_only_explicit_cold_start_failure(self):
        caps = {'appium:usePreinstalledWDA':True}
        err = sc.urllib.error.HTTPError(sc.DRIVER+'/session',500,'server error',{},
            io.BytesIO(b'Failed to start the preinstalled WebDriverAgent in 240000 ms'))
        response = io.BytesIO(b'{"value":{"sessionId":"abc"}}')
        with patch.object(sc.urllib.request,'urlopen',side_effect=[err,response]) as call, \
             patch.object(sc.time,'sleep'), patch.object(sc.sys,'stderr',io.StringIO()):
            self.assertEqual(sc.new_session(caps),'abc')
            self.assertEqual(call.call_count,2)
            for attempt in call.call_args_list:
                sent = sc.json.loads(attempt.args[0].data)['capabilities']['alwaysMatch']
                self.assertEqual(sent['appium:newCommandTimeout'],600)
        for error, expected in [(TimeoutError,1),(sc.AgentStartupTimeout,2)]:
            with patch.object(sc,'wd',side_effect=error) as wd, patch.object(sc.time,'sleep'), \
                 patch.object(sc.sys,'stderr',io.StringIO()), self.assertRaises(error):
                try:
                    sc.new_session(caps)
                finally:
                    self.assertEqual(wd.call_count,expected)

    def test_slow_rejection_still_reaches_the_retry(self):
        # On a slow Mac the rejection arrived a little after 380 seconds.
        replies = [sc.urllib.error.HTTPError(sc.DRIVER+'/session',500,'server error',{},
            io.BytesIO(b'Failed to start the preinstalled WebDriverAgent in 240000 ms')),
            io.BytesIO(b'{"value":{"sessionId":"abc"}}')]
        def server(_,timeout):
            if timeout < 450:
                raise TimeoutError()
            reply = replies.pop(0)
            if isinstance(reply,Exception):
                raise reply
            return reply
        with patch.object(sc.urllib.request,'urlopen',side_effect=server), patch.object(sc.time,'sleep'), \
             patch.object(sc.sys,'stderr',io.StringIO()):
            self.assertEqual(sc.new_session({'appium:usePreinstalledWDA':True}),'abc')
        self.assertEqual(replies,[])
        self.assertGreaterEqual(sc.SESSION_SECONDS,sc.AGENT_LAUNCH_SECONDS+300)

    def test_no_before_image_while_button_is_loading(self):
        cfg={'label':'Shop','button':'Add'}
        with patch.object(sc,'wait_element',side_effect=[object(),TimeoutError()]), patch.object(sc,'sim') as sim:
            with self.assertRaises(TimeoutError):
                sc.first_screen('/session/demo',cfg,'device','org.example.sample')
            sim.assert_not_called()

    def test_launch_fallback_only_on_timeout(self):
        with patch.object(sc,'sim',side_effect=sc.subprocess.TimeoutExpired('simctl',165)):
            self.assertFalse(sc.launch('device','org.example.sample'))
        with patch.object(sc,'sim',side_effect=OSError()):
            with self.assertRaises(OSError):
                sc.launch('device','org.example.sample')

    def test_safe_area_host(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)/'SceneDelegate.swift'
            p.write_text('window?.rootViewController = CAPBridgeViewController()')
            sc.fit_webview(folder)
            self.assertIn('window?.rootViewController = host',p.read_text())
            self.assertIn('host.view.safeAreaLayoutGuide',p.read_text())
            self.assertEqual(p.read_text().count('.constraint(equalTo: guide.'),4)
            with self.assertRaises(ValueError):
                sc.fit_webview(folder)

    def test_reject_browser_handoff(self):
        with patch.object(sc,'wd',return_value={'bundleId':'com.apple.mobilesafari'}):
            with self.assertRaisesRegex(RuntimeError,'foreground'):
                sc.require_app('/session/demo','org.example.sample')

    def test_driver_must_be_ready(self):
        proc = Mock()
        proc.poll.return_value = None
        with patch.object(sc,'wd',side_effect=[OSError(), {'ready':False}, {'ready':True}]) as status, patch.object(sc.time,'sleep'):
            sc.wait_ready(proc)
        self.assertEqual(status.call_count,3)
        proc.poll.return_value=1
        with self.assertRaises(RuntimeError):
            sc.wait_ready(proc)

    def test_label_selection(self):
        body = '<app><node visible="false" label="Go"/><node visible="true" label="Go elsewhere"/><node visible="true" label="Go"/></app>'
        with tempfile.TemporaryDirectory() as folder, patch.object(sc,'wd',return_value=body):
            result=sc.wait_element('/session/demo','go',Path(folder)/'snapshot.xml')
            self.assertEqual(result.get('label'),'Go')
            self.assertEqual(result.get('visible'),'true')

    def test_hosts_are_local(self):
        server = sc.LocalServer(('127.0.0.1',0),sc.Mirror)
        try:
            self.assertEqual(server.server_name,'127.0.0.1')
            self.assertGreater(server.server_port,0)
        finally:
            server.server_close()

    def test_no_escape(self):
        channel = Mock()
        channel.get_input.return_value = dict(path='/',config={'appId':'org.example.sample'},
                                              files={'../outside':base64.b64encode(b'x').decode()})
        with tempfile.TemporaryDirectory() as folder, patch.object(sc,'LocalServer'):
            start = os.getcwd()
            os.chdir(folder)
            try:
                with self.assertRaisesRegex(ValueError,'asset name'):
                    sc.prepare(channel)
                self.assertFalse(Path('outside').exists())
            finally:
                os.chdir(start)

    def test_runner_can_reuse_installed_phone(self):
        data = b'{"runtimes":[{"isAvailable":true,"identifier":"example.iOS-26","version":"26.0"}],"devices":{"example.iOS-26":[{"name":"iPhone","udid":"sample","isAvailable":true}]}}'
        with patch.object(sc,'sim',return_value=data), patch.dict(os.environ,GITHUB_ACTIONS='true',RUNNER_ENVIRONMENT='github-hosted'):
            self.assertEqual(sc.create(),'sample')

if __name__=='__main__': unittest.main()
