"""Backend tests for SaltyBet. Run with:  python -m unittest discover tests

Every test works on a data file in a fresh temporary directory, never on a
real data file.
"""

import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import SaltyBet as B  # noqa: E402


def record(name, bucks=1000, wins=0, losses=0):
    return {'name': name, 'wrestlebucks': bucks, 'wins': wins,
            'losses': losses}


class TempDirTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='saltybet_test_')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, 'users.json')
        self.instances = []

    def write(self, content):
        if isinstance(content, (dict, list)):
            content = json.dumps(content)
        if isinstance(content, str):
            content = content.encode('utf-8')
        with open(self.path, 'wb') as f:
            f.write(content)

    def disk(self):
        with open(self.path, encoding='utf-8') as f:
            return json.load(f)

    def make(self, **kw):
        sb = B.SaltyBet(data_file=self.path, **kw)
        self.instances.append(sb)
        close = getattr(sb, 'close', None)
        if close:
            self.addCleanup(close)
        return sb


class LoadAndSaveTests(TempDirTest):
    """B1, B5, B10, B12."""

    BAD_FILES = {
        'truncated': '{"Eric": {"name": "Eric", "wrestlebucks": 1310, '
                     '"wins": 3, "losses": 2}, "Adam": {"na',
        'empty': '',
        'top_level_list': '[1, 2]',
        'missing_field': json.dumps({
            'Eric': record('Eric'),
            'Adam': {'name': 'Adam', 'wrestlebucks': 796, 'wins': 2},
            'Cara': record('Cara')}),
        'string_balance': json.dumps({'Eric': record('Eric', bucks='1000')}),
        'float_balance': json.dumps({'Eric': record('Eric', bucks=0.1)}),
        'negative_balance': json.dumps({'Eric': record('Eric', bucks=-5)}),
        'bool_wins': json.dumps({'Eric': record('Eric', wins=True)}),
        'key_name_mismatch': json.dumps({'Eric': record('Bob')}),
        'duplicate_key': '{"Eric": %s, "Eric": %s}' % (
            json.dumps(record('Eric')), json.dumps(record('Eric', 5))),
        'not_utf8': b'{"\xff": 1}',
    }

    def test_valid_file_loads(self):
        self.write({'Eric': record('Eric', 1310, 3, 2), 'Adam': record('Adam')})
        sb = self.make()
        self.assertFalse(sb.load_failed)
        self.assertEqual(sorted(sb.users), ['Adam', 'Eric'])
        self.assertEqual(sb.users['Eric'].wrestlebucks, 1310)

    def test_missing_file_starts_fresh_and_can_save(self):
        sb = self.make()
        self.assertFalse(sb.load_failed)
        self.assertEqual(sb.users, {})
        self.assertTrue(sb.save_users_to_file())
        self.assertEqual(self.disk(), {})

    def test_bad_files_never_get_overwritten(self):
        for label, content in self.BAD_FILES.items():
            with self.subTest(label):
                for f in glob.glob(self.path + '*'):
                    os.remove(f)
                self.write(content)
                with open(self.path, 'rb') as f:
                    original = f.read()
                sb = self.make()
                self.assertTrue(sb.load_failed)
                self.assertTrue(sb.load_error)
                # All or nothing: no partially loaded users.
                self.assertEqual(sb.users, {})
                # A copy of the bad file is kept.
                self.assertTrue(sb.corrupt_backup)
                self.assertIn('.corrupt-', sb.corrupt_backup)
                with open(sb.corrupt_backup, 'rb') as f:
                    self.assertEqual(f.read(), original)
                # Saving is blocked, so the original survives.
                self.assertFalse(sb.save_users_to_file())
                self.assertIn('disabled', sb.last_save_error)
                with open(self.path, 'rb') as f:
                    self.assertEqual(f.read(), original)
                if hasattr(sb, 'close'):
                    sb.close()

    def test_acknowledge_load_failure_allows_saving(self):
        self.write('{"Eric": ')
        sb = self.make()
        self.assertTrue(sb.load_failed)
        sb.acknowledge_load_failure()
        sb.users['Zed'] = B.User('Zed')
        self.assertTrue(sb.save_users_to_file())
        self.assertEqual(list(self.disk()), ['Zed'])
        self.assertTrue(os.path.exists(sb.corrupt_backup))

    def test_save_round_trip_and_bak(self):
        self.write({'Eric': record('Eric')})
        sb = self.make()
        sb.users['Eric'].wrestlebucks = 42
        self.assertTrue(sb.save_users_to_file())
        self.assertEqual(self.disk()['Eric']['wrestlebucks'], 42)
        with open(self.path + '.bak') as f:
            self.assertEqual(json.load(f)['Eric']['wrestlebucks'], 1000)
        self.assertFalse(os.path.exists(self.path + '.tmp'))

    def test_interrupted_save_leaves_old_file_intact(self):
        self.write({'Eric': record('Eric'), 'Adam': record('Adam')})
        sb = self.make()
        sb.users['Eric'].wrestlebucks = 5

        def boom(obj, f, **kw):
            f.write(json.dumps(obj, **kw)[:40])
            raise KeyboardInterrupt

        with mock.patch.object(B.json, 'dump', boom):
            with self.assertRaises(KeyboardInterrupt):
                sb.save_users_to_file()
        self.assertEqual(self.disk()['Eric']['wrestlebucks'], 1000)
        self.assertFalse(os.path.exists(self.path + '.tmp'))

        def fail(obj, f, **kw):
            f.write('{"half')
            raise OSError('disk full')

        with mock.patch.object(B.json, 'dump', fail):
            self.assertFalse(sb.save_users_to_file())
        self.assertIn('disk full', sb.last_save_error)
        self.assertEqual(sorted(self.disk()), ['Adam', 'Eric'])

    def test_sigkill_during_save_leaves_valid_file(self):
        self.write({'Eric': record('Eric')})
        code = (
            'import sys; sys.path.insert(0, %r); sys.dont_write_bytecode = True\n'
            'import SaltyBet as B\n'
            'sb = B.SaltyBet(data_file=%r)\n'
            'for i in range(200000): sb.users[f"u{i}"] = B.User(f"u{i}")\n'
            'print("go", flush=True)\n'
            'sb.save_users_to_file()\n' % (ROOT, self.path))
        proc = subprocess.Popen([sys.executable, '-c', code],
                                stdout=subprocess.PIPE, text=True)
        proc.stdout.readline()
        import time
        time.sleep(0.15)
        proc.kill()
        proc.wait()
        proc.stdout.close()
        data = self.disk()  # must still parse
        self.assertIn('Eric', data)


if __name__ == '__main__':
    unittest.main()
