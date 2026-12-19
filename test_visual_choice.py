import hashlib
import unittest
from visual_choice import target

def screen(label, state='0', x=20):
    return f"""<AppiumAUT><XCUIElementTypeApplication visible="true" bundleId="org.example" width="400" height="800">
    <XCUIElementTypeWebView visible="true" x="0" y="50" width="400" height="680">
    <XCUIElementTypeWebView visible="true">
    <XCUIElementTypeSwitch visible="true" enabled="true" x="{x}" y="110" width="80" height="44" label="{label}" value="{state}"/>
    </XCUIElementTypeWebView></XCUIElementTypeWebView></XCUIElementTypeApplication></AppiumAUT>"""

class TestChoice(unittest.TestCase):
    def test_target(self):
        h=hashlib.sha256(b'Example').hexdigest()
        self.assertEqual(target(screen('Example'),'org.example',h,1),{'x':60,'y':132})
        for bad in (screen('Wrong'),screen('Example',x=380),screen('Example','1'),
                    screen('Example').replace('enabled="true"','enabled="false"')):
            with self.assertRaises(ValueError):
                target(bad,'org.example',h,1)
        with self.assertRaises(ValueError):
            target(screen('Example'),'org.example',h,2)
    def test_selected(self):
        h=hashlib.sha256(b'10:30').hexdigest()
        target(screen('10:30','1'),'org.example',h,2,True)
        with self.assertRaises(ValueError):
            target(screen('10:30'),'org.example',h,2,True)
