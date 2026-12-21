"""Match history and leaderboard tests. Run with:  python -m unittest discover tests

Every test works on data files in a fresh temporary directory, never on a
real data file.
"""

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
import warnings
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import SaltyBet as B  # noqa: E402

try:
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Using `httpx`")
        from fastapi.testclient import TestClient
    from saltybet_web.app import GameSession, create_app
except ImportError:  # dev dependencies not installed
    TestClient = None


def record(name, bucks=1000, wins=0, losses=0):
    return {'name': name, 'wrestlebucks': bucks, 'wins': wins,
            'losses': losses}


class HistoryTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='saltybet_history_test_')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, 'saltybet_users.json')
        self.hpath = os.path.join(self.dir, 'saltybet_history.json')

    def write_users(self, users):
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump({u['name']: u for u in users}, f)

    def write_history(self, content):
        if not isinstance(content, str):
            content = json.dumps(content)
        with open(self.hpath, 'w', encoding='utf-8') as f:
            f.write(content)

    def history_disk(self):
        with open(self.hpath, encoding='utf-8') as f:
            return json.load(f)

    def users_disk(self):
        with open(self.path, encoding='utf-8') as f:
            return json.load(f)

    def make(self, path=None, **kw):
        sb = B.SaltyBet(data_file=path or self.path, **kw)
        self.addCleanup(sb.close)
        return sb

    def play(self, sb, wrestlers, bets, winner=None):
        """Set up a match, place ``bets`` {user: (wrestler, amount)}, then
        resolve it for ``winner`` (or cancel it if winner is None)."""
        kind = {2: 'One on One', 3: 'Triple Threat'}[len(wrestlers)]
        sb.setup_match(kind, wrestlers)
        for user, (w, amount) in bets.items():
            sb.place_bet(user, w, amount)
        if winner is None:
            sb.cancel_match()
            return None
        return sb.resolve_match(winner)


class RecordingTests(HistoryTest):

    def setUp(self):
        super().setUp()
        self.write_users([record('Eric'), record('Adam')])
        self.sb = self.make()

    def test_no_history_file_until_a_match_ends(self):
        self.assertEqual(self.sb.history_file, self.hpath)
        self.assertFalse(os.path.exists(self.hpath))
        self.assertEqual(self.sb.history.entries, [])

    def test_resolve_records_every_bet(self):
        out = self.play(self.sb, ['Rock', 'Mankind'],
                        {'Eric': ('Rock', 100), 'Adam': ('Mankind', 40)},
                        'Rock')
        self.assertTrue(out['saved'])
        self.assertTrue(out['history_saved'])
        data = self.history_disk()
        self.assertEqual(data['version'], 1)
        [entry] = data['matches']
        self.assertEqual(entry['id'], 1)
        self.assertRegex(entry['time'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
        self.assertEqual(entry['type'], 'One on One')
        self.assertEqual(entry['wrestlers'], ['Rock', 'Mankind'])
        self.assertEqual(entry['winner'], 'Rock')
        self.assertFalse(entry['cancelled'])
        self.assertEqual(entry['bets'], [
            {'user': 'Eric', 'wrestler': 'Rock', 'amount': 100,
             'payout': 200, 'net': 100},
            {'user': 'Adam', 'wrestler': 'Mankind', 'amount': 40,
             'payout': 0, 'net': -40},
        ])

    def test_no_balances_recorded(self):
        self.play(self.sb, ['Rock', 'Mankind'], {'Eric': ('Rock', 100)},
                  'Rock')
        text = open(self.hpath, encoding='utf-8').read()
        self.assertNotIn('balance', text)
        self.assertNotIn('wrestlebucks', text)

    def test_cancel_records_a_no_contest(self):
        self.play(self.sb, ['Rock', 'Mankind'], {'Eric': ('Rock', 100)})
        self.assertTrue(self.sb.last_history_saved)
        [entry] = self.history_disk()['matches']
        self.assertTrue(entry['cancelled'])
        self.assertIsNone(entry['winner'])
        self.assertEqual(entry['bets'], [
            {'user': 'Eric', 'wrestler': 'Rock', 'amount': 100,
             'payout': 100, 'net': 0}])

    def test_match_without_bets_is_recorded(self):
        self.play(self.sb, ['Rock', 'Mankind'], {}, 'Mankind')
        self.play(self.sb, ['Rock', 'Mankind'], {})
        self.assertEqual([e['bets'] for e in self.history_disk()['matches']],
                         [[], []])

    def test_cancel_without_match_or_on_shutdown_records_nothing(self):
        self.sb.cancel_match()
        self.sb.setup_match('One on One', ['Rock', 'Mankind'])
        self.sb.cancel_match(record=False)
        self.assertIsNone(self.sb.last_history_saved)
        self.assertFalse(os.path.exists(self.hpath))

    def test_manual_balance_edits_are_not_recorded(self):
        self.sb.set_balance('Eric', 5)
        self.assertFalse(os.path.exists(self.hpath))
        self.play(self.sb, ['Rock', 'Mankind'], {}, 'Rock')
        self.assertEqual(len(self.history_disk()['matches']), 1)

    def test_ids_increase_and_persist_across_restart(self):
        for winner in ('Rock', None, 'Mankind'):
            self.play(self.sb, ['Rock', 'Mankind'], {'Eric': ('Rock', 10)},
                      winner)
        self.sb.close()
        sb = self.make()
        self.assertEqual([e['id'] for e in sb.history.entries], [1, 2, 3])
        self.play(sb, ['Rock', 'Mankind'], {}, 'Rock')
        self.assertEqual([e['id'] for e in self.history_disk()['matches']],
                         [1, 2, 3, 4])
        self.assertTrue(os.path.exists(self.hpath + '.bak'))

    def test_users_file_format_unchanged(self):
        self.play(self.sb, ['Rock', 'Mankind'], {'Eric': ('Rock', 100)},
                  'Rock')
        self.assertEqual(self.users_disk(), {
            'Eric': record('Eric', 1100, wins=1), 'Adam': record('Adam')})

    def test_deleted_user_stays_in_history(self):
        self.play(self.sb, ['Rock', 'Mankind'], {'Adam': ('Rock', 100)},
                  'Mankind')
        self.assertTrue(self.sb.delete_user('Adam'))
        self.sb.close()
        sb = self.make()
        page = sb.history.page(user='adam')
        self.assertEqual(len(page['matches']), 1)
        self.assertEqual(page['matches'][0]['bets'][0]['user'], 'Adam')
        self.assertIn('Adam', sb.history.names()['users'])
        self.assertNotIn('Adam', [r['name'] for r in sb.leaderboard()])

    def test_stale_history_temp_files_are_removed_at_start(self):
        stale = self.hpath + '.abc123.tmp'
        with open(stale, 'w') as f:
            f.write('{')
        self.sb.close()
        self.make()
        self.assertFalse(os.path.exists(stale))


class HistoryFailureTests(HistoryTest):
    """A broken history never blocks betting, settling or the users file."""

    def setUp(self):
        super().setUp()
        self.write_users([record('Eric'), record('Adam')])

    def test_unwritable_history_does_not_break_settling(self):
        sb = self.make()
        os.mkdir(self.hpath)  # os.replace onto a directory fails
        out = self.play(sb, ['Rock', 'Mankind'], {'Eric': ('Rock', 100)},
                        'Rock')
        self.assertTrue(out['saved'])
        self.assertFalse(out['history_saved'])
        self.assertIn('Could not save the match history',
                      sb.history.last_save_error)
        self.assertEqual(self.users_disk()['Eric']['wrestlebucks'], 1100)
        self.assertIsNone(sb.current_match)
        # Cancel works too and the entries are kept for the next save.
        self.play(sb, ['Rock', 'Mankind'], {'Adam': ('Rock', 5)})
        self.assertFalse(sb.last_history_saved)
        self.assertEqual(len(sb.history.entries), 2)
        os.rmdir(self.hpath)
        self.play(sb, ['Rock', 'Mankind'], {}, 'Rock')
        self.assertTrue(sb.last_history_saved)
        self.assertIsNone(sb.history.last_save_error)
        self.assertEqual([e['id'] for e in self.history_disk()['matches']],
                         [1, 2, 3])

    def test_unexpected_history_error_does_not_break_settling(self):
        sb = self.make()
        with mock.patch.object(sb.history, 'add',
                               side_effect=RuntimeError('boom')):
            out = self.play(sb, ['Rock', 'Mankind'],
                            {'Eric': ('Rock', 100)}, 'Rock')
        self.assertTrue(out['saved'])
        self.assertFalse(out['history_saved'])
        self.assertIn('boom', sb.history.last_save_error)
        self.assertEqual(self.users_disk()['Eric']['wrestlebucks'], 1100)

    def test_users_save_happens_before_history(self):
        sb = self.make()
        order = []
        real_users, real_hist = sb.save_users_to_file, sb.history.save
        with mock.patch.object(sb, 'save_users_to_file', side_effect=lambda:
                               order.append('users') or real_users()), \
                mock.patch.object(sb.history, 'save', side_effect=lambda:
                                  order.append('history') or real_hist()):
            self.play(sb, ['Rock', 'Mankind'], {}, 'Rock')
        self.assertEqual(order, ['users', 'history'])

    def test_failed_users_save_defers_history(self):
        # P1: a match whose money was not saved is not in the history
        # either; it is written with the next users save that works.
        sb = self.make()
        with mock.patch.object(B, '_write_json_atomic',
                               side_effect=OSError('disk full')):
            out = self.play(sb, ['Rock', 'Mankind'],
                            {'Eric': ('Rock', 100)}, 'Rock')
        self.assertFalse(out['saved'])
        self.assertIsNone(out['history_saved'])
        self.assertFalse(os.path.exists(self.hpath))
        self.assertEqual(sb.history.entries, [])
        sb.add_user('Cara')  # the next save that works writes it
        self.assertEqual(self.users_disk()['Eric']['wrestlebucks'], 1100)
        matches = self.history_disk()['matches']
        self.assertEqual([b['net'] for b in matches[0]['bets']], [100])

    CORRUPT = {
        'truncated': '{"version": 1, "matches": [{"id": 1',
        'not_json_object': '[]',
        'wrong_version': json.dumps({'version': 9, 'matches': []}),
        'ids_not_increasing': json.dumps({'version': 1, 'matches': [
            {'id': 2, 'time': 't', 'type': 'One on One',
             'wrestlers': ['A', 'B'], 'winner': 'A', 'cancelled': False,
             'bets': []},
            {'id': 2, 'time': 't', 'type': 'One on One',
             'wrestlers': ['A', 'B'], 'winner': 'A', 'cancelled': False,
             'bets': []}]}),
        'winner_not_in_match': json.dumps({'version': 1, 'matches': [
            {'id': 1, 'time': 't', 'type': 'One on One',
             'wrestlers': ['A', 'B'], 'winner': 'C', 'cancelled': False,
             'bets': []}]}),
        'surrogate_wrestler': json.dumps({'version': 1, 'matches': [
            {'id': 1, 'time': 't', 'type': 'One on One',
             'wrestlers': ['A\ud800', 'B'], 'winner': 'B',
             'cancelled': False, 'bets': []}]}),
        'bad_stake': json.dumps({'version': 1, 'matches': [
            {'id': 1, 'time': 't', 'type': 'One on One',
             'wrestlers': ['A', 'B'], 'winner': 'B', 'cancelled': False,
             'bets': [{'user': 'Eric', 'wrestler': 'A', 'amount': True,
                       'payout': 0, 'net': -1}]}]}),
    }

    def test_corrupt_history_is_kept_and_never_overwritten(self):
        for label, content in self.CORRUPT.items():
            with self.subTest(label):
                for f in os.listdir(self.dir):
                    if 'history' in f:
                        os.remove(os.path.join(self.dir, f))
                self.write_history(content)
                sb = self.make()
                h = sb.history
                self.assertTrue(h.load_failed)
                self.assertTrue(h.load_error)
                self.assertTrue(h.can_start_over())
                with open(h.corrupt_backup, encoding='utf-8') as f:
                    self.assertEqual(f.read(), content)
                self.assertIn('.corrupt-', h.corrupt_backup)
                # Betting and settling go on; the users file is saved.
                out = self.play(sb, ['Rock', 'Mankind'],
                                {'Eric': ('Rock', 10)}, 'Rock')
                self.assertTrue(out['saved'])
                self.assertFalse(out['history_saved'])
                with open(self.hpath, encoding='utf-8') as f:
                    self.assertEqual(f.read(), content)
                sb.close()
                self.write_users([record('Eric'), record('Adam')])

    def test_start_over_keeps_this_sessions_matches(self):
        self.write_history('{oops')
        sb = self.make()
        self.play(sb, ['Rock', 'Mankind'], {}, 'Rock')
        self.assertTrue(sb.history.start_over())
        self.assertFalse(sb.history.load_failed)
        self.assertEqual(len(self.history_disk()['matches']), 1)
        with self.assertRaises(B.SaltyBetError):
            sb.history.start_over()  # nothing to start over from now

    def test_start_over_refused_without_backup_copy(self):
        self.write_history('{oops')
        with mock.patch.object(B, '_backup_corrupt', return_value=None):
            sb = self.make()
        self.assertFalse(sb.history.can_start_over())
        with self.assertRaises(B.SaltyBetError):
            sb.history.start_over()
        self.play(sb, ['Rock', 'Mankind'], {}, 'Rock')
        self.assertEqual(open(self.hpath).read(), '{oops')

    def test_corrupt_users_file_leaves_history_alone(self):
        sb = self.make()
        self.play(sb, ['Rock', 'Mankind'], {'Eric': ('Rock', 10)}, 'Rock')
        sb.close()
        with open(self.path, 'w') as f:
            f.write('{')
        sb = self.make()
        self.assertTrue(sb.load_failed)
        self.assertFalse(sb.history.load_failed)
        self.assertEqual(len(sb.history.entries), 1)


class LocationTests(HistoryTest):
    """The history goes next to whatever data file is used."""

    def test_history_name_for_data_file(self):
        x = os.path.join(os.sep, 'x')  # /x, or \\x on Windows
        for data, history in [('saltybet_users.json', 'saltybet_history.json'),
                              ('test.json', 'test_history.json'),
                              ('data', 'data_history.json')]:
            with self.subTest(data=data):
                self.assertEqual(B.history_file_for(os.path.join(x, data)),
                                 os.path.join(x, history))

    def test_custom_data_file_via_env(self):
        custom = os.path.join(self.dir, 'sub', 'mine.json')
        with mock.patch.dict(os.environ, {'SALTYBET_DATA_FILE': custom}), \
                mock.patch.object(B, 'legacy_data_files', return_value=[]):
            sb = B.SaltyBet()
        self.addCleanup(sb.close)
        sb.add_user('Eric')
        self.play(sb, ['Rock', 'Mankind'], {}, 'Rock')
        self.assertTrue(os.path.exists(
            os.path.join(self.dir, 'sub', 'mine_history.json')))
        self.assertFalse(os.path.exists(self.hpath))

    def test_per_user_default_dir(self):
        xdg = os.path.join(self.dir, 'xdg')
        env = {'XDG_DATA_HOME': xdg, 'HOME': self.dir}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(B, 'legacy_data_files', return_value=[]):
            os.environ.pop('SALTYBET_DATA_FILE', None)
            if sys.platform in ('win32', 'darwin'):
                self.skipTest('XDG location is Linux only')
            sb = B.SaltyBet()
            self.addCleanup(sb.close)
        sb.add_user('Eric')
        self.play(sb, ['Rock', 'Mankind'], {}, 'Rock')
        self.assertTrue(os.path.exists(
            os.path.join(xdg, 'saltybet', 'saltybet_history.json')))

    def test_two_data_files_in_one_folder_have_separate_histories(self):
        a = self.make(os.path.join(self.dir, 'a.json'))
        b = self.make(os.path.join(self.dir, 'b.json'))
        self.play(a, ['Rock', 'Mankind'], {}, 'Rock')
        self.assertEqual(len(b.history.entries), 0)
        self.assertTrue(os.path.exists(
            os.path.join(self.dir, 'a_history.json')))

    @unittest.skipIf(os.name == 'nt', 'symlinks need privileges on Windows')
    def test_symlinked_history_stays_a_symlink_and_keeps_mode(self):
        self.write_users([record('Eric')])
        real = os.path.join(self.dir, 'elsewhere', 'h.json')
        os.makedirs(os.path.dirname(real))
        with open(real, 'w') as f:
            json.dump({'version': 1, 'matches': []}, f)
        os.chmod(real, 0o640)
        os.symlink(real, self.hpath)
        sb = self.make()
        self.play(sb, ['Rock', 'Mankind'], {}, 'Rock')
        self.assertTrue(os.path.islink(self.hpath))
        self.assertEqual(len(self.history_disk()['matches']), 1)
        self.assertEqual(stat.S_IMODE(os.stat(real).st_mode), 0o640)

    @unittest.skipIf(os.name == 'nt', 'symlinks need privileges on Windows')
    def test_history_next_to_symlinked_data_file(self):
        real = os.path.join(self.dir, 'real', 'saltybet_users.json')
        os.makedirs(os.path.dirname(real))
        with open(real, 'w') as f:
            json.dump({'Eric': record('Eric')}, f)
        os.symlink(real, self.path)
        sb = self.make()
        self.play(sb, ['Rock', 'Mankind'], {'Eric': ('Rock', 5)}, 'Rock')
        self.assertTrue(os.path.islink(self.path))
        self.assertTrue(os.path.exists(self.hpath))  # next to the link

    @unittest.skipIf(os.name == 'nt', 'POSIX permissions')
    def test_new_history_gets_users_file_mode(self):
        self.write_users([record('Eric')])
        os.chmod(self.path, 0o600)
        sb = self.make()
        self.play(sb, ['Rock', 'Mankind'], {}, 'Rock')
        self.assertEqual(stat.S_IMODE(os.stat(self.hpath).st_mode), 0o600)


class PagingTests(HistoryTest):

    def setUp(self):
        super().setUp()
        self.write_users([record('Eric', 10**6), record('Zoë', 10**6)])
        self.sb = self.make()
        # 7 matches: Zoë bets on odd ones; wrestlers alternate.
        for i in range(7):
            ws = ['Kane', 'Édge'] if i % 2 else ['Sting', 'Vader']
            bets = {'Eric': (ws[0], 1)}
            if i % 2:
                bets['Zoë'] = (ws[1], 1)
            self.play(self.sb, ws, bets, ws[0] if i != 3 else None)

    def ids(self, page):
        return [m['id'] for m in page['matches']]

    def test_newest_first_with_before_cursor(self):
        h = self.sb.history
        p1 = h.page(limit=3)
        self.assertEqual(self.ids(p1), [7, 6, 5])
        self.assertEqual(p1['next_before'], 5)
        p2 = h.page(limit=3, before=p1['next_before'])
        self.assertEqual(self.ids(p2), [4, 3, 2])
        p3 = h.page(limit=3, before=p2['next_before'])
        self.assertEqual(self.ids(p3), [1])
        self.assertIsNone(p3['next_before'])
        exact = h.page(limit=7)
        self.assertEqual(len(exact['matches']), 7)
        self.assertIsNone(exact['next_before'])

    def test_cursor_is_stable_when_new_matches_arrive(self):
        p1 = self.sb.history.page(limit=3)
        self.play(self.sb, ['A', 'B'], {}, 'A')
        p2 = self.sb.history.page(limit=3, before=p1['next_before'])
        self.assertEqual(self.ids(p2), [4, 3, 2])

    def test_filters_fold_case_and_normalization(self):
        h = self.sb.history
        nfd_zoe = 'zoe\u0308'.upper()
        self.assertEqual(self.ids(h.page(user=nfd_zoe)), [6, 4, 2])
        self.assertEqual(self.ids(h.page(wrestler='e\u0301DGE')), [6, 4, 2])
        self.assertEqual(self.ids(h.page(wrestler='vader')), [7, 5, 3, 1])
        self.assertEqual(self.ids(h.page(user='eric', wrestler='KANE',
                                         limit=2)), [6, 4])
        self.assertEqual(h.page(user='nobody')['matches'], [])
        self.assertEqual(self.ids(h.page(user='zoë', limit=2, before=6)),
                         [4, 2])

    def test_limit_is_capped(self):
        self.assertEqual(len(self.sb.history.page(limit=0)['matches']), 1)
        with mock.patch.object(B, 'MAX_HISTORY_PAGE', 2):
            self.assertEqual(len(self.sb.history.page(limit=50)['matches']),
                             2)

    def test_page_is_a_copy(self):
        self.sb.history.page()['matches'][0]['bets'].clear()
        self.assertTrue(self.sb.history.entries[-1]['bets'])


class LeaderboardTests(HistoryTest):

    def setUp(self):
        super().setUp()
        # Counters from before history began: Adam has many old wins.
        self.write_users([record('Eric', 1000, 1, 1),
                          record('Adam', 500, 9, 1),
                          record('Cara', 2000, 0, 3)])
        self.sb = self.make()
        self.play(self.sb, ['A', 'B'], {'Eric': ('A', 300),
                                        'Adam': ('B', 100)}, 'A')
        self.play(self.sb, ['A', 'B'], {'Cara': ('A', 50)}, 'A')

    def names(self, order='wrestlebucks'):
        return [r['name'] for r in self.sb.leaderboard(order)]

    def test_orders(self):
        self.assertEqual(self.names(), ['Cara', 'Eric', 'Adam'])
        self.assertEqual(self.names('wins'), ['Adam', 'Eric', 'Cara'])
        self.assertEqual(self.names('win_rate'), ['Adam', 'Eric', 'Cara'])
        self.assertEqual(self.names('net_profit'), ['Eric', 'Cara', 'Adam'])
        with self.assertRaises(B.SaltyBetError):
            self.sb.leaderboard('losses_desc')

    def test_rows_use_counters_and_history(self):
        rows = {r['name']: r for r in self.sb.leaderboard()}
        self.assertEqual(rows['Adam'], {
            'name': 'Adam', 'wrestlebucks': 400, 'wins': 9, 'losses': 2,
            'win_rate': 81.8, 'net_profit': -100})
        self.assertEqual(rows['Eric']['net_profit'], 300)
        self.assertEqual(rows['Cara']['net_profit'], 50)

    def test_no_contest_counts_zero_and_deleted_users_leave(self):
        self.play(self.sb, ['A', 'B'], {'Eric': ('B', 100)})
        self.assertEqual({r['name']: r['net_profit']
                          for r in self.sb.leaderboard()}['Eric'], 300)
        self.sb.delete_user('Adam')
        self.assertNotIn('Adam', self.names())


@unittest.skipIf(TestClient is None, "web dependencies not installed "
                 "(pip install -e '.[dev]')")
class HistoryApiTests(HistoryTest):

    def client(self):
        session = GameSession(data_file=self.path)
        self.session = session
        self.addCleanup(session.close)
        c = TestClient(create_app(session=session),
                       base_url='http://127.0.0.1')
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def ok(self, r):
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def setUp(self):
        super().setUp()
        self.write_users([record('Eric'), record('Adam')])
        self.c = self.client()

    def match(self, wrestlers, bets, winner):
        self.ok(self.c.post('/api/match', json={
            'type': 'One on One', 'wrestlers': wrestlers}))
        for user, (w, amount) in bets.items():
            self.ok(self.c.put(f'/api/bets/{user}',
                               json={'wrestler': w, 'amount': amount}))
        if winner is None:
            return self.ok(self.c.post('/api/match/cancel'))
        return self.ok(self.c.post('/api/match/resolve',
                                   json={'winner': winner}))

    def test_resolve_and_cancel_report_history_saved(self):
        out = self.match(['Rock', 'Mankind'], {'Eric': ('Rock', 10)}, 'Rock')
        self.assertTrue(out['saved'])
        self.assertTrue(out['history_saved'])
        out = self.match(['Rock', 'Mankind'], {'Eric': ('Rock', 10)}, None)
        self.assertTrue(out['history_saved'])
        hist = out['state']['status']['history']
        self.assertEqual(hist['matches'], 2)
        self.assertEqual(hist['file'], self.hpath)

    def test_history_route_pages_and_filters(self):
        for i in range(5):
            ws = ['Kane', 'Edge'] if i % 2 else ['Sting', 'Vader']
            self.match(ws, {'Eric': (ws[0], 1)} if i < 4 else {}, ws[1])
        out = self.ok(self.c.get('/api/history?limit=2'))
        self.assertEqual([m['id'] for m in out['matches']], [5, 4])
        self.assertEqual(out['next_before'], 4)
        out = self.ok(self.c.get('/api/history', params={
            'limit': 2, 'before': out['next_before']}))
        self.assertEqual([m['id'] for m in out['matches']], [3, 2])
        out = self.ok(self.c.get('/api/history', params={'user': ' ERIC '}))
        self.assertEqual([m['id'] for m in out['matches']], [4, 3, 2, 1])
        self.assertEqual(out['filters'], {'user': 'ERIC', 'wrestler': None})
        out = self.ok(self.c.get('/api/history', params={'wrestler': 'kane'}))
        self.assertEqual([m['id'] for m in out['matches']], [4, 2])
        self.assertEqual(out['names'], {
            'users': ['Eric'], 'wrestlers': ['Edge', 'Kane', 'Sting',
                                             'Vader']})
        self.assertEqual(out['players'], ['Eric', 'Adam'])

    def test_history_route_rejects_bad_input(self):
        for params in ({'limit': 0}, {'limit': 1000}, {'before': 0},
                       {'limit': 'x'}):
            r = self.c.get('/api/history', params=params)
            self.assertEqual(r.status_code, 400, params)
        # Filters are not checked like new names (see
        # test_filter_by_names_only_old_files_hold): no match, no error.
        out = self.ok(self.c.get('/api/history', params={'user': 'a\u200bb'}))
        self.assertEqual(out['matches'], [])

    def test_empty_history(self):
        out = self.ok(self.c.get('/api/history'))
        self.assertEqual(out['matches'], [])
        self.assertIsNone(out['next_before'])
        self.assertEqual(out['history']['matches'], 0)

    def test_deleted_user_stays_in_history(self):
        self.match(['Rock', 'Mankind'], {'Adam': ('Rock', 10)}, 'Rock')
        self.ok(self.c.delete('/api/users/Adam'))
        out = self.ok(self.c.get('/api/history', params={'user': 'adam'}))
        self.assertEqual(out['matches'][0]['bets'][0]['user'], 'Adam')
        self.assertNotIn('Adam', out['players'])
        board = self.ok(self.c.get('/api/leaderboard'))
        self.assertEqual([r['name'] for r in board['rows']], ['Eric'])

    def test_leaderboard_route(self):
        self.match(['Rock', 'Mankind'], {'Eric': ('Rock', 10),
                                         'Adam': ('Rock', 500)}, 'Mankind')
        out = self.ok(self.c.get('/api/leaderboard'))
        self.assertEqual(out['order'], 'wrestlebucks')
        self.assertEqual([r['name'] for r in out['rows']], ['Eric', 'Adam'])
        self.assertIn('since match history started', out['net_profit_note'])
        self.assertIsNotNone(out['net_profit_since'])
        self.assertEqual(out['rows'][1]['net_profit'], -500)
        out = self.ok(self.c.get('/api/leaderboard?order=net_profit'))
        self.assertEqual([r['name'] for r in out['rows']], ['Eric', 'Adam'])
        r = self.c.get('/api/leaderboard?order=bogus')
        self.assertEqual(r.status_code, 400)

    def test_leaderboard_before_any_history(self):
        out = self.ok(self.c.get('/api/leaderboard'))
        self.assertIsNone(out['net_profit_since'])
        self.assertEqual({r['net_profit'] for r in out['rows']}, {0})

    def test_unwritable_history_reported_but_match_settles(self):
        os.mkdir(self.hpath)
        out = self.match(['Rock', 'Mankind'], {'Eric': ('Rock', 10)}, 'Rock')
        self.assertTrue(out['saved'])
        self.assertFalse(out['history_saved'])
        self.assertIn('Could not save the match history', out['history_error'])
        self.assertIn('Could not save the match history',
                      out['state']['status']['history']['last_save_error'])
        self.assertIsNone(out['state']['match'])
        self.assertEqual(self.users_disk()['Eric']['wrestlebucks'], 1010)
        out = self.match(['Rock', 'Mankind'], {}, None)
        self.assertFalse(out['history_saved'])

    def test_shutdown_with_open_match_records_nothing(self):
        self.ok(self.c.post('/api/match', json={
            'type': 'One on One', 'wrestlers': ['A', 'B']}))
        self.session.close()
        self.assertFalse(os.path.exists(self.hpath))

    def test_corrupt_history_and_start_over(self):
        self.session.close()
        self.write_history('{"version": 1, "matches": [')
        self.c = self.client()
        st = self.ok(self.c.get('/api/state'))['status']['history']
        self.assertTrue(st['load_failed'])
        self.assertTrue(st['can_start_over'])
        self.assertIn('.corrupt-', st['corrupt_backup'])
        out = self.match(['Rock', 'Mankind'], {'Eric': ('Rock', 10)}, 'Rock')
        self.assertTrue(out['saved'])
        self.assertFalse(out['history_saved'])
        r = self.c.post('/api/history/start-over', json={})
        self.assertEqual(r.status_code, 400)
        out = self.ok(self.c.post('/api/history/start-over',
                                  json={'confirm': True}))
        self.assertTrue(out['history_saved'])
        self.assertFalse(out['state']['status']['history']['load_failed'])
        self.assertEqual(len(self.history_disk()['matches']), 1)

    def test_history_routes_are_local_only(self):
        r = self.c.get('/api/history', headers={'host': 'evil.example'})
        self.assertEqual(r.status_code, 403)
        r = self.c.post('/api/history/start-over', json={'confirm': True},
                        headers={'origin': 'http://evil.example'})
        self.assertEqual(r.status_code, 403)
        r = self.c.get('/api/leaderboard')
        self.assertEqual(r.headers['x-frame-options'], 'DENY')


class SettledMoneyOnlyTests(HistoryTest):
    """P1: the history only holds matches whose money is in the users file."""

    def test_unloadable_users_file_records_nothing(self):
        # Adam's record is missing "losses", so the users file can't load.
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump({'Eric': record('Eric', 5000, wins=3),
                       'Adam': {'name': 'Adam', 'wrestlebucks': 1,
                                'wins': 0}}, f)
        sb = self.make()
        self.assertTrue(sb.load_failed)
        # Nothing can be played: it could never be saved (N6).
        with self.assertRaisesRegex(B.SaltyBetError, 'saving is disabled'):
            sb.add_user('Eric')
        with self.assertRaisesRegex(B.SaltyBetError, 'saving is disabled'):
            sb.setup_match('One on One', ['Rock', 'Mankind'])
        self.assertEqual(sb.users, {})
        self.assertIsNone(sb.current_match)
        self.assertFalse(os.path.exists(self.hpath))
        self.assertEqual(sb.history.net_profit(), {})
        # Starting over drops those users, and their matches with them.
        sb.start_over()
        sb.add_user('Eric')
        self.play(sb, ['Sting', 'Vader'], {}, 'Sting')
        matches = self.history_disk()['matches']
        self.assertEqual([(m['id'], m['wrestlers']) for m in matches],
                         [(1, ['Sting', 'Vader'])])
        self.assertEqual(sb.history.net_profit(), {})

    def test_unsaved_match_is_not_in_history_after_restart(self):
        self.write_users([record('Eric')])
        sb = self.make()
        with mock.patch.object(B, '_write_json_atomic',
                               side_effect=OSError('read-only')):
            out = self.play(sb, ['Rock', 'Mankind'],
                            {'Eric': ('Rock', 400)}, 'Rock')
        self.assertFalse(out['saved'])
        sb.close()
        sb = self.make()
        self.assertEqual(sb.users['Eric'].wrestlebucks, 1000)
        self.assertEqual(sb.history.entries, [])
        self.assertEqual(sb.leaderboard()[0]['net_profit'], 0)

    def test_order_kept_when_a_cancel_follows_an_unsaved_match(self):
        self.write_users([record('Eric')])
        sb = self.make()
        real = B._write_json_atomic
        calls = []

        def users_fail(path, *a, **kw):
            if path == self.path and not calls:
                calls.append(path)
                raise OSError('disk full')
            return real(path, *a, **kw)

        with mock.patch.object(B, '_write_json_atomic', users_fail):
            self.play(sb, ['Rock', 'Mankind'], {'Eric': ('Rock', 100)},
                      'Rock')
            self.play(sb, ['Kane', 'Edge'], {'Eric': ('Kane', 5)})  # cancel
            self.assertFalse(os.path.exists(self.hpath))
            out = self.play(sb, ['Sting', 'Vader'], {}, 'Sting')
        self.assertTrue(out['saved'])
        self.assertTrue(out['history_saved'])
        matches = self.history_disk()['matches']
        self.assertEqual([(m['id'], m['wrestlers'][0], m['cancelled'])
                          for m in matches],
                         [(1, 'Rock', False), (2, 'Kane', True),
                          (3, 'Sting', False)])
        self.assertEqual(sb.history.net_profit(), {'eric': 100})
        self.assertEqual(self.users_disk()['Eric']['wrestlebucks'], 1100)


class JoinerNameTests(HistoryTest):
    """P2: a name the app accepts always loads back from the history."""

    TRICKY = ['é‍　', 'Xé‍ ', 'Zoë‍ ',
              ' ‍é', 'é‍ ', '👨‍👩‍👧',
              ' Zoë ', 'é', 'A‍B', '　', 'Rock']

    def test_trailing_joiner_after_strip_is_rejected(self):
        for raw in ('é‍　', 'Xé‍ ', 'Zoë‍ '):
            with self.subTest(raw=raw):
                with self.assertRaises(B.SaltyBetError):
                    B.clean_name(raw)
        self.write_users([record('Zoë')])
        sb = self.make()
        with self.assertRaises(B.SaltyBetError):
            sb.add_user('Zoë‍ ')
        with self.assertRaises(B.SaltyBetError):
            sb.setup_match('One on One', ['é‍　', 'B'])

    def test_every_clean_name_passes_the_checks(self):
        for raw in self.TRICKY:
            with self.subTest(raw=raw):
                try:
                    name = B.clean_name(raw)
                except B.SaltyBetError:
                    continue
                self.assertIsNone(B.name_problem(name))

    def test_recorded_matches_always_load(self):
        self.write_users([record('Eric')])
        sb = self.make()
        accepted = []
        for raw in self.TRICKY:
            try:
                accepted.append(B.clean_name(raw))
            except B.SaltyBetError:
                pass
        for name in accepted:
            if B.name_key(name) != B.name_key('Rock'):
                self.play(sb, [name, 'Rock'], {'Eric': ('Rock', 1)}, name)
        sb.close()
        sb = self.make()
        self.assertFalse(sb.history.load_failed, sb.history.load_error)
        self.assertEqual(len(sb.history.entries), len(accepted) - 1)

    def test_history_with_trailing_joiner_name_still_loads(self):
        # Written by the first version with history, which accepted it.
        self.write_users([record('Eric')])
        self.write_history({'version': 1, 'matches': [
            {'id': 1, 'time': '2026-12-14T10:00:00Z', 'type': 'One on One',
             'wrestlers': ['é‍', 'B'], 'winner': 'é‍',
             'cancelled': False,
             'bets': [{'user': 'Eric', 'wrestler': 'é‍', 'amount': 5,
                       'payout': 10, 'net': 5}]}]})
        sb = self.make()
        self.assertFalse(sb.history.load_failed, sb.history.load_error)
        self.play(sb, ['Rock', 'Mankind'], {}, 'Rock')
        self.assertEqual(len(self.history_disk()['matches']), 2)


class BadJsonTests(HistoryTest):
    """P3: no history (or users) file contents can stop SaltyBet starting."""

    BAD = {
        'deep_nesting': '[' * 100000,
        'huge_number': '{"version": 1, "matches": [], "x": %s}' % ('9' * 5000),
    }

    def test_bad_history_is_corrupt_not_a_crash(self):
        for label, content in self.BAD.items():
            with self.subTest(label):
                for f in os.listdir(self.dir):
                    os.remove(os.path.join(self.dir, f))
                self.write_users([record('Eric')])
                self.write_history(content)
                sb = self.make()
                self.assertFalse(sb.load_failed)
                self.assertTrue(sb.history.load_failed)
                self.assertTrue(sb.history.can_start_over())
                with open(sb.history.corrupt_backup, encoding='utf-8') as f:
                    self.assertEqual(f.read(), content)
                out = self.play(sb, ['Rock', 'Mankind'],
                                {'Eric': ('Rock', 10)}, 'Rock')
                self.assertTrue(out['saved'])
                self.assertEqual(self.users_disk()['Eric']['wrestlebucks'],
                                 1010)
                sb.close()

    def test_bad_users_file_is_corrupt_not_a_crash(self):
        for label, content in self.BAD.items():
            with self.subTest(label):
                with open(self.path, 'w', encoding='utf-8') as f:
                    f.write(content)
                sb = self.make()
                self.assertTrue(sb.load_failed)
                self.assertTrue(sb.can_start_over())
                sb.close()

    def test_unexpected_history_error_only_turns_history_off(self):
        self.write_users([record('Eric')])
        with mock.patch.object(B.MatchHistory, 'load',
                               side_effect=RuntimeError('boom')):
            sb = self.make()
        self.assertTrue(sb.history.load_failed)
        self.assertTrue(sb.history.disabled)
        self.assertIn('boom', sb.history.load_error)
        self.assertFalse(sb.history.can_start_over())
        out = self.play(sb, ['Rock', 'Mankind'], {'Eric': ('Rock', 10)},
                        'Rock')
        self.assertTrue(out['saved'])
        self.assertFalse(out['history_saved'])

    @unittest.skipIf(TestClient is None, "fastapi/httpx not installed")
    def test_web_app_works_with_bad_history(self):
        self.write_users([record('Eric')])
        self.write_history(self.BAD['deep_nesting'])
        session = GameSession(data_file=self.path)
        self.addCleanup(session.close)
        c = TestClient(create_app(session=session),
                       base_url='http://127.0.0.1')
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        state = c.get('/api/state').json()
        self.assertTrue(state['status']['ready'], state)
        self.assertTrue(state['status']['history']['load_failed'])
        r = c.post('/api/match', json={'type': 'One on One',
                                       'wrestlers': ['Rock', 'Mankind']})
        self.assertEqual(r.status_code, 200, r.text)
        r = c.post('/api/match/resolve', json={'winner': 'Rock'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()['saved'])


class HistoryLockTests(HistoryTest):
    """P4: two data files that share one history can't both write it."""

    def test_aliased_data_files_do_not_lose_matches(self):
        other = os.path.join(self.dir, 'saltybet.json')
        self.assertEqual(B.history_file_for(other), self.hpath)
        self.write_users([record('Eric')])
        with open(other, 'w', encoding='utf-8') as f:
            json.dump({'Bob': record('Bob')}, f)
        a = self.make()
        b = self.make(other)
        self.assertFalse(a.history.load_failed)
        self.assertTrue(b.history.disabled)
        self.assertIn('in use by another running SaltyBet',
                      b.history.load_error)
        self.assertIn(self.hpath, b.history.load_error)
        self.assertFalse(b.history.can_start_over())
        with self.assertRaises(B.SaltyBetError):
            b.history.start_over()
        self.play(a, ['Rock', 'Mankind'], {'Eric': ('Rock', 1)}, 'Rock')
        out = self.play(b, ['Kane', 'Edge'], {'Bob': ('Kane', 1)}, 'Kane')
        self.assertTrue(out['saved'])
        self.assertFalse(out['history_saved'])
        self.play(a, ['Sting', 'Vader'], {'Eric': ('Sting', 1)}, 'Sting')
        users = [m['bets'][0]['user']
                 for m in self.history_disk()['matches']]
        self.assertEqual(users, ['Eric', 'Eric'])
        # b's users file was still saved.
        with open(other, encoding='utf-8') as f:
            self.assertEqual(json.load(f)['Bob']['wins'], 1)

    def test_history_lock_released_on_close(self):
        a = self.make()
        a.close()
        b = self.make(os.path.join(self.dir, 'saltybet.json'))
        self.assertFalse(b.history.load_failed)

    def users_file_named_like_a_history(self):
        # x.json's history is x_history.json, someone else's users file.
        x = os.path.join(self.dir, 'x.json')
        xh = os.path.join(self.dir, 'x_history.json')
        with open(xh, 'w', encoding='utf-8') as f:
            json.dump({'Bob': record('Bob')}, f)
        return x, xh

    def assert_never_used_as_history(self, sb, xh):
        self.assertTrue(sb.history.disabled)
        self.assertFalse(sb.history.can_start_over())
        with self.assertRaises(B.SaltyBetError):
            sb.history.start_over()
        out = self.play(sb, ['Rock', 'Mankind'], {}, 'Rock')
        self.assertFalse(out['history_saved'])
        self.assertEqual([f for f in os.listdir(self.dir) if '.corrupt-' in f],
                         [])
        with open(xh, encoding='utf-8') as f:
            self.assertEqual(json.load(f), {'Bob': record('Bob')})

    def test_users_file_named_like_a_history_users_file_first(self):
        x, xh = self.users_file_named_like_a_history()
        users_of_xh = self.make(xh)
        sb = self.make(x)
        self.assert_never_used_as_history(sb, xh)
        self.assertEqual(list(users_of_xh.users), ['Bob'])

    def test_users_file_named_like_a_history_history_owner_first(self):
        # Review of #7: x.json first used to offer "Start a new history",
        # which replaced Bob's users file, and blocked x_history.json.
        x, xh = self.users_file_named_like_a_history()
        sb = self.make(x)
        self.assertIn('users file', sb.history.load_error)
        self.assert_never_used_as_history(sb, xh)
        users_of_xh = self.make(xh)  # starts while x.json runs
        self.assertFalse(users_of_xh.load_failed)
        users_of_xh.add_user('Cara')
        with open(xh, encoding='utf-8') as f:
            self.assertEqual(sorted(json.load(f)), ['Bob', 'Cara'])

    def test_data_file_in_use_as_a_history_is_refused(self):
        x = os.path.join(self.dir, 'x.json')
        xh = os.path.join(self.dir, 'x_history.json')
        sb = self.make(x)
        self.play(sb, ['Rock', 'Mankind'], {}, 'Rock')  # writes x_history
        with self.assertRaises(B.AlreadyRunningError) as cm:
            B.SaltyBet(data_file=xh)
        self.assertIn('match history of another running SaltyBet',
                      str(cm.exception))
        self.assertEqual(len(self.history_disk_at(xh)['matches']), 1)
        sb.close()
        self.make(xh).close()  # free once x.json is closed

    def history_disk_at(self, path):
        with open(path, encoding='utf-8') as f:
            return json.load(f)

    def test_other_instances_history_temp_files_are_kept(self):
        a = self.make()
        busy = self.hpath + '.inflight.tmp'
        with open(busy, 'w') as f:
            f.write('{')
        self.make(os.path.join(self.dir, 'saltybet.json'))
        self.assertTrue(os.path.exists(busy))
        a.close()


class ReviewFollowUpTests(HistoryTest):
    """Review of #7: old names, deferred flushes and partial failures."""

    def setUp(self):
        super().setUp()
        self.write_users([record('Eric'), record('Old​Timer')])

    def entry(self, eid, wrestlers, user='Eric'):
        return {'id': eid, 'time': '2026-12-14T10:00:00Z',
                'type': 'One on One', 'wrestlers': wrestlers,
                'winner': wrestlers[0], 'cancelled': False,
                'bets': [{'user': user, 'wrestler': wrestlers[0],
                          'amount': 5, 'payout': 10, 'net': 5}]}

    def test_invisible_or_multiline_names_are_still_corrupt(self):
        for bad in ('​', ' ​‍ ', 'A\nB', 'A B', 'A\x00'):
            with self.subTest(bad=bad):
                for f in os.listdir(self.dir):
                    if 'history' in f:
                        os.remove(os.path.join(self.dir, f))
                self.write_history({'version': 1, 'matches': [
                    self.entry(1, [bad, 'B'])]})
                sb = self.make()
                self.assertTrue(sb.history.load_failed)
                self.assertTrue(sb.history.can_start_over())
                sb.close()

    def test_names_only_old_files_hold_still_load(self):
        for ok in ('é‍', 'Old​Timer', '👨‍👩‍👧',
                   'Rey Jr'):
            with self.subTest(ok=ok):
                for f in os.listdir(self.dir):
                    if 'history' in f:
                        os.remove(os.path.join(self.dir, f))
                self.write_history({'version': 1, 'matches': [
                    self.entry(1, [ok, 'B'])]})
                sb = self.make()
                self.assertFalse(sb.history.load_failed,
                                 sb.history.load_error)
                sb.close()

    @unittest.skipIf(TestClient is None, "fastapi/httpx not installed")
    def test_filter_by_names_only_old_files_hold(self):
        self.write_history({'version': 1, 'matches': [
            self.entry(1, ['é‍', 'B']),
            self.entry(2, ['Rock', 'Kane'], user='Old​Timer'),
            self.entry(3, ['Sting', 'Vader'])]})
        session = GameSession(data_file=self.path)
        self.addCleanup(session.close)
        c = TestClient(create_app(session=session),
                       base_url='http://127.0.0.1')
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        names = c.get('/api/history').json()['names']
        for user in names['users']:
            r = c.get('/api/history', params={'user': user})
            self.assertEqual(r.status_code, 200, (user, r.text))
            self.assertTrue(r.json()['matches'], user)
        for wrestler in names['wrestlers']:
            r = c.get('/api/history', params={'wrestler': wrestler})
            self.assertEqual(r.status_code, 200, (wrestler, r.text))
            self.assertTrue(r.json()['matches'], wrestler)
        r = c.get('/api/history', params={'wrestler': ' É‍ '})
        self.assertEqual([m['id'] for m in r.json()['matches']], [1])
        r = c.get('/api/history', params={'user': 'old​timer'})
        self.assertEqual([m['id'] for m in r.json()['matches']], [2])

    def defer(self, sb, *matches):
        """Play ``matches`` while the users file can't be saved."""
        with mock.patch.object(B, '_write_json_atomic',
                               side_effect=OSError('disk full')):
            for wrestlers in matches:
                out = self.play(sb, wrestlers, {'Eric': (wrestlers[0], 10)},
                                wrestlers[0])
                self.assertFalse(out['saved'])

    def test_history_save_failing_during_a_deferred_flush(self):
        sb = self.make()
        self.defer(sb, ['Rock', 'Mankind'])
        os.mkdir(self.hpath)  # the history can't be written
        name, saved = sb.add_user('Cara')
        self.assertTrue(saved)
        self.assertIs(sb.last_history_saved, False)
        self.assertIn('Could not save the match history',
                      sb.history.last_save_error)
        self.assertEqual(len(sb.history.entries), 1)  # kept for next save
        sb.set_balance('Cara', 6)  # retried, still failing
        self.assertIs(sb.last_history_saved, False)
        os.rmdir(self.hpath)
        # The next users save writes it, no new match needed, so closing
        # now loses nothing.
        sb.set_balance('Cara', 7)
        self.assertIs(sb.last_history_saved, True)
        self.assertIsNone(sb.history.last_save_error)
        sb.close()
        self.assertEqual(len(self.history_disk()['matches']), 1)
        sb = self.make()
        self.assertEqual(sb.history.net_profit(), {'eric': 10})
        sb.set_balance('Cara', 8)
        self.assertIsNone(sb.last_history_saved)  # nothing was waiting

    @unittest.skipIf(TestClient is None, "fastapi/httpx not installed")
    def test_deferred_flush_failure_is_in_the_reply(self):
        session = GameSession(data_file=self.path)
        self.addCleanup(session.close)
        c = TestClient(create_app(session=session),
                       base_url='http://127.0.0.1')
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        self.defer(session.game, ['Rock', 'Mankind'])
        os.mkdir(self.hpath)
        r = c.post('/api/users', json={'name': 'Cara'})
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        self.assertTrue(out['saved'])
        self.assertIs(out['history_saved'], False)
        self.assertIn('Could not save the match history',
                      out['history_error'])
        out = c.put('/api/balances/Cara', json={'amount': 6}).json()
        self.assertIs(out['history_saved'], False)  # retried, still failing
        os.rmdir(self.hpath)
        out = c.put('/api/balances/Cara', json={'amount': 5}).json()
        self.assertIs(out['history_saved'], True)
        out = c.put('/api/balances/Cara', json={'amount': 4}).json()
        self.assertNotIn('history_saved', out)  # nothing was waiting

    def test_add_raising_mid_flush_keeps_the_rest_waiting(self):
        sb = self.make()
        self.defer(sb, ['Rock', 'Mankind'], ['Kane', 'Edge'],
                   ['Sting', 'Vader'])
        real_add = sb.history.add
        calls = []

        def add(**kw):
            calls.append(kw['match']['wrestlers'][0])
            if len(calls) == 2:
                raise RuntimeError('boom')
            return real_add(**kw)

        with mock.patch.object(sb.history, 'add', side_effect=add):
            sb.add_user('Cara')
        self.assertIs(sb.last_history_saved, False)
        self.assertIn('boom', sb.history.last_save_error)
        self.assertEqual(
            [m['wrestlers'][0] for m in self.history_disk()['matches']],
            ['Rock'])
        sb.set_balance('Cara', 5)  # the next save writes the other two
        self.assertIs(sb.last_history_saved, True)
        self.assertEqual(
            [(m['id'], m['wrestlers'][0])
             for m in self.history_disk()['matches']],
            [(1, 'Rock'), (2, 'Kane'), (3, 'Sting')])
        self.assertEqual(sb.history.net_profit(), {'eric': 30})


class SecondReviewTests(HistoryTest):
    """Re-review of #7 at 05048cb."""

    def setUp(self):
        super().setUp()
        self.write_users([record('Eric')])

    def test_undecodable_history_is_corrupt_with_start_over(self):
        with open(self.hpath, 'wb') as f:
            f.write(b'\xff\xfe')
        sb = self.make()
        self.assertTrue(sb.history.load_failed)
        self.assertFalse(sb.history.disabled)
        self.assertIn('utf-8', sb.history.load_error)
        self.assertTrue(sb.history.can_start_over())
        with open(sb.history.corrupt_backup, 'rb') as f:
            self.assertEqual(f.read(), b'\xff\xfe')

    def test_unreadable_history_is_corrupt_not_disabled(self):
        self.write_history({'version': 1, 'matches': []})
        real_open = open

        def failing_open(path, *a, **kw):
            if str(path) == self.hpath:
                raise PermissionError(13, 'Permission denied', path)
            return real_open(path, *a, **kw)

        with mock.patch('builtins.open', failing_open):
            sb = self.make()
        self.assertTrue(sb.history.load_failed)
        self.assertFalse(sb.history.disabled)
        self.assertIn('Permission denied', sb.history.load_error)

    def test_invalid_waiting_match_is_skipped_not_blocking(self):
        sb = self.make()
        with mock.patch.object(B, '_write_json_atomic',
                               side_effect=OSError('disk full')):
            self.play(sb, ['Rock', 'Mankind'], {'Eric': ('Rock', 10)},
                      'Rock')
            self.play(sb, ['Kane', 'Edge'], {'Eric': ('Kane', 10)}, 'Kane')
        # The first waiting match got broken (e.g. by a bug): the history
        # could never load it, so it must not be written or block others.
        sb._pending_history[0]['match'] = {'type': 'One on One',
                                           'wrestlers': ['A\n', 'B']}
        sb.add_user('Cara')
        self.assertIs(sb.last_history_saved, False)
        self.assertIn("invalid wrestler name", sb.history.last_save_error)
        self.assertEqual(sb._pending_history, [])
        self.assertEqual(
            [(m['id'], m['wrestlers'][0])
             for m in self.history_disk()['matches']], [(1, 'Kane')])
        sb.set_balance('Cara', 5)  # no warning on every later save
        self.assertIsNone(sb.last_history_saved)
        sb.close()
        self.assertFalse(self.make().history.load_failed)

    def test_add_refuses_entries_the_loader_would_reject(self):
        sb = self.make()
        with self.assertRaises(B.DataFileError):
            sb.history.add({'type': 'One on One', 'wrestlers': ['A', 'a']},
                           'A', [])
        with self.assertRaises(B.DataFileError):
            sb.history.add({'type': 'One on One'}, 'A', [])  # no wrestlers
        self.assertEqual(sb.history.entries, [])
        self.assertFalse(sb.history.unsaved)

    @unittest.skipIf(TestClient is None, "fastapi/httpx not installed")
    def test_filters_have_a_generous_length_cap(self):
        session = GameSession(data_file=self.path)
        self.addCleanup(session.close)
        c = TestClient(create_app(session=session),
                       base_url='http://127.0.0.1')
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        for key in ('user', 'wrestler'):
            r = c.get('/api/history', params={key: 'x' * 1000})
            self.assertEqual(r.status_code, 200, r.text)
            r = c.get('/api/history', params={key: 'x' * 1001})
            self.assertEqual(r.status_code, 400, r.text)


@unittest.skipIf(TestClient is None, "fastapi/httpx not installed")
class CloseRetryTests(HistoryTest):
    """P5 (B): closing retries matches the history doesn't have yet."""

    def setUp(self):
        super().setUp()
        self.write_users([record('Eric')])

    def session(self):
        session = GameSession(data_file=self.path)
        self.addCleanup(session.close)
        return session

    def test_close_writes_a_match_whose_history_save_failed(self):
        session = self.session()
        os.mkdir(self.hpath)  # the history can't be written for now
        out = self.play(session.game, ['Rock', 'Mankind'],
                        {'Eric': ('Rock', 100)}, 'Rock')
        self.assertTrue(out['saved'])
        self.assertFalse(out['history_saved'])
        self.assertTrue(session.game.history.unsaved)
        os.rmdir(self.hpath)
        session.close()
        self.assertEqual([(m['id'], m['winner'])
                          for m in self.history_disk()['matches']],
                         [(1, 'Rock')])
        sb = self.make()
        self.assertEqual(sb.leaderboard()[0]['net_profit'], 100)

    def test_close_saves_matches_waiting_for_the_users_file(self):
        session = self.session()
        with mock.patch.object(B, '_write_json_atomic',
                               side_effect=OSError('disk full')):
            out = self.play(session.game, ['Rock', 'Mankind'],
                            {'Eric': ('Rock', 100)}, 'Mankind')
        self.assertFalse(out['saved'])
        self.assertEqual(len(session.game._pending_history), 1)
        session.close()
        self.assertEqual(self.users_disk()['Eric']['wrestlebucks'], 900)
        self.assertEqual([m['winner'] for m in self.history_disk()['matches']],
                         ['Mankind'])
        sb = self.make()
        self.assertEqual(sb.leaderboard()[0]['net_profit'], -100)

    def test_failed_users_save_at_close_still_retries_older_matches(self):
        session = self.session()
        os.mkdir(self.hpath)  # history save fails, money is saved
        out = self.play(session.game, ['Rock', 'Mankind'],
                        {'Eric': ('Rock', 100)}, 'Rock')
        self.assertTrue(out['saved'])
        self.assertFalse(out['history_saved'])
        os.rmdir(self.hpath)
        real_write = B._write_json_atomic

        def users_fail(path, *a, **kw):
            if os.path.abspath(path) == os.path.abspath(self.path):
                raise OSError('disk full')
            return real_write(path, *a, **kw)

        with mock.patch.object(B, '_write_json_atomic', users_fail):
            out = self.play(session.game, ['Kane', 'Edge'],
                            {'Eric': ('Kane', 50)}, 'Kane')
            self.assertFalse(out['saved'])
            with mock.patch('builtins.print') as printed:
                self.assertFalse(session.game.save_history_before_close())
                session.close()
        self.assertIsNone(session.game)
        self.assertIn('not saved to the match history',
                      ' '.join(str(c) for c in printed.call_args_list))
        # Match 1 (money saved) is in the history; match 2 is in neither.
        self.assertEqual([(m['id'], m['winner'])
                          for m in self.history_disk()['matches']],
                         [(1, 'Rock')])
        self.assertEqual(self.users_disk()['Eric']['wrestlebucks'], 1100)

    def test_failed_retry_is_logged_and_close_still_works(self):
        session = self.session()
        os.mkdir(self.hpath)
        self.play(session.game, ['Rock', 'Mankind'],
                  {'Eric': ('Rock', 100)}, 'Rock')
        session.game.setup_match('One on One', ['Kane', 'Edge'])
        with mock.patch('builtins.print') as printed:
            session.close()
        self.assertIsNone(session.game)
        logged = ' '.join(str(c) for c in printed.call_args_list)
        self.assertIn('could not be saved to the match history', logged)
        self.assertTrue(os.path.isdir(self.hpath))
        os.rmdir(self.hpath)
        self.make()  # the lock was released

    def test_unexpected_error_never_blocks_close(self):
        session = self.session()
        with mock.patch.object(B.SaltyBet, '_flush_pending_history',
                               side_effect=RuntimeError('boom')), \
                mock.patch('builtins.print'):
            session.game.history.unsaved = True
            session.close()
        self.assertIsNone(session.game)
        self.make()

    def test_close_writes_nothing_while_users_file_is_unloadable(self):
        with open(self.path, 'w', encoding='utf-8') as f:
            f.write('{"Eric": ')
        session = self.session()
        self.assertTrue(session.game.load_failed)
        session.close()
        self.assertIsNone(session.game)
        self.assertFalse(os.path.exists(self.hpath))
        with open(self.path, encoding='utf-8') as f:
            self.assertEqual(f.read(), '{"Eric": ')


class LoadFailedBlocksPlayTests(HistoryTest):
    """N6: nothing is played while the users file can't be loaded."""

    def setUp(self):
        super().setUp()
        with open(self.path, 'w', encoding='utf-8') as f:
            f.write('{"Eric": ')

    def assertBlocked(self, call, *args, **kw):
        with self.assertRaisesRegex(B.SaltyBetError,
                                    'could not be loaded.*Start over'):
            call(*args, **kw)

    def test_everything_that_changes_users_or_money_is_refused(self):
        sb = self.make()
        self.assertTrue(sb.load_failed)
        self.assertIn('Start over', sb.play_blocked())
        self.assertBlocked(sb.add_user, 'Eric')
        self.assertBlocked(sb.setup_match, 'One on One', ['Rock', 'Mankind'])
        self.assertEqual(sb.users, {})
        self.assertIsNone(sb.current_match)
        # A match and user that somehow exist can't be played either.
        sb.users['Eric'] = B.User('Eric')
        sb.current_match = {'type': 'One on One',
                            'wrestlers': ['Rock', 'Mankind']}
        self.assertBlocked(sb.place_bet, 'Eric', 'Rock', 10)
        sb.bets['Eric'] = {'wrestler': 'Rock', 'amount': 10}
        self.assertBlocked(sb.resolve_match, 'Rock')
        self.assertBlocked(sb.cancel_match)
        del sb.bets['Eric']
        self.assertBlocked(sb.set_balance, 'Eric', 5)
        self.assertBlocked(sb.delete_user, 'Eric')
        self.assertEqual(sb.users['Eric'].wrestlebucks, 1000)
        self.assertIsNotNone(sb.current_match)
        self.assertEqual(sb.history.entries, [])
        sb.cancel_match(record=False)  # closing always works
        self.assertIsNone(sb.current_match)
        self.assertFalse(os.path.exists(self.hpath))

    def test_start_over_unblocks(self):
        sb = self.make()
        sb.start_over()
        self.assertIsNone(sb.play_blocked())
        self.assertEqual(sb.add_user('Eric'), ('Eric', True))
        out = self.play(sb, ['Rock', 'Mankind'], {'Eric': ('Rock', 10)},
                        'Rock')
        self.assertTrue(out['saved'])
        self.assertTrue(out['history_saved'])

    def test_without_a_backup_the_reason_says_to_restart(self):
        with mock.patch.object(B.SaltyBet, '_backup_corrupt_file',
                               return_value=None):
            sb = self.make()
        self.assertNotIn('Start over', sb.play_blocked())
        with self.assertRaisesRegex(B.SaltyBetError, 'restart'):
            sb.add_user('Eric')

    @unittest.skipIf(TestClient is None, "fastapi/httpx not installed")
    def test_api_refuses_with_the_reason(self):
        session = GameSession(data_file=self.path)
        self.addCleanup(session.close)
        c = TestClient(create_app(session=session),
                       base_url='http://127.0.0.1')
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        status = c.get('/api/state').json()['status']
        reason = status['play_blocked']
        self.assertIn('could not be loaded', reason)
        for method, url, body in [
                ('POST', '/api/users', {'name': 'Cara'}),
                ('POST', '/api/match', {'type': 'One on One',
                                        'wrestlers': ['Rock', 'Mankind']})]:
            r = c.request(method, url, json=body)
            self.assertEqual(r.status_code, 400, r.text)
            self.assertEqual(r.json()['detail'], reason)
            self.assertEqual(r.json()['state']['users'], [])
            self.assertIsNone(r.json()['state']['match'])
        # A user, match and bet that somehow exist can't be played either.
        g = session.game
        g.users['Eric'] = B.User('Eric')
        g.current_match = {'type': 'One on One',
                           'wrestlers': ['Rock', 'Mankind']}
        g.bets['Adam'] = {'wrestler': 'Rock', 'amount': 10}
        g.users['Adam'] = B.User('Adam')
        for method, url, body in [
                ('PUT', '/api/bets/Eric', {'wrestler': 'Rock', 'amount': 10}),
                ('POST', '/api/match/resolve', {'winner': 'Rock'}),
                ('POST', '/api/match/cancel', None),
                ('PUT', '/api/balances/Eric', {'amount': 5}),
                ('DELETE', '/api/users/Eric', None)]:
            r = c.request(method, url, json=body)
            self.assertEqual(r.status_code, 400, (url, r.text))
            self.assertEqual(r.json()['detail'], reason, url)
        self.assertEqual(g.users['Eric'].wrestlebucks, 1000)
        self.assertEqual(g.users['Adam'].wrestlebucks, 1000)
        self.assertNotIn('Eric', g.bets)
        self.assertIsNotNone(g.current_match)
        self.assertEqual(g.history.entries, [])
        g.users = {}
        g.current_match = None
        g.bets = {}
        r = c.post('/api/session/start-over', json={'confirm': True})
        self.assertIsNone(r.json()['state']['status']['play_blocked'])
        r = c.post('/api/users', json={'name': 'Cara'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()['saved'])


if __name__ == '__main__':
    unittest.main()
