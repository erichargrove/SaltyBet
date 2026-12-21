"""API tests for the SaltyBet web service. Run with:  python -m unittest discover tests

Needs the dev dependencies (pip install -e ".[dev]"). Every test works on a
data file in a fresh temporary directory, never on a real data file.
"""

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import warnings
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import SaltyBet as B  # noqa: E402

try:
    with warnings.catch_warnings():
        # Newer Starlette suggests httpx2 for its test client; httpx works.
        warnings.filterwarnings("ignore", message="Using `httpx`")
        from fastapi.testclient import TestClient
    from saltybet_web import __main__ as web_main
    from saltybet_web.app import GameSession, create_app
except ImportError as e:  # dev dependencies not installed
    TestClient = None
    IMPORT_ERROR = e


def record(name, bucks=1000, wins=0, losses=0):
    return {'name': name, 'wrestlebucks': bucks, 'wins': wins,
            'losses': losses}


@unittest.skipIf(TestClient is None, "web dependencies not installed "
                 "(pip install -e '.[dev]')")
class WebTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='saltybet_web_test_')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, 'users.json')

    def write(self, content):
        if isinstance(content, (dict, list)):
            content = json.dumps(content)
        with open(self.path, 'w', encoding='utf-8') as f:
            f.write(content)

    def disk(self):
        with open(self.path, encoding='utf-8') as f:
            return json.load(f)

    def client(self, session=None):
        if session is None:
            session = GameSession(data_file=self.path)
        self.session = session
        self.addCleanup(session.close)
        c = TestClient(create_app(session=session), base_url='http://127.0.0.1')
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def users(self, state):
        return {u['name']: u for u in state['users']}

    def ok(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def error(self, response, status=400):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()['detail']


class UserApiTests(WebTest):

    def setUp(self):
        super().setUp()
        self.write({'Eric': record('Eric', 1310, 3, 2)})
        self.c = self.client()

    def test_state_has_users_stats_and_status(self):
        s = self.ok(self.c.get('/api/state'))
        eric = self.users(s)['Eric']
        self.assertEqual((eric['wrestlebucks'], eric['wins'], eric['losses']),
                         (1310, 3, 2))
        self.assertEqual(eric['win_rate'], 60.0)
        self.assertIsNone(eric['bet'])
        self.assertIsNone(eric['delete_blocked'])
        self.assertEqual(eric['stakes'],
                         {'quarter': 327, 'half': 655, 'all_in': 1310})
        st = s['status']
        self.assertTrue(st['ready'])
        self.assertTrue(st['saving_enabled'])
        self.assertEqual(st['data_file'], self.path)
        self.assertIsNone(s['match'])
        self.assertEqual(s['match_types'], B.MATCH_TYPES)
        self.assertEqual(self.ok(self.c.get('/api/users')), s['users'])

    def test_add_user_saves(self):
        out = self.ok(self.c.post('/api/users', json={'name': '  Cara  '}))
        self.assertEqual(out['name'], 'Cara')
        self.assertTrue(out['saved'])
        self.assertEqual(self.users(out['state'])['Cara']['wrestlebucks'], 1000)
        self.assertIn('Cara', self.disk())

    def test_add_user_rejected(self):
        self.assertIn('already exists',
                      self.error(self.c.post('/api/users', json={'name': 'eric'})))
        self.assertIn('enter a user name',
                      self.error(self.c.post('/api/users', json={'name': ' '})))
        self.assertIn('at most', self.error(
            self.c.post('/api/users', json={'name': 'x' * 31})))
        self.error(self.c.post('/api/users', json={}))
        self.assertEqual(list(self.disk()), ['Eric'])

    def test_delete_user(self):
        self.ok(self.c.post('/api/users', json={'name': 'AC/DC ü'}))
        out = self.ok(self.c.delete('/api/users/AC%2FDC%20%C3%BC'))
        self.assertTrue(out['saved'])
        self.assertNotIn('AC/DC ü', self.users(out['state']))
        self.assertEqual(list(self.disk()), ['Eric'])

    def test_delete_unknown_user(self):
        self.assertIn('not found', self.error(self.c.delete('/api/users/Nobody')))

    def test_delete_with_open_bet_refused(self):
        self.ok(self.c.post('/api/match', json={'type': 'One on One',
                                                'wrestlers': ['A', 'B']}))
        s = self.ok(self.c.put('/api/bets/Eric',
                               json={'wrestler': 'A', 'amount': 10}))['state']
        self.assertIn('open bet', self.users(s)['Eric']['delete_blocked'])
        self.assertIn('open bet', self.error(self.c.delete('/api/users/Eric')))
        self.assertIn('Eric', self.disk())
        # After withdrawing the bet the user can be deleted.
        self.ok(self.c.delete('/api/bets/Eric'))
        self.ok(self.c.delete('/api/users/Eric'))

    def test_save_failure_is_reported(self):
        with mock.patch.object(B.os, 'replace', side_effect=OSError('disk full')):
            out = self.ok(self.c.post('/api/users', json={'name': 'Cara'}))
        self.assertFalse(out['saved'])
        self.assertIn('disk full', out['save_error'])
        self.assertIn('disk full', out['state']['status']['last_save_error'])
        with mock.patch.object(B.os, 'replace', side_effect=OSError('disk full')):
            out = self.ok(self.c.delete('/api/users/Cara'))
        self.assertFalse(out['saved'])
        self.assertIn('Cara', self.users(out['state']))  # put back


class BalanceApiTests(WebTest):

    def setUp(self):
        super().setUp()
        self.write({'Eric': record('Eric', 1310, 3, 2), 'Adam': record('Adam')})
        self.c = self.client()

    def test_state_says_who_can_be_edited(self):
        s = self.ok(self.c.get('/api/state'))
        self.assertIsNone(self.users(s)['Eric']['balance_blocked'])
        self.assertEqual(s['max_balance'], B.MAX_BALANCE)

    def test_set_balance_saves_and_survives_reload(self):
        out = self.ok(self.c.put('/api/balances/Eric', json={'amount': 250}))
        self.assertTrue(out['saved'])
        self.assertEqual(out['name'], 'Eric')
        eric = self.users(out['state'])['Eric']
        self.assertEqual((eric['wrestlebucks'], eric['wins'], eric['losses']),
                         (250, 3, 2))
        self.assertEqual(eric['stakes']['all_in'], 250)
        self.assertEqual(self.disk()['Eric'], record('Eric', 250, 3, 2))
        # A fresh server on the same file sees the new balance.
        self.session.close()
        c2 = self.client()
        self.assertEqual(
            self.users(self.ok(c2.get('/api/state')))['Eric']['wrestlebucks'],
            250)

    def test_name_with_slash_and_unicode(self):
        self.ok(self.c.post('/api/users', json={'name': 'AC/DC ü'}))
        out = self.ok(self.c.put('/api/balances/AC%2FDC%20%C3%BC',
                                 json={'amount': 5}))
        self.assertEqual(self.users(out['state'])['AC/DC ü']['wrestlebucks'], 5)

    def test_bad_amounts_refused(self):
        for bad in [-1, 1.5, 100.0, '100', 'lots', None, True, [],
                    B.MAX_BALANCE + 1]:
            with self.subTest(amount=bad):
                detail = self.error(self.c.put('/api/balances/Eric',
                                               json={'amount': bad}))
                self.assertRegex(detail, 'whole number|negative|at most')
        self.assertIn('negative', self.error(
            self.c.put('/api/balances/Eric', json={'amount': -5})))
        self.assertIn('1,000,000,000', self.error(
            self.c.put('/api/balances/Eric', json={'amount': 10 ** 12})))
        self.error(self.c.put('/api/balances/Eric', json={}))
        self.error(self.c.put('/api/balances/Eric', content=b'not json',
                              headers={'content-type': 'application/json'}))
        self.assertEqual(self.disk()['Eric']['wrestlebucks'], 1310)

    def test_unknown_user(self):
        self.assertIn('not found', self.error(
            self.c.put('/api/balances/Nobody', json={'amount': 5})))
        self.assertNotIn('Nobody', self.disk())

    def test_open_bet_refused(self):
        self.ok(self.c.post('/api/match', json={'type': 'One on One',
                                                'wrestlers': ['A', 'B']}))
        s = self.ok(self.c.put('/api/bets/Eric',
                               json={'wrestler': 'A', 'amount': 10}))['state']
        self.assertIn('open bet', self.users(s)['Eric']['balance_blocked'])
        self.assertIsNone(self.users(s)['Adam']['balance_blocked'])
        self.assertIn('open bet', self.error(
            self.c.put('/api/balances/Eric', json={'amount': 5})))
        self.assertEqual(self.disk()['Eric']['wrestlebucks'], 1310)
        self.ok(self.c.put('/api/balances/Adam', json={'amount': 5}))
        self.ok(self.c.post('/api/match/cancel'))
        self.ok(self.c.put('/api/balances/Eric', json={'amount': 5}))
        self.assertEqual(self.disk()['Eric']['wrestlebucks'], 5)

    def test_save_failure_restores_balance(self):
        with mock.patch.object(B.os, 'replace', side_effect=OSError('disk full')):
            out = self.ok(self.c.put('/api/balances/Eric', json={'amount': 1}))
        self.assertFalse(out['saved'])
        self.assertIn('disk full', out['save_error'])
        self.assertEqual(self.users(out['state'])['Eric']['wrestlebucks'], 1310)

    def test_refused_while_saving_is_blocked(self):
        self.session.close()
        self.write('{"Eric": ')
        c = self.client()
        s = self.ok(c.get('/api/state'))
        self.assertTrue(s['status']['load_failed'])
        self.session.game.users = {'Eric': B.User('Eric')}
        self.assertIn('saving is disabled', self.error(
            c.put('/api/balances/Eric', json={'amount': 5})))
        with open(self.path) as f:
            self.assertEqual(f.read(), '{"Eric": ')

    def test_cross_site_and_other_hosts_refused(self):
        r = self.c.put('/api/balances/Eric', json={'amount': 5},
                       headers={'origin': 'http://evil.example'})
        self.assertEqual(r.status_code, 403)
        r = self.c.put('/api/balances/Eric', json={'amount': 5},
                       headers={'host': 'evil.example'})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.disk()['Eric']['wrestlebucks'], 1310)


class MatchApiTests(WebTest):

    def setUp(self):
        super().setUp()
        self.write({'Eric': record('Eric', 1000), 'Adam': record('Adam', 100)})
        self.c = self.client()

    def setup_match(self, kind='Triple Threat', wrestlers=('A', 'B', 'C')):
        return self.ok(self.c.post('/api/match', json={
            'type': kind, 'wrestlers': list(wrestlers)}))['state']

    def bet(self, name, wrestler, amount):
        return self.c.put(f'/api/bets/{name}',
                          json={'wrestler': wrestler, 'amount': amount})

    def test_setup_validation(self):
        self.assertIn('Unknown match type', self.error(self.c.post(
            '/api/match', json={'type': 'Ladder', 'wrestlers': ['A', 'B']})))
        self.assertIn('needs 3', self.error(self.c.post(
            '/api/match', json={'type': 'Triple Threat', 'wrestlers': ['A', 'B']})))
        self.assertIn('unique', self.error(self.c.post(
            '/api/match', json={'type': 'One on One', 'wrestlers': ['A', 'a']})))
        self.assertIn('filled', self.error(self.c.post(
            '/api/match', json={'type': 'One on One', 'wrestlers': ['A', ' ']})))
        s = self.setup_match()
        self.assertEqual(s['match'], {'type': 'Triple Threat',
                                      'wrestlers': ['A', 'B', 'C'],
                                      'bets': 0, 'pot': 0})

    def test_setup_refused_while_bets_open(self):
        self.setup_match()
        self.ok(self.bet('Eric', 'A', 10))
        self.assertIn('Bets are open', self.error(self.c.post(
            '/api/match', json={'type': 'One on One', 'wrestlers': ['X', 'Y']})))

    def test_place_change_and_withdraw_bet(self):
        self.setup_match()
        s = self.ok(self.bet('Eric', 'A', 250))['state']
        self.assertEqual(self.users(s)['Eric']['bet'], {'wrestler': 'A', 'amount': 250})
        s = self.ok(self.bet('Eric', 'C', 500))['state']
        self.assertEqual(self.users(s)['Eric']['bet'], {'wrestler': 'C', 'amount': 500})
        self.assertEqual(s['match']['pot'], 500)
        self.assertEqual(self.users(s)['Eric']['wrestlebucks'], 1000)
        s = self.ok(self.c.delete('/api/bets/Eric'))['state']
        self.assertIsNone(self.users(s)['Eric']['bet'])
        self.assertIn('no bet', self.error(self.c.delete('/api/bets/Eric')))

    def test_bet_validation(self):
        self.assertIn('No match', self.error(self.bet('Eric', 'A', 10)))
        self.setup_match()
        self.assertIn('whole number', self.error(self.bet('Eric', 'A', '10')))
        self.assertIn('whole number', self.error(self.bet('Eric', 'A', 10.5)))
        self.assertIn('whole number', self.error(self.bet('Eric', 'A', True)))
        self.assertIn('positive', self.error(self.bet('Eric', 'A', 0)))
        self.assertIn('Insufficient', self.error(self.bet('Adam', 'A', 101)))
        self.assertIn('not in the current match', self.error(self.bet('Eric', 'Z', 1)))
        self.assertIn('not found', self.error(self.bet('Nobody', 'A', 1)))
        self.ok(self.bet('Eric', 'A', 100))
        # A rejected change keeps the old bet.
        out = self.c.put('/api/bets/Eric', json={'wrestler': 'A', 'amount': 5000})
        self.error(out)
        self.assertEqual(self.users(out.json()['state'])['Eric']['bet'],
                         {'wrestler': 'A', 'amount': 100})

    def test_resolve_pays_out_and_hands_out(self):
        self.setup_match()
        self.ok(self.bet('Eric', 'A', 250))
        self.ok(self.bet('Adam', 'B', 100))  # all in
        with mock.patch.object(self.session.game, 'rng') as rng:
            rng.randint.return_value = 42
            out = self.ok(self.c.post('/api/match/resolve', json={'winner': 'A'}))
        self.assertTrue(out['saved'])
        s = out['state']
        self.assertIsNone(s['match'])
        r = s['last_result']
        self.assertEqual(r['kind'], 'resolved')
        self.assertEqual(r['winner'], 'A')
        self.assertEqual(r['match']['wrestlers'], ['A', 'B', 'C'])
        by_user = {x['user']: x for x in r['results']}
        self.assertEqual((by_user['Eric']['won'], by_user['Eric']['payout'],
                          by_user['Eric']['net'], by_user['Eric']['balance']),
                         (True, 500, 250, 1250))
        self.assertEqual((by_user['Adam']['won'], by_user['Adam']['balance']),
                         (False, 0))
        self.assertEqual(r['refills'], [{'user': 'Adam', 'amount': 42,
                                         'balance': 42}])
        disk = self.disk()
        self.assertEqual(disk['Eric'], record('Eric', 1250, 1, 0))
        self.assertEqual(disk['Adam'], record('Adam', 42, 0, 1))

    def test_resolve_errors(self):
        self.assertIn('No match', self.error(
            self.c.post('/api/match/resolve', json={'winner': 'A'})))
        self.setup_match()
        self.assertIn('select a winner', self.error(
            self.c.post('/api/match/resolve', json={'winner': 'Z'})))

    def test_resolve_save_failure_is_reported(self):
        self.setup_match()
        self.ok(self.bet('Eric', 'A', 10))
        with mock.patch.object(B.os, 'replace', side_effect=OSError('ro')):
            out = self.ok(self.c.post('/api/match/resolve', json={'winner': 'A'}))
        self.assertFalse(out['saved'])
        self.assertIn('ro', out['save_error'])

    def test_cancel_moves_no_money(self):
        self.assertIn('No match', self.error(self.c.post('/api/match/cancel')))
        self.setup_match()
        self.ok(self.bet('Eric', 'A', 1000))
        s = self.ok(self.c.post('/api/match/cancel'))['state']
        self.assertIsNone(s['match'])
        self.assertEqual(s['last_result'], {
            'kind': 'cancelled', 'bets': 1,
            'match': {'type': 'Triple Threat', 'wrestlers': ['A', 'B', 'C']}})
        self.assertEqual(self.users(s)['Eric']['wrestlebucks'], 1000)
        self.assertEqual(self.disk()['Eric'], record('Eric', 1000))


class StartupApiTests(WebTest):

    def test_corrupt_file_and_start_over(self):
        self.write('{"Eric": ')
        c = self.client()
        st = self.ok(c.get('/api/state'))['status']
        self.assertTrue(st['ready'])
        self.assertTrue(st['load_failed'])
        self.assertFalse(st['saving_enabled'])
        self.assertIn('Invalid JSON', st['load_error'])
        self.assertTrue(st['can_start_over'])
        self.assertTrue(os.path.exists(st['corrupt_backup']))
        self.assertIn('Confirm', self.error(
            c.post('/api/session/start-over', json={})))
        self.assertIn('saving is disabled',
                      self.error(c.post('/api/users', json={'name': 'Cara'})))
        with open(self.path) as f:
            self.assertEqual(f.read(), '{"Eric": ')
        st = self.ok(c.post('/api/session/start-over',
                            json={'confirm': True}))['state']['status']
        self.assertFalse(st['load_failed'])
        self.assertTrue(st['saving_enabled'])
        self.ok(c.post('/api/users', json={'name': 'Cara'}))
        self.assertEqual(list(self.disk()), ['Cara'])

    def test_corrupt_file_without_backup_refuses_start_over(self):
        self.write('{"Eric": ')
        with mock.patch.object(B.SaltyBet, '_backup_corrupt_file',
                               return_value=None):
            c = self.client()
        st = self.ok(c.get('/api/state'))['status']
        self.assertTrue(st['load_failed'])
        self.assertFalse(st['can_start_over'])
        self.assertIn('could NOT be made', self.error(c.post(
            '/api/session/start-over', json={'confirm': True})))
        self.assertTrue(self.ok(c.get('/api/state'))['status']['load_failed'])
        with open(self.path) as f:
            self.assertEqual(f.read(), '{"Eric": ')

    def test_lock_held_by_another_copy(self):
        self.write({'Eric': record('Eric')})
        other = B.SaltyBet(data_file=self.path)
        self.addCleanup(other.close)
        c = self.client()
        s = self.ok(c.get('/api/state'))
        self.assertFalse(s['status']['ready'])
        self.assertIn('already running', s['status']['lock_error'])
        self.assertEqual(s['status']['data_file'], self.path)
        self.assertEqual(s['users'], [])
        for method, url, body in (
                ('post', '/api/users', {'name': 'X'}),
                ('post', '/api/match', {'type': 'One on One', 'wrestlers': ['A', 'B']}),
                ('put', '/api/bets/Eric', {'wrestler': 'A', 'amount': 1}),
                ('post', '/api/match/resolve', {'winner': 'A'}),
                ('post', '/api/match/cancel', None),
                ('delete', '/api/users/Eric', None),
                ('get', '/api/users', None)):
            kw = {'json': body} if body is not None else {}
            self.assertIn('already running', self.error(
                c.request(method.upper(), url, **kw), status=503))
        self.assertFalse(self.ok(c.post('/api/session/retry'))['state']
                         ['status']['ready'])
        other.close()
        s = self.ok(c.post('/api/session/retry'))['state']
        self.assertTrue(s['status']['ready'])
        self.assertIsNone(s['status']['lock_error'])
        self.assertIn('Eric', self.users(s))

    def test_server_holds_lock_until_closed(self):
        self.write({'Eric': record('Eric')})
        session = GameSession(data_file=self.path)
        with self.assertRaises(B.AlreadyRunningError):
            B.SaltyBet(data_file=self.path)
        with TestClient(create_app(session=session), base_url='http://127.0.0.1') as c:
            self.ok(c.post('/api/match', json={'type': 'One on One',
                                               'wrestlers': ['A', 'B']}))
            self.ok(c.put('/api/bets/Eric', json={'wrestler': 'A', 'amount': 5}))
        session.close()
        session.close()  # safe twice
        B.SaltyBet(data_file=self.path).close()
        self.assertEqual(self.disk()['Eric'], record('Eric'))

    def test_app_owned_session_closes_with_app(self):
        self.write({'Eric': record('Eric')})
        app = create_app(data_file=self.path)
        with TestClient(app, base_url='http://127.0.0.1') as c:
            self.ok(c.get('/api/state'))
        B.SaltyBet(data_file=self.path).close()

    def test_startup_refill_is_reported(self):
        self.write({'Eric': record('Eric', 0)})
        c = self.client()
        st = self.ok(c.get('/api/state'))['status']
        [refill] = st['startup_refills']
        self.assertEqual(refill['user'], 'Eric')
        self.assertTrue(10 <= refill['amount'] <= 1000)
        self.assertEqual(self.disk()['Eric']['wrestlebucks'], refill['amount'])

    def test_startup_save_failure_is_reported(self):
        self.write({'Eric': record('Eric', 0)})
        with mock.patch.object(B.os, 'replace', side_effect=OSError('ro')):
            c = self.client()
        st = self.ok(c.get('/api/state'))['status']
        self.assertIn('ro', st['last_save_error'])

    def test_unexpected_startup_error_is_reported(self):
        def broken(**kw):
            raise RuntimeError('boom')
        c = self.client(GameSession(data_file=self.path, factory=broken))
        st = self.ok(c.get('/api/state'))['status']
        self.assertFalse(st['ready'])
        self.assertIn('boom', st['startup_error'])
        self.assertIn('boom', self.error(c.post('/api/users', json={'name': 'X'}),
                                         status=503))


class ServingTests(WebTest):

    def setUp(self):
        super().setUp()
        self.c = self.client()

    def test_index_and_static(self):
        r = self.c.get('/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('/static/app.js', r.text)
        for name in ('app.js', 'style.css', 'themes.css'):
            self.assertEqual(self.c.get(f'/static/{name}').status_code, 200)

    def test_health(self):
        h = self.ok(self.c.get('/api/health'))
        self.assertEqual((h['app'], h['data_file'], h['ready']),
                         ('saltybet', self.path, True))

    def test_other_hosts_and_cross_site_writes_refused(self):
        self.assertEqual(self.c.get('/api/state', headers={'host': 'evil.example'})
                         .status_code, 403)
        r = self.c.post('/api/users', json={'name': 'X'},
                        headers={'origin': 'http://evil.example'})
        self.assertEqual(r.status_code, 403)
        self.ok(self.c.post('/api/users', json={'name': 'X'},
                            headers={'origin': 'http://127.0.0.1'}))
        local = TestClient(self.c.app, base_url='http://localhost:8765')
        self.assertEqual(local.get('/api/health').status_code, 200)


class NameApiTests(WebTest):
    """N1: names that can't be sent back as JSON are refused."""

    def post_raw(self, c, url, body):
        return c.post(url, content=body.encode('ascii'),
                      headers={'content-type': 'application/json'})

    def test_unencodable_names_are_refused_and_state_still_works(self):
        # N1: this used to be saved, then every state response was a 500.
        self.write({'Eric': record('Eric')})
        c = self.client()
        self.assertIn('surrogate', self.error(
            self.post_raw(c, '/api/users', '{"name": "Bad\\ud800"}')))
        self.assertIn('surrogate', self.error(self.post_raw(
            c, '/api/match',
            '{"type": "One on One", "wrestlers": ["A", "B\\ud800"]}')))
        self.assertIn('control', self.error(
            c.post('/api/users', json={'name': 'Eric​'})))
        st = self.ok(c.get('/api/state'))
        self.assertEqual(list(self.users(st)), ['Eric'])
        self.assertIsNone(st['match'])
        self.assertEqual(list(self.disk()), ['Eric'])

    def test_unencodable_name_in_file_shows_the_load_failed_screen(self):
        with open(self.path, 'w', encoding='ascii') as f:
            f.write('{"Bad\\ud800": {"name": "Bad\\ud800", "wrestlebucks": 1,'
                    ' "wins": 0, "losses": 0}}')
        c = self.client()
        st = self.ok(c.get('/api/state'))['status']
        self.assertTrue(st['load_failed'])
        self.assertFalse(st['saving_enabled'])
        self.assertTrue(st['can_start_over'])


class FramingTests(WebTest):
    """N3: no other page may show SaltyBet in a frame."""

    def assert_no_framing(self, response):
        self.assertEqual(response.headers.get('x-frame-options'), 'DENY',
                         f"{response.request.url} {response.status_code}")
        self.assertEqual(response.headers.get('content-security-policy'),
                         "frame-ancestors 'none'")

    def test_every_response_forbids_framing(self):
        # N3: another page could frame the app and clickjack Delete.
        self.write({'Eric': record('Eric')})
        c = self.client()
        responses = [
            c.get('/'), c.get('/static/app.js'), c.get('/static/nope.js'),
            c.get('/api/state'), c.get('/api/health'), c.get('/nope'),
            c.post('/api/users', json={'name': ''}),             # 400
            c.post('/api/users', json={}),                       # 422 -> 400
            c.delete('/api/users/Nobody'),                       # 400
            c.get('/api/state', headers={'host': 'evil.example'}),  # 403
            c.post('/api/users', json={'name': 'X'},
                   headers={'origin': 'http://evil.example'}),   # 403
            c.post('/api/users', json={'name': 'Cara'}),         # 200
        ]
        self.assertLessEqual({200, 400, 403, 404},
                             {r.status_code for r in responses})
        for r in responses:
            self.assert_no_framing(r)

    def test_server_errors_forbid_framing(self):
        c = TestClient(create_app(session=GameSession(data_file=self.path)),
                       base_url='http://127.0.0.1',
                       raise_server_exceptions=False)
        self.addCleanup(c.app.state.session.close)
        with mock.patch.object(GameSession, 'snapshot',
                               side_effect=RuntimeError('boom')):
            r = c.get('/api/state')
        self.assertEqual(r.status_code, 500)
        self.assert_no_framing(r)

    def test_not_ready_responses_forbid_framing(self):
        other = B.SaltyBet(data_file=self.path)
        self.addCleanup(other.close)
        c = self.client()
        r = c.post('/api/users', json={'name': 'X'})
        self.assertEqual(r.status_code, 503)
        self.assert_no_framing(r)


class LockFileApiTests(WebTest):
    """N4: without a lock file the game is blocked, not run unlocked."""

    @unittest.skipIf(os.name == 'nt', 'needs a folder chmod can make '
                     'unwritable (POSIX only)')
    def test_no_lock_file_blocks_the_game(self):
        # N4: the app used to run unlocked, so updates could be lost.
        if os.geteuid() == 0:
            self.skipTest('root ignores permissions')
        self.write({'Eric': record('Eric')})
        os.chmod(self.dir, 0o555)
        self.addCleanup(os.chmod, self.dir, 0o755)
        c = self.client()
        st = self.ok(c.get('/api/state'))
        self.assertFalse(st['status']['ready'])
        self.assertFalse(st['status']['saving_enabled'])
        self.assertTrue(st['status']['lock_unavailable'])
        self.assertIsNone(st['status']['lock_error'])
        self.assertIn('lock file', st['status']['startup_error'])
        self.assertEqual(st['users'], [])
        self.assertIn('lock file', self.error(
            c.post('/api/users', json={'name': 'X'}), status=503))
        os.chmod(self.dir, 0o755)
        st = self.ok(c.post('/api/session/retry'))['state']['status']
        self.assertTrue(st['ready'])
        self.assertFalse(st['lock_unavailable'])


class QuitApiTests(WebTest):
    """The page's Quit button stops the server through the launcher."""

    def quit_client(self, on_quit):
        session = GameSession(data_file=self.path)
        self.addCleanup(session.close)
        c = TestClient(create_app(session=session, on_quit=on_quit),
                       base_url='http://127.0.0.1')
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def test_not_offered_without_a_launcher(self):
        c = self.client()
        self.assertFalse(self.ok(c.get('/api/state'))['status']['can_quit'])
        self.assertIn("can't be stopped", self.error(c.post('/api/quit'), 409))

    def test_quit_calls_the_launcher(self):
        on_quit = mock.Mock()
        c = self.quit_client(on_quit)
        self.assertTrue(self.ok(c.get('/api/state'))['status']['can_quit'])
        self.assertEqual(self.ok(c.post('/api/quit')), {'stopping': True})
        on_quit.assert_called_once_with()

    def test_other_sites_cant_quit(self):
        on_quit = mock.Mock()
        c = self.quit_client(on_quit)
        r = c.post('/api/quit', headers={'origin': 'http://evil.example'})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(c.post('/api/quit', headers={'host': 'evil.example'})
                         .status_code, 403)
        on_quit.assert_not_called()


@unittest.skipIf(TestClient is None, "web dependencies not installed")
class LauncherTests(unittest.TestCase):

    def temp_data_file(self):
        d = tempfile.mkdtemp(prefix='saltybet_web_test_')
        self.addCleanup(shutil.rmtree, d, True)
        return os.path.join(d, 'users.json')

    def start_server(self, path):
        """Run the launcher (main) on ``path`` in a thread; return
        (base url, thread, result list, printed lines)."""
        lines = []
        result = []
        env = mock.patch.dict(os.environ, {'SALTYBET_DATA_FILE': path})
        printed = mock.patch('builtins.print', side_effect=lambda *a, **k:
                             lines.append(' '.join(map(str, a))))
        # No old data: a saltybet_users.json in the current folder (this
        # repo's) would be copied in on first start.
        legacy = mock.patch.object(B, 'legacy_data_files', return_value=[])
        for p in (env, printed, legacy):
            p.start()
            self.addCleanup(p.stop)
        t = threading.Thread(target=lambda: result.append(
            web_main.main(['--no-browser', '--port', '0'])), daemon=True)
        t.start()
        deadline = time.monotonic() + 10
        url = None
        while url is None and time.monotonic() < deadline and t.is_alive():
            url = next((ln.split()[4] for ln in lines
                        if ln.startswith('SaltyBet is running at')), None)
            time.sleep(0.02)
        self.assertIsNotNone(url, lines)
        return url, t, result, lines

    def call(self, url, method='GET', body=None):
        data = b'' if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            url, method=method, data=None if method == 'GET' else data,
            headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                self.fail(f'{method} {url}: {e.code} {e.read().decode()}')

    def quit(self, url, t, result):
        self.assertEqual(self.call(url + 'api/quit', 'POST'), {'stopping': True})
        t.join(10)
        self.assertFalse(t.is_alive(), 'server did not stop')
        self.assertEqual(result, [0])

    def test_quit_stops_the_server_and_releases_the_lock(self):
        path = self.temp_data_file()
        url, t, result, lines = self.start_server(path)
        self.quit(url, t, result)
        self.assertIn('SaltyBet stopped.', lines)
        # The server is gone: the page then shows "SaltyBet has stopped".
        with self.assertRaises(OSError):
            urllib.request.urlopen(url + 'api/health', timeout=2)
        # The lock is free again: another copy can open the data file.
        B.SaltyBet(data_file=path).close()

    def test_quit_calls_off_open_bets(self):
        # The Quit banner promises: open bets are called off, no money taken.
        path = self.temp_data_file()
        url, t, result, _ = self.start_server(path)
        for name in ('Eric', 'Cara'):
            self.call(url + 'api/users', 'POST', {'name': name})
        self.call(url + 'api/match', 'POST',
                  {'type': 'One on One', 'wrestlers': ['Rock', 'Kane']})
        self.call(url + 'api/bets/Eric', 'PUT', {'wrestler': 'Rock', 'amount': 300})
        state = self.call(url + 'api/bets/Cara', 'PUT',
                          {'wrestler': 'Kane', 'amount': 1000})['state']
        self.assertTrue(all(u['bet'] for u in state['users']), state['users'])
        self.quit(url, t, result)
        sb = B.SaltyBet(data_file=path)
        self.addCleanup(sb.close)
        self.assertIsNone(sb.current_match)
        self.assertEqual({n: u.wrestlebucks for n, u in sb.users.items()},
                         {'Eric': 1000, 'Cara': 1000})
        self.assertEqual({n: (u.wins, u.losses) for n, u in sb.users.items()},
                         {'Eric': (0, 0), 'Cara': (0, 0)})
        # Not logged as a match (no contest or otherwise): it never finished.
        self.assertEqual(sb.history.entries, [])

    def test_page_shows_stopped_screen_after_quit(self):
        # The page itself can't run here; check what it relies on: the Quit
        # request answers {"stopping": true} (test above) and the served
        # script has the stopped screen behind a successful Quit.
        session = GameSession(data_file=self.temp_data_file())
        self.addCleanup(session.close)
        c = TestClient(create_app(session=session, on_quit=mock.Mock()),
                       base_url='http://127.0.0.1')
        js = c.get('/static/app.js')
        self.assertEqual(js.status_code, 200)
        quit_fn = js.text[js.text.index('async function quit()'):]
        quit_fn = quit_fn[:quit_fn.index('\nfunction ')]
        self.assertLess(quit_fn.index('await api("POST", "/api/quit")'),
                        quit_fn.index('SaltyBet has stopped'))

    def test_no_console_logs_to_a_file_next_to_the_data_file(self):
        path = self.temp_data_file()
        log = os.path.join(os.path.dirname(path), 'saltybet.log')
        with mock.patch.dict(os.environ, {'SALTYBET_DATA_FILE': path}), \
                mock.patch.object(sys, 'stdout', None), \
                mock.patch.object(sys, 'stderr', None):
            self.assertEqual(web_main.log_to_file_if_no_console(), Path(log))
            out = sys.stdout
            self.assertIs(sys.stderr, out)
            print('hello from a windowed build')
            print('an error', file=sys.stderr)
            self.assertFalse(out.isatty())
        out.close()
        with open(log, encoding='utf-8') as f:
            text = f.read()
        self.assertIn('SaltyBet started', text)
        self.assertIn('hello from a windowed build\nan error\n', text)

    def test_log_file_that_cannot_be_opened_drops_output(self):
        # Its folder can't be made (a file is in the way): output goes
        # nowhere instead of crashing a windowed build.
        d = os.path.dirname(self.temp_data_file())
        blocker = os.path.join(d, 'not_a_folder')
        open(blocker, 'w').close()
        with mock.patch.object(web_main.backend, 'default_data_file',
                               return_value=os.path.join(blocker, 'users.json')), \
                mock.patch.object(sys, 'stdout', None), \
                mock.patch.object(sys, 'stderr', None):
            self.assertIsNone(web_main.log_to_file_if_no_console())
            out = sys.stdout
            self.assertIsNotNone(out)
            self.assertIs(sys.stderr, out)
            print('dropped')
            print('Zoë 🥊', file=sys.stderr)
        out.close()
        self.assertEqual(os.listdir(d), ['not_a_folder'])

    def test_big_log_is_trimmed_at_start(self):
        path = self.temp_data_file()
        log = os.path.join(os.path.dirname(path), 'saltybet.log')
        with open(log, 'w', encoding='utf-8', newline='\n') as f:
            for i in range(70000):
                f.write(f'old line {i:05}\n')  # 1,050,000 bytes
        with mock.patch.dict(os.environ, {'SALTYBET_DATA_FILE': path}), \
                mock.patch.object(sys, 'stdout', None), \
                mock.patch.object(sys, 'stderr', None):
            web_main.log_to_file_if_no_console()
            out = sys.stdout
        out.close()
        self.assertLess(os.path.getsize(log), web_main.LOG_KEEP_BYTES + 200)
        with open(log, encoding='utf-8') as f:
            lines = f.read().splitlines()
        # The newest part is kept, from a line start, then this start.
        self.assertEqual(lines[0], '(older lines removed)')
        self.assertRegex(lines[1], r'^old line \d{5}$')
        self.assertEqual(lines[-2], 'old line 69999')
        self.assertIn('SaltyBet started', lines[-1])

    def test_small_log_is_kept(self):
        path = self.temp_data_file()
        log = os.path.join(os.path.dirname(path), 'saltybet.log')
        with open(log, 'w', encoding='utf-8') as f:
            f.write('earlier run\n')
        with mock.patch.dict(os.environ, {'SALTYBET_DATA_FILE': path}), \
                mock.patch.object(sys, 'stdout', None), \
                mock.patch.object(sys, 'stderr', None):
            web_main.log_to_file_if_no_console()
            out = sys.stdout
        out.close()
        with open(log, encoding='utf-8') as f:
            self.assertTrue(f.read().startswith('earlier run\n--- SaltyBet started'))

    def test_console_that_cannot_show_emoji_does_not_crash(self):
        # A Windows console is often cp1252: no emoji.
        import io
        raw = io.BytesIO()
        console = io.TextIOWrapper(raw, encoding='cp1252')
        with mock.patch.object(sys, 'stdout', console), \
                mock.patch.object(sys, 'stderr', console):
            web_main.make_console_output_safe()
            print('Zo\xeb \U0001F94A joined')
            console.flush()
        self.assertIn(b'Zo\xeb ? joined', raw.getvalue())

    def test_console_output_is_left_alone(self):
        out, err = sys.stdout, sys.stderr
        self.assertIsNone(web_main.log_to_file_if_no_console())
        self.assertIs(sys.stdout, out)
        self.assertIs(sys.stderr, err)

    def test_bind_falls_back_to_a_free_port(self):
        taken = web_main.bind(0)
        self.addCleanup(taken.close)
        port = taken.getsockname()[1]
        with mock.patch('builtins.print'):
            sock = web_main.bind(port)
        self.addCleanup(sock.close)
        self.assertNotEqual(sock.getsockname()[1], port)
        self.assertEqual(sock.getsockname()[0], '127.0.0.1')

    def test_no_running_instance(self):
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
        s.close()
        self.assertIsNone(web_main.running_instance(port, '/x'))

    def test_second_launch_opens_the_running_copy(self):
        d = tempfile.mkdtemp(prefix='saltybet_web_test_')
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, 'users.json')
        other = B.SaltyBet(data_file=path)
        self.addCleanup(other.close)
        url = 'http://127.0.0.1:8765/'
        with mock.patch.dict(os.environ, {'SALTYBET_DATA_FILE': path}), \
                mock.patch.object(web_main, 'running_instance',
                                  return_value=url) as probe, \
                mock.patch.object(web_main.webbrowser, 'open') as wb, \
                mock.patch.object(web_main, 'bind') as bind, \
                mock.patch('builtins.print'):
            self.assertEqual(web_main.main(['--no-browser']), 0)
            wb.assert_not_called()
            self.assertEqual(web_main.main([]), 0)
            wb.assert_called_once_with(url)
        probe.assert_called_with(8765, path)
        bind.assert_not_called()


if __name__ == '__main__':
    unittest.main()
