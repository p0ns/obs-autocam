import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from autocam import Director, load_config, person_score
from autocam_dock import Roster, start_dock

EXAMPLE = Path(__file__).with_name('config.example.toml')


class SwitchingTests(unittest.TestCase):
    def setUp(self):
        self.settings = dict(min_hold=2, confirm=0.5, margin=1.25, idle_scene='', idle_after=10)
        self.director = Director(self.settings)

    def test_prefers_centered_over_clipped(self):
        middle = person_score((25, 0, 75, 100), 0.8, 100, 100)
        edge = person_score((0, 0, 50, 100), 0.8, 100, 100)
        self.assertGreater(middle, edge)

    def test_margin_confirmation_and_hold(self):
        choose = self.director.choose
        self.assertIsNone(choose({'A': 0.5, 'B': 0.6}, 'A', 0, 0))
        scores = {'A': 0.5, 'B': 0.8}
        self.assertIsNone(choose(scores, 'A', 0, 1))
        self.assertEqual(choose(scores, 'A', 0, 1.5), 'B')
        self.director.last_switch = 1.5
        self.assertIsNone(choose({'A': 1}, 'B', 0, 2))
        self.assertIsNone(choose({'A': 1}, 'B', 0, 3))
        self.assertEqual(choose({'A': 1}, 'B', 0, 3.5), 'A')

    def test_confirmation_must_be_continuous(self):
        choose = self.director.choose
        self.assertIsNone(choose({'B': 1}, 'A', 0, 0))
        self.assertIsNone(choose({'B': 0}, 'A', 0, 0.2))
        self.assertIsNone(choose({'B': 1}, 'A', 0, 1))
        self.assertIsNone(choose({'B': 1}, 'A', 1, 2))
        self.assertIsNone(choose({'B': 1}, 'C', 1, 3))
        self.assertEqual(choose({'B': 1}, 'C', 1, 4), 'B')

    def test_all_off_never_cuts_to_idle(self):
        self.settings['idle_scene'] = 'Idle'
        choose = self.director.choose
        self.assertIsNone(choose({}, 'A', 0, 0))
        self.assertIsNone(choose({}, 'A', 0, 20))
        self.assertIsNone(choose({'A': 0}, 'A', 1, 21))
        self.assertEqual(choose({'A': 0}, 'A', 1, 31), 'Idle')


class DockTests(unittest.TestCase):
    def setUp(self):
        self.cameras = load_config(EXAMPLE)['camera']
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'test.roster.json'
        self.roster = Roster(self.cameras, self.path)

    def test_persistence_and_pending_cut(self):
        send = Mock()
        scene = self.cameras[0]['scene']
        original, _ = self.roster.snapshot()
        self.roster.set_enabled(scene, False)
        self.assertEqual(Roster(self.cameras, self.path).disabled, {scene})
        self.assertFalse(self.roster.switch(self.roster.revision, scene, send))
        self.roster.set_enabled(scene, True)
        self.assertFalse(self.roster.switch(original, scene, send))
        send.assert_not_called()
        self.assertTrue(self.roster.switch(self.roster.revision, scene, send))
        send.assert_called_once_with(scene)
        self.assertTrue(self.roster.status()['cameras'][0]['program'])

    def test_dock_get_and_toggle(self):
        server = start_dock(self.roster, port=0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = f'http://127.0.0.1:{server.server_port}'
        opener = build_opener(ProxyHandler({}))
        with opener.open(origin + '/', timeout=3) as response:
            self.assertIn(b'role="switch"', response.read())
        url = origin + '/roster'
        data = json.dumps({'scene': self.cameras[1]['scene'], 'enabled': False}).encode()
        headers = {'Content-Type': 'application/json', 'Origin': origin}
        with opener.open(Request(url, data=data, headers=headers), timeout=3) as response:
            self.assertFalse(json.load(response)['cameras'][1]['enabled'])
        with opener.open(url, timeout=3) as response:
            self.assertEqual(json.load(response), self.roster.status())
        with self.assertRaises(HTTPError) as err:
            opener.open(Request(url, data=data, headers={'Content-Type': 'application/json'}), timeout=3)
        self.assertEqual(err.exception.code, 403)
        err.exception.close()

    def test_invalid_selection_leaves_roster_unchanged(self):
        with self.assertRaises(ValueError):
            self.roster.set_enabled('Unknown', False)
        self.assertFalse(self.path.exists())
        self.assertFalse(self.roster.disabled)

    def test_duplicate_scene_rejected(self):
        config = self.path.with_suffix('.toml')
        config.write_text(EXAMPLE.read_text().replace('Camera B', 'Camera A'))
        with self.assertRaises(ValueError):
            load_config(config)
