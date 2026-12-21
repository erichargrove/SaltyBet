"""Backend tests for SaltyBet. Run with:  python -m unittest discover tests

Every test works on a data file in a fresh temporary directory, never on a
real data file.
"""

import glob
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import SaltyBet as B  # noqa: E402

WINDOWS = os.name == 'nt'
# chmod on Windows only sets the read-only attribute on files and does
# nothing to folders, so tests of POSIX permission bits can't run there.
POSIX_MODES = 'POSIX file modes and folder permissions (not on Windows)'


def running_as_root():
    """Root ignores file permissions (os.geteuid is POSIX only)."""
    return hasattr(os, 'geteuid') and os.geteuid() == 0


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


class FixedRng:
    """Stand-in for random.Random that always hands out the same amount."""

    def __init__(self, value=50):
        self.value = value

    def randint(self, a, b):
        return self.value


class MatchTests(TempDirTest):
    """B2, B3, B4, B13, B14."""

    def setUp(self):
        super().setUp()
        self.write({'Eric': record('Eric'), 'Adam': record('Adam')})
        self.sb = self.make(rng=FixedRng())

    def bal(self, name):
        return self.sb.users[name].wrestlebucks

    def test_bet_does_not_move_money_until_resolve(self):
        self.sb.setup_match('One on One', ['A', 'B'])
        self.sb.place_bet('Eric', 'A', 400)
        self.assertEqual(self.bal('Eric'), 1000)
        self.assertEqual(self.sb.pending_amount('Eric'), 400)

    def test_save_mid_match_then_close_loses_nothing(self):
        # B3: a save during the match used to write the deducted balance.
        self.sb.setup_match('One on One', ['A', 'B'])
        self.sb.place_bet('Eric', 'A', 1000)
        self.assertTrue(self.sb.save_users_to_file())
        self.assertEqual(self.disk()['Eric']['wrestlebucks'], 1000)

    def test_setup_refused_while_bets_open(self):
        # B2: re-running setup used to throw the stakes away.
        self.sb.setup_match('One on One', ['A', 'B'])
        self.sb.place_bet('Eric', 'A', 400)
        with self.assertRaises(B.SaltyBetError):
            self.sb.setup_match('One on One', ['C', 'D'])
        self.assertEqual(self.sb.current_match['wrestlers'], ['A', 'B'])
        self.assertIn('Eric', self.sb.bets)

    def test_setup_allowed_to_replace_match_without_bets(self):
        self.sb.setup_match('One on One', ['A', 'B'])
        self.sb.setup_match('One on One', ['C', 'D'])
        self.assertEqual(self.sb.current_match['wrestlers'], ['C', 'D'])

    def test_cancel_match_refunds_everything(self):
        self.sb.setup_match('One on One', ['A', 'B'])
        self.sb.place_bet('Eric', 'A', 400)
        cancelled = self.sb.cancel_match()
        self.assertEqual(list(cancelled), ['Eric'])
        self.assertIsNone(self.sb.current_match)
        self.assertEqual(self.sb.bets, {})
        self.assertEqual(self.bal('Eric'), 1000)
        self.sb.setup_match('One on One', ['C', 'D'])

    def test_setup_validation(self):
        bad = [('One on One', ['A']), ('One on One', ['A', ' ']),
               ('One on One', ['Ace', 'ace']), ('Nine Way', ['A', 'B'])]
        for match_type, wrestlers in bad:
            with self.subTest(wrestlers=wrestlers):
                with self.assertRaises(B.SaltyBetError):
                    self.sb.setup_match(match_type, wrestlers)
        m = self.sb.setup_match('Triple Threat', [' A ', 'B', 'C'])
        self.assertEqual(m['wrestlers'], ['A', 'B', 'C'])

    def test_place_bet_validation(self):
        with self.assertRaises(B.SaltyBetError):
            self.sb.place_bet('Eric', 'A', 10)  # no match
        self.sb.setup_match('One on One', ['A', 'B'])
        for user, wrestler, amount in [
                ('Nobody', 'A', 10), ('Eric', 'Z', 10), ('Eric', 'A', 0),
                ('Eric', 'A', -5), ('Eric', 'A', 1001), ('Eric', 'A', 10.5),
                ('Eric', 'A', '10'), ('Eric', 'A', True)]:
            with self.subTest(amount=amount, user=user, wrestler=wrestler):
                with self.assertRaises(B.SaltyBetError):
                    self.sb.place_bet(user, wrestler, amount)
        self.sb.place_bet('Eric', 'A', 1000)  # all-in is allowed
        with self.assertRaises(B.SaltyBetError):
            self.sb.place_bet('Eric', 'B', 1)  # one bet per match

    def test_resolve_pays_double_and_saves(self):
        self.sb.setup_match('Eight Way', list('ABCDEFGH'))
        self.sb.place_bet('Eric', 'A', 100)
        self.sb.place_bet('Adam', 'B', 100)
        out = self.sb.resolve_match('A')
        self.assertTrue(out['saved'])
        eric, adam = out['results']
        self.assertEqual((eric['won'], eric['payout'], eric['net']),
                         (True, 200, 100))
        self.assertEqual((adam['won'], adam['payout'], adam['net']),
                         (False, 0, -100))
        self.assertEqual(self.bal('Eric'), 1100)
        self.assertEqual(self.bal('Adam'), 900)
        disk = self.disk()
        self.assertEqual(disk['Eric'], record('Eric', 1100, 1, 0))
        self.assertEqual(disk['Adam'], record('Adam', 900, 0, 1))
        self.assertIsNone(self.sb.current_match)
        self.assertEqual(self.sb.bets, {})

    def test_resolve_errors_and_double_resolve(self):
        with self.assertRaises(B.SaltyBetError):
            self.sb.resolve_match('A')
        self.sb.setup_match('One on One', ['A', 'B'])
        with self.assertRaises(B.SaltyBetError):
            self.sb.resolve_match('Z')
        self.sb.place_bet('Eric', 'A', 100)
        self.sb.resolve_match('A')
        with self.assertRaises(B.SaltyBetError):
            self.sb.resolve_match('A')
        self.assertEqual(self.bal('Eric'), 1100)

    def test_resolve_with_no_bets_closes_match(self):
        self.sb.setup_match('One on One', ['A', 'B'])
        out = self.sb.resolve_match('A')
        self.assertEqual(out['results'], [])
        self.assertIsNone(self.sb.current_match)

    def test_all_in_loser_is_refilled(self):
        self.sb.setup_match('One on One', ['A', 'B'])
        self.sb.place_bet('Eric', 'A', 1000)
        out = self.sb.resolve_match('B')
        self.assertEqual(out['refills'], [('Eric', 50, 50)])
        self.assertEqual(self.disk()['Eric']['wrestlebucks'], 50)

    def test_broke_non_bettor_is_refilled(self):
        # B4: a 0-balance user can't bet, so the old per-bettor refill
        # never reached them.
        self.sb.users['Zero'] = B.User('Zero')
        self.sb.users['Zero'].wrestlebucks = 0
        self.sb.setup_match('One on One', ['A', 'B'])
        with self.assertRaises(B.SaltyBetError):
            self.sb.place_bet('Zero', 'A', 1)
        self.sb.place_bet('Adam', 'A', 10)
        out = self.sb.resolve_match('A')
        self.assertIn(('Zero', 50, 50), out['refills'])
        self.assertEqual(self.bal('Zero'), 50)

    def test_refill_on_startup(self):
        self.sb.close()
        self.write({'Zero': record('Zero', 0), 'Eric': record('Eric')})
        sb = self.make(rng=FixedRng(77))
        self.assertEqual(sb.refill_broke_users(), [('Zero', 77, 77)])
        self.assertEqual(sb.refill_broke_users(), [])

    def test_refill_amount_in_range(self):
        sb = self.sb
        sb.rng = B.random.Random(1)
        sb.users['Eric'].wrestlebucks = 0
        (_, amount, _), = sb.refill_broke_users()
        self.assertTrue(B.BANKRUPTCY_REFILL[0] <= amount
                        <= B.BANKRUPTCY_REFILL[1])


class AddUserTests(TempDirTest):
    """B8, B12."""

    def setUp(self):
        super().setUp()
        self.write({'Eric': record('Eric')})
        self.sb = self.make()

    def test_add_user_saves_once(self):
        with mock.patch.object(self.sb, 'save_users_to_file',
                               wraps=self.sb.save_users_to_file) as save:
            name, saved = self.sb.add_user('  Cara  ')
        self.assertEqual((name, saved), ('Cara', True))
        self.assertEqual(save.call_count, 1)
        self.assertEqual(self.disk()['Cara'], record('Cara'))

    def test_rejected_names_do_not_save(self):
        for bad in ['', '   ', 'Eric', 'eric', ' ERIC ', 'x' * 31, None]:
            with self.subTest(name=bad):
                with mock.patch.object(self.sb, 'save_users_to_file') as save:
                    with self.assertRaises(B.SaltyBetError):
                        self.sb.add_user(bad)
                save.assert_not_called()
        self.assertEqual(list(self.sb.users), ['Eric'])

    def test_unicode_name_round_trips(self):
        self.sb.add_user('Zoë 🥊')
        self.sb.close()
        sb = self.make()
        self.assertIn('Zoë 🥊', sb.users)

    def test_unicode_name_on_a_console_without_emoji(self):
        # A Windows console is often cp1252: printing the name must not
        # raise UnicodeEncodeError (and so fail the add after saving).
        import io
        raw = io.BytesIO()
        console = io.TextIOWrapper(raw, encoding='cp1252')
        with mock.patch.object(sys, 'stdout', console):
            self.assertEqual(self.sb.add_user('Zo\xeb \U0001F94A'),
                             ('Zo\xeb \U0001F94A', True))
            console.flush()
        self.assertIn(b"User 'Zo\xeb ?' added", raw.getvalue())
        self.assertIn('Zo\xeb \U0001F94A', self.disk())

    def test_save_failure_is_reported(self):
        with mock.patch.object(B.os, 'replace', side_effect=OSError('ro')):
            name, saved = self.sb.add_user('Cara')
        self.assertFalse(saved)
        self.assertIn('ro', self.sb.last_save_error)
        self.assertIn('Cara', self.sb.users)

    def test_name_matches_key_after_add(self):
        # B12: a user named after another's key can't create two records
        # with the same name any more.
        self.sb.add_user('Bob')
        for key, rec in self.disk().items():
            self.assertEqual(key, rec['name'])


class DeleteUserTests(TempDirTest):

    def setUp(self):
        super().setUp()
        self.write({'Eric': record('Eric', 500, 2, 1), 'Cara': record('Cara'),
                    'Bob': record('Bob', 42)})
        self.sb = self.make()

    def test_delete_saves_and_persists(self):
        self.assertTrue(self.sb.delete_user('Cara'))
        self.assertEqual(list(self.sb.users), ['Eric', 'Bob'])
        self.assertEqual(self.disk(), {'Eric': record('Eric', 500, 2, 1),
                                       'Bob': record('Bob', 42)})
        self.sb.close()
        sb = self.make()
        self.assertEqual(list(sb.users), ['Eric', 'Bob'])
        self.assertEqual(sb.users['Eric'].wrestlebucks, 500)

    def test_deleted_name_can_be_added_again(self):
        self.sb.delete_user('Cara')
        self.sb.add_user('cara')
        self.assertEqual(self.sb.users['cara'].wrestlebucks, 1000)

    def test_unknown_user_is_refused(self):
        for bad in ['Nobody', 'eric', ' Eric', '', None]:
            with self.subTest(name=bad):
                with mock.patch.object(self.sb, 'save_users_to_file') as save:
                    with self.assertRaisesRegex(B.SaltyBetError, 'not found'):
                        self.sb.delete_user(bad)
                save.assert_not_called()
        self.assertEqual(len(self.sb.users), 3)

    def test_open_bet_is_refused(self):
        self.sb.setup_match('One on One', ['A', 'B'])
        self.sb.place_bet('Bob', 'A', 40)
        with mock.patch.object(self.sb, 'save_users_to_file') as save:
            with self.assertRaisesRegex(B.SaltyBetError, 'open bet'):
                self.sb.delete_user('Bob')
        save.assert_not_called()
        self.assertIn('Bob', self.sb.users)
        self.assertEqual(self.sb.pending_amount('Bob'), 40)
        # A user without a bet on the same match can still be deleted.
        self.assertTrue(self.sb.delete_user('Cara'))
        # Once the match is cancelled, Bob can be deleted.
        self.sb.cancel_match()
        self.assertTrue(self.sb.delete_user('Bob'))
        self.assertNotIn('Bob', self.disk())

    def test_refused_while_saving_is_blocked(self):
        self.write('{"Eric": ')  # truncated JSON
        self.sb.close()
        sb = self.make()
        self.assertTrue(sb.load_failed)
        sb.users = {'Eric': B.User('Eric')}  # pretend something is in memory
        with self.assertRaisesRegex(B.SaltyBetError, 'saving is disabled'):
            sb.delete_user('Eric')
        self.assertIn('Eric', sb.users)
        with open(self.path) as f:
            self.assertEqual(f.read(), '{"Eric": ')

    def test_can_delete_user_matches_delete_user(self):
        self.assertIsNone(self.sb.can_delete_user('Cara'))
        self.assertRegex(self.sb.can_delete_user('Nobody'), 'not found')
        self.sb.setup_match('One on One', ['A', 'B'])
        self.sb.place_bet('Bob', 'A', 40)
        self.assertRegex(self.sb.can_delete_user('Bob'), 'open bet')
        self.sb.load_failed = True
        self.assertRegex(self.sb.can_delete_user('Cara'), 'saving is disabled')
        with self.assertRaisesRegex(B.SaltyBetError, 'saving is disabled'):
            self.sb.delete_user('Cara')

    def test_save_failure_restores_user(self):
        with mock.patch.object(B.os, 'replace', side_effect=OSError('ro')):
            saved = self.sb.delete_user('Cara')
        self.assertFalse(saved)
        self.assertIn('ro', self.sb.last_save_error)
        self.assertEqual(list(self.sb.users), ['Eric', 'Cara', 'Bob'])
        self.assertIn('Cara', self.disk())


class SetBalanceTests(TempDirTest):

    def setUp(self):
        super().setUp()
        self.write({'Eric': record('Eric', 500, 2, 1), 'Cara': record('Cara'),
                    'Bob': record('Bob', 42)})
        self.sb = self.make()

    def test_set_balance_saves_and_persists(self):
        self.assertTrue(self.sb.set_balance('Eric', 12345))
        self.assertEqual(self.sb.users['Eric'].wrestlebucks, 12345)
        # Only the balance changes; the record keeps its wins and losses.
        self.assertEqual(self.disk()['Eric'], record('Eric', 12345, 2, 1))
        self.sb.close()
        sb = self.make()
        self.assertEqual(sb.users['Eric'].wrestlebucks, 12345)
        self.assertEqual((sb.users['Eric'].wins, sb.users['Eric'].losses),
                         (2, 1))

    def test_bounds(self):
        self.assertTrue(self.sb.set_balance('Bob', B.MAX_BALANCE))
        self.assertEqual(self.disk()['Bob']['wrestlebucks'], B.MAX_BALANCE)
        self.assertEqual(B.MAX_BALANCE, 1_000_000_000)

    def test_bad_amounts_are_refused(self):
        cases = [(-1, 'negative'), (-1000, 'negative'),
                 (B.MAX_BALANCE + 1, 'at most'), (10 ** 30, 'at most'),
                 (12.5, 'whole number'), (100.0, 'whole number'),
                 ('100', 'whole number'), ('abc', 'whole number'),
                 (None, 'whole number'), (True, 'whole number'),
                 (float('nan'), 'whole number')]
        for bad, message in cases:
            with self.subTest(amount=bad):
                with mock.patch.object(self.sb, 'save_users_to_file') as save:
                    with self.assertRaisesRegex(B.SaltyBetError, message):
                        self.sb.set_balance('Eric', bad)
                save.assert_not_called()
        self.assertEqual(self.sb.users['Eric'].wrestlebucks, 500)
        self.assertEqual(self.disk()['Eric']['wrestlebucks'], 500)

    def test_unknown_user_is_refused(self):
        for bad in ['Nobody', 'eric', ' Eric', '', None]:
            with self.subTest(name=bad):
                with self.assertRaisesRegex(B.SaltyBetError, 'not found'):
                    self.sb.set_balance(bad, 10)
        self.assertEqual(set(self.disk()), {'Eric', 'Cara', 'Bob'})

    def test_open_bet_is_refused_until_match_ends(self):
        self.sb.setup_match('One on One', ['A', 'B'])
        self.sb.place_bet('Bob', 'A', 40)
        self.assertRegex(self.sb.can_set_balance('Bob'), 'open bet')
        with mock.patch.object(self.sb, 'save_users_to_file') as save:
            with self.assertRaisesRegex(B.SaltyBetError, 'open bet'):
                self.sb.set_balance('Bob', 5)
        save.assert_not_called()
        self.assertEqual(self.sb.users['Bob'].wrestlebucks, 42)
        # Users without a bet on the same match can still be edited.
        self.assertIsNone(self.sb.can_set_balance('Cara'))
        self.assertTrue(self.sb.set_balance('Cara', 7))
        # Once the match is resolved (or cancelled), Bob can be edited.
        self.sb.resolve_match('A')
        self.assertIsNone(self.sb.can_set_balance('Bob'))
        self.assertTrue(self.sb.set_balance('Bob', 5))
        self.sb.setup_match('One on One', ['A', 'B'])
        self.sb.place_bet('Bob', 'A', 5)
        self.sb.cancel_match()
        self.assertTrue(self.sb.set_balance('Bob', 6))
        self.assertEqual(self.disk()['Bob']['wrestlebucks'], 6)

    def test_refused_while_saving_is_blocked(self):
        self.write('{"Eric": ')  # truncated JSON
        self.sb.close()
        sb = self.make()
        self.assertTrue(sb.load_failed)
        sb.users = {'Eric': B.User('Eric')}  # pretend something is in memory
        self.assertRegex(sb.can_set_balance('Eric'), 'saving is disabled')
        with self.assertRaisesRegex(B.SaltyBetError, 'saving is disabled'):
            sb.set_balance('Eric', 5)
        self.assertEqual(sb.users['Eric'].wrestlebucks, 1000)
        with open(self.path) as f:
            self.assertEqual(f.read(), '{"Eric": ')

    def test_save_failure_restores_balance(self):
        with mock.patch.object(B.os, 'replace', side_effect=OSError('ro')):
            saved = self.sb.set_balance('Eric', 9999)
        self.assertFalse(saved)
        self.assertIn('ro', self.sb.last_save_error)
        self.assertEqual(self.sb.users['Eric'].wrestlebucks, 500)
        self.assertEqual(self.disk()['Eric']['wrestlebucks'], 500)

    def test_zero_balance_gets_hand_out_at_next_match_result(self):
        # Setting 0 is kept as is; the usual bankruptcy rule then applies.
        self.sb.rng = FixedRng(77)
        self.assertTrue(self.sb.set_balance('Bob', 0))
        self.assertEqual(self.disk()['Bob']['wrestlebucks'], 0)
        self.assertEqual(self.sb.quick_stakes('Bob')['all_in'], 0)
        self.sb.setup_match('One on One', ['A', 'B'])
        with self.assertRaisesRegex(B.SaltyBetError, 'Insufficient'):
            self.sb.place_bet('Bob', 'A', 1)
        outcome = self.sb.resolve_match('A')
        self.assertEqual(outcome['refills'], [('Bob', 77, 77)])
        self.assertEqual(self.disk()['Bob']['wrestlebucks'], 77)

    def test_zero_balance_gets_hand_out_at_next_start(self):
        self.assertTrue(self.sb.set_balance('Bob', 0))
        self.sb.close()
        sb = self.make()
        sb.rng = FixedRng(55)
        refills, saved = sb.startup_refill()
        self.assertEqual(refills, [('Bob', 55, 55)])
        self.assertTrue(saved)


class LockTests(TempDirTest):
    """B6: a second instance on the same file must not overwrite the first."""

    def test_second_instance_refused(self):
        self.write({'Eric': record('Eric')})
        a = self.make()
        with self.assertRaises(B.AlreadyRunningError):
            B.SaltyBet(data_file=self.path)
        a.close()
        b = self.make()  # lock released by close()
        self.assertIn('Eric', b.users)

    def test_lock_released_when_process_dies(self):
        code = ('import sys, os; sys.path.insert(0, %r); '
                'sys.dont_write_bytecode = True\n'
                'import SaltyBet as B\n'
                'B.SaltyBet(data_file=%r)\n'
                'os._exit(0)\n' % (ROOT, self.path))
        subprocess.run([sys.executable, '-c', code], check=True,
                       stdout=subprocess.DEVNULL)
        self.make()  # would raise if the dead process still held it

    def test_context_manager(self):
        with B.SaltyBet(data_file=self.path) as sb:
            self.assertIsNotNone(sb._lock_file)
        self.assertIsNone(sb._lock_file)
        self.make()


class DataLocationTests(TempDirTest):
    """B7: one fixed location, existing data is read before starting fresh."""

    def setUp(self):
        super().setUp()
        self.target = os.path.join(self.dir, 'data', 'saltybet',
                                   'saltybet_users.json')
        self.legacy = os.path.join(self.dir, 'old', 'saltybet_users.json')
        os.makedirs(os.path.dirname(self.legacy))
        p1 = mock.patch.object(B, 'default_data_file',
                               return_value=self.target)
        p2 = mock.patch.object(B, 'legacy_data_files', return_value=[
            B.Path(self.dir, 'missing.json'), B.Path(self.legacy)])
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)

    def open_default(self):
        sb = B.SaltyBet()
        self.addCleanup(sb.close)
        return sb

    def test_legacy_file_is_copied_on_first_start(self):
        with open(self.legacy, 'w') as f:
            json.dump({'Eric': record('Eric', 1310)}, f)
        sb = self.open_default()
        self.assertEqual(sb.data_file, self.target)
        self.assertEqual(sb.migrated_from, self.legacy)
        self.assertEqual(sb.users['Eric'].wrestlebucks, 1310)
        self.assertTrue(os.path.exists(self.legacy))  # left in place

    def test_existing_target_wins_over_legacy(self):
        os.makedirs(os.path.dirname(self.target))
        with open(self.target, 'w') as f:
            json.dump({'Adam': record('Adam')}, f)
        with open(self.legacy, 'w') as f:
            json.dump({'Eric': record('Eric')}, f)
        sb = self.open_default()
        self.assertIsNone(sb.migrated_from)
        self.assertEqual(list(sb.users), ['Adam'])

    def test_fresh_start_without_any_file(self):
        sb = self.open_default()
        self.assertEqual(sb.users, {})
        self.assertEqual(sb.data_file, self.target)

    def test_unwritable_target_falls_back_to_legacy_file(self):
        with open(self.legacy, 'w') as f:
            json.dump({'Eric': record('Eric')}, f)
        with mock.patch.object(B.shutil, 'copy2', side_effect=PermissionError):
            sb = self.open_default()
        self.assertEqual(sb.data_file, self.legacy)
        self.assertIn('Eric', sb.users)

    def write_legacy(self, users):
        with open(self.legacy, 'w') as f:
            json.dump(users, f)
        with open(self.legacy, 'rb') as f:
            return f.read()

    def assert_legacy_intact(self, content):
        with open(self.legacy, 'rb') as f:
            self.assertEqual(f.read(), content)

    def test_partial_target_with_legacy_present_is_not_migrated(self):
        # A half-written target from before this fix (or any corrupt target)
        # counts as existing data: migration is skipped, the load fails,
        # a .corrupt copy is kept and saving is blocked. The legacy file is
        # left alone, so the user can still recover from it by hand.
        legacy = self.write_legacy({'Eric': record('Eric', 1310)})
        os.makedirs(os.path.dirname(self.target))
        with open(self.target, 'wb') as f:
            f.write(legacy[:len(legacy) // 2])
        sb = self.open_default()
        self.assertIsNone(sb.migrated_from)
        self.assertEqual(sb.data_file, self.target)
        self.assertTrue(sb.load_failed)
        self.assertIsNotNone(sb.corrupt_backup)
        self.assertFalse(sb.save_users_to_file())
        self.assert_legacy_intact(legacy)

    def test_interrupted_copy_leaves_no_partial_target_and_retries(self):
        legacy = self.write_legacy({'Eric': record('Eric', 1310)})
        real_copy2 = shutil.copy2

        def partial_copy_then_die(src, dst, *a, **kw):
            with open(src, 'rb') as fi, open(dst, 'wb') as fo:
                fo.write(fi.read()[:10])
            raise KeyboardInterrupt  # stand-in for the process being killed

        with mock.patch.object(B.shutil, 'copy2',
                               side_effect=partial_copy_then_die):
            with self.assertRaises(KeyboardInterrupt):
                B.SaltyBet()
        self.assertFalse(os.path.exists(self.target))
        self.assertFalse(os.path.exists(self.target + '.tmp'))
        self.assert_legacy_intact(legacy)

        # The next start retries the migration and gets the full file.
        self.assertIs(B.shutil.copy2, real_copy2)
        sb = self.open_default()
        self.assertEqual(sb.migrated_from, self.legacy)
        self.assertEqual(sb.data_file, self.target)
        self.assertEqual(sb.users['Eric'].wrestlebucks, 1310)
        self.assertFalse(os.path.exists(self.target + '.tmp'))

    def test_failed_replace_falls_back_and_retries_next_start(self):
        legacy = self.write_legacy({'Eric': record('Eric', 1310)})
        with mock.patch.object(B.os, 'replace',
                               side_effect=OSError('disk gone')):
            sb = B.SaltyBet(lock=False)
        self.assertEqual(sb.data_file, self.legacy)  # old fallback kept
        self.assertIn('Eric', sb.users)
        self.assertFalse(os.path.exists(self.target))
        self.assertFalse(os.path.exists(self.target + '.tmp'))
        self.assert_legacy_intact(legacy)

        sb = self.open_default()
        self.assertEqual(sb.migrated_from, self.legacy)
        self.assertEqual(sb.data_file, self.target)

    def test_stale_tmp_from_a_killed_copy_is_replaced(self):
        # A hard kill (no cleanup) can leave <target>.tmp behind; it is
        # never read and the next start copies over it.
        legacy = self.write_legacy({'Eric': record('Eric', 1310)})
        os.makedirs(os.path.dirname(self.target))
        with open(self.target + '.tmp', 'wb') as f:
            f.write(legacy[:10])
        sb = self.open_default()
        self.assertEqual(sb.migrated_from, self.legacy)
        self.assertEqual(sb.users['Eric'].wrestlebucks, 1310)
        self.assertFalse(os.path.exists(self.target + '.tmp'))

    def test_no_test_write_files(self):
        before = set(os.listdir(ROOT))
        self.open_default()
        self.assertEqual(set(os.listdir(ROOT)) - before, set())



class StartOverTests(TempDirTest):
    """Start over after a failed load is only allowed with a backup copy."""

    def setUp(self):
        super().setUp()
        self.write('{"Eric": ')  # truncated JSON

    def test_no_backup_refuses_start_over(self):
        with mock.patch.object(B.SaltyBet, '_backup_corrupt_file',
                               return_value=None):
            sb = self.make()
        self.assertTrue(sb.load_failed)
        self.assertIsNone(sb.corrupt_backup)
        self.assertFalse(sb.can_start_over())
        with self.assertRaises(B.SaltyBetError) as cm:
            sb.start_over()
        self.assertIn('could NOT be made', str(cm.exception))
        self.assertIn('copy the data file', str(cm.exception))
        self.assertTrue(sb.load_failed)
        self.assertFalse(sb.save_users_to_file())
        with open(self.path) as f:
            self.assertEqual(f.read(), '{"Eric": ')

    def test_with_backup_start_over_allows_saving(self):
        sb = self.make()
        self.assertIsNotNone(sb.corrupt_backup)
        self.assertTrue(sb.can_start_over())
        sb.start_over()
        self.assertFalse(sb.load_failed)
        self.assertEqual(sb.users, {})
        self.assertTrue(sb.save_users_to_file())
        with open(sb.corrupt_backup) as f:
            self.assertEqual(f.read(), '{"Eric": ')

    def test_without_start_over_saving_stays_blocked(self):
        sb = self.make()
        self.assertTrue(sb.load_failed)
        self.assertFalse(sb.save_users_to_file())

    def test_start_over_refused_after_a_good_load(self):
        self.write({'Eric': record('Eric')})
        sb = self.make()
        self.assertFalse(sb.can_start_over())
        with self.assertRaises(B.SaltyBetError):
            sb.start_over()
        self.assertIn('Eric', sb.users)


class BetChangeTests(TempDirTest):
    """Changing and withdrawing bets, quick stakes, startup hand-outs."""

    def setUp(self):
        super().setUp()
        self.write({'Eric': record('Eric', 1000), 'Adam': record('Adam', 3)})
        self.sb = self.make()
        self.sb.setup_match('Triple Threat', ['A', 'B', 'C'])

    def test_replace_changes_side_and_stake(self):
        self.sb.place_bet('Eric', 'A', 100)
        with self.assertRaises(B.SaltyBetError):
            self.sb.place_bet('Eric', 'B', 200)
        self.sb.place_bet('Eric', 'B', 200, replace=True)
        self.assertEqual(self.sb.bets['Eric'], {'wrestler': 'B', 'amount': 200})
        self.assertEqual(self.sb.users['Eric'].wrestlebucks, 1000)

    def test_replace_is_validated_and_keeps_old_bet(self):
        self.sb.place_bet('Eric', 'A', 100)
        with self.assertRaises(B.SaltyBetError):
            self.sb.place_bet('Eric', 'A', 5000, replace=True)
        with self.assertRaises(B.SaltyBetError):
            self.sb.place_bet('Eric', 'Z', 10, replace=True)
        self.assertEqual(self.sb.bets['Eric'], {'wrestler': 'A', 'amount': 100})

    def test_withdraw(self):
        self.sb.place_bet('Eric', 'A', 100)
        self.assertEqual(self.sb.withdraw_bet('Eric'),
                         {'wrestler': 'A', 'amount': 100})
        self.assertNotIn('Eric', self.sb.bets)
        self.assertIsNone(self.sb.can_delete_user('Eric'))
        with self.assertRaises(B.SaltyBetError):
            self.sb.withdraw_bet('Eric')

    def test_quick_stakes(self):
        self.assertEqual(self.sb.quick_stakes('Eric'),
                         {'quarter': 250, 'half': 500, 'all_in': 1000})
        # Rounded down but never 0 while there is money.
        self.assertEqual(self.sb.quick_stakes('Adam'),
                         {'quarter': 1, 'half': 1, 'all_in': 3})
        for amount in self.sb.quick_stakes('Adam').values():
            self.sb.place_bet('Adam', 'A', amount, replace=True)
        self.sb.users['Adam'].wrestlebucks = 0
        self.assertEqual(self.sb.quick_stakes('Adam'),
                         {'quarter': 0, 'half': 0, 'all_in': 0})

    def test_startup_refill(self):
        self.assertEqual(self.sb.startup_refill(), ([], None))
        self.sb.cancel_match()
        self.sb.users['Adam'].wrestlebucks = 0
        self.sb.rng = FixedRng(77)
        refills, saved = self.sb.startup_refill()
        self.assertEqual(refills, [('Adam', 77, 77)])
        self.assertTrue(saved)
        self.assertEqual(self.disk()['Adam']['wrestlebucks'], 77)


class DefaultPathTests(TempDirTest):

    def test_platform_defaults(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ('SALTYBET_DATA_FILE', 'XDG_DATA_HOME')}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(B.sys, 'platform', 'linux'):
            self.assertEqual(
                B.default_data_file(),
                os.path.join(os.path.expanduser('~'), '.local', 'share',
                             'saltybet', 'saltybet_users.json'))
            os.environ['XDG_DATA_HOME'] = self.dir
            self.assertEqual(B.default_data_file(), os.path.join(
                self.dir, 'saltybet', 'saltybet_users.json'))
            os.environ['SALTYBET_DATA_FILE'] = self.path
            self.assertEqual(B.default_data_file(), self.path)


class NameValidationTests(TempDirTest):
    """N1, N11: names must be valid, visible, normalized text."""

    def setUp(self):
        super().setUp()
        self.write({'Eric': record('Eric')})
        self.sb = self.make()

    def test_unencodable_names_are_rejected_and_not_saved(self):
        # N1: a lone surrogate was saved, then every web response failed.
        before = self.disk()
        for bad in ['Bad\ud800', '\udc00', 'x\udfffy']:
            with self.subTest(name=ascii(bad)):
                with self.assertRaises(B.SaltyBetError):
                    self.sb.add_user(bad)
        self.assertEqual(list(self.sb.users), ['Eric'])
        self.assertEqual(self.disk(), before)

    def test_unencodable_wrestler_names_are_rejected(self):
        with self.assertRaises(B.SaltyBetError):
            self.sb.setup_match('One on One', ['A', 'B\ud800'])
        self.assertIsNone(self.sb.current_match)

    def test_control_and_format_characters_are_rejected(self):
        # N11: invisible or look-alike names.
        bad = ['line\nbreak', 'tab\tx', 'Eric​', '‮evil',
               'a b', 'nul\x00', 'Er‍ic', '‍']
        for name in bad:
            with self.subTest(name=ascii(name)):
                with self.assertRaises(B.SaltyBetError):
                    self.sb.add_user(name)
                with self.assertRaises(B.SaltyBetError):
                    self.sb.setup_match('One on One', ['A', name])
        self.assertEqual(list(self.sb.users), ['Eric'])

    def test_names_are_nfc_normalized(self):
        name, saved = self.sb.add_user('Zoë')  # decomposed "Zoë"
        self.assertEqual((name, saved), ('Zoë', True))
        self.assertIn('Zoë', self.disk())
        with self.assertRaises(B.SaltyBetError):
            self.sb.add_user('ZOË')  # composed, other case
        m = self.sb.setup_match('One on One', ['Zoë', 'B'])
        with self.assertRaises(B.SaltyBetError):
            self.sb.setup_match('One on One', ['Zoë', 'zoë'])
        self.assertEqual(m['wrestlers'], ['Zoë', 'B'])

    def test_emoji_sequences_and_ordinary_names_are_allowed(self):
        for good in ['\U0001F468‍\U0001F469‍\U0001F467',
                     'AC/DC ü', 'José María', 'Kai Lee']:
            with self.subTest(name=ascii(good)):
                self.sb.add_user(good)
        self.sb.close()
        self.assertEqual(len(self.make().users), 5)

    def test_unencodable_name_in_file_is_a_failed_load_not_a_drop(self):
        # The file is kept as is, a copy is made and saving stays blocked.
        content = ('{"Eric": %s, "Bad\\ud800": %s}' % (
            json.dumps(record('Eric')),
            json.dumps(record('Bad\ud800')))).encode('ascii')
        self.sb.close()
        with open(self.path, 'wb') as f:
            f.write(content)
        sb = self.make()
        self.assertTrue(sb.load_failed)
        self.assertIn('surrogate', sb.load_error)
        self.assertEqual(sb.users, {})
        with open(sb.corrupt_backup, 'rb') as f:
            self.assertEqual(f.read(), content)
        self.assertFalse(sb.save_users_to_file())
        with self.assertRaises(B.SaltyBetError):
            sb.add_user('Cara')
        self.assertEqual(sb.users, {})
        with open(self.path, 'rb') as f:
            self.assertEqual(f.read(), content)

    def test_existing_names_with_old_rules_still_load(self):
        # Names saved by older versions that are valid text but would be
        # refused today (not NFC, control characters) still load, so an
        # existing file never becomes unloadable because of the new rules.
        self.sb.close()
        self.write({'Zoë': record('Zoë'),
                    'line\nbreak': record('line\nbreak')})
        sb = self.make()
        self.assertFalse(sb.load_failed)
        self.assertEqual(set(sb.users), {'Zoë', 'line\nbreak'})
        with self.assertRaises(B.SaltyBetError):
            sb.add_user('Zoë')  # same visible name


class MigrationRaceTests(TempDirTest):
    """N2: two first starts at once must not end up on different files."""

    def setUp(self):
        super().setUp()
        self.target = os.path.join(self.dir, 'data', 'saltybet_users.json')
        self.legacy = os.path.join(self.dir, 'legacy.json')
        with open(self.legacy, 'w') as f:
            json.dump({'Eric': record('Eric', 1310)}, f)
        p1 = mock.patch.object(B, 'default_data_file',
                               return_value=self.target)
        p2 = mock.patch.object(B, 'legacy_data_files',
                               return_value=[B.Path(self.legacy)])
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)

    def other_start(self):
        """Start a second SaltyBet in another process; return what it got."""
        code = ('import sys; sys.path.insert(0, %r); '
                'sys.dont_write_bytecode = True\n'
                'import pathlib, SaltyBet as B\n'
                'B.default_data_file = lambda: %r\n'
                'B.legacy_data_files = lambda: [pathlib.Path(%r)]\n'
                'try:\n'
                '    sb = B.SaltyBet()\n'
                'except B.AlreadyRunningError:\n'
                '    print("RESULT refused")\n'
                'else:\n'
                '    print("RESULT", sb.data_file)\n'
                % (ROOT, self.target, self.legacy))
        out = subprocess.run([sys.executable, '-c', code], check=True,
                             capture_output=True, text=True).stdout
        return [l for l in out.splitlines() if l.startswith('RESULT')][0][7:]

    def test_second_start_during_migration_is_refused(self):
        real_copy2 = shutil.copy2
        seen = []

        def copy_while_another_copy_starts(src, dst, *a, **kw):
            seen.append(self.other_start())
            return real_copy2(src, dst, *a, **kw)

        with mock.patch.object(B.shutil, 'copy2',
                               side_effect=copy_while_another_copy_starts):
            sb = B.SaltyBet()
        self.addCleanup(sb.close)
        self.assertEqual(seen, ['refused'])
        self.assertEqual(sb.data_file, self.target)
        self.assertEqual(sb.migrated_from, self.legacy)
        self.assertEqual(sb.users['Eric'].wrestlebucks, 1310)

    def test_failed_copy_uses_target_if_it_exists_now(self):
        def another_writer_finished_first(src, dst, *a, **kw):
            os.makedirs(os.path.dirname(self.target), exist_ok=True)
            with open(self.target, 'w') as f:
                json.dump({'Eric': record('Eric', 1310)}, f)
            raise FileNotFoundError(dst)

        with mock.patch.object(B.shutil, 'copy2',
                               side_effect=another_writer_finished_first):
            sb = B.SaltyBet()
        self.addCleanup(sb.close)
        self.assertEqual(sb.data_file, self.target)
        self.assertIn('Eric', sb.users)

    def test_fallback_to_legacy_file_locks_it(self):
        with mock.patch.object(B.shutil, 'copy2', side_effect=PermissionError):
            sb = B.SaltyBet()
        self.addCleanup(sb.close)
        self.assertEqual(sb.data_file, self.legacy)
        with self.assertRaises(B.AlreadyRunningError):
            B.SaltyBet(data_file=self.legacy)
        sb.close()
        B.SaltyBet(data_file=self.legacy).close()

    @unittest.skipIf(WINDOWS, POSIX_MODES)
    def test_unwritable_target_dir_uses_locked_legacy_file(self):
        if running_as_root():
            self.skipTest('root ignores permissions')
        parent = os.path.dirname(self.target)
        os.makedirs(parent)
        os.chmod(parent, 0o555)
        self.addCleanup(os.chmod, parent, 0o755)
        sb = B.SaltyBet()
        self.addCleanup(sb.close)
        self.assertEqual(sb.data_file, self.legacy)
        self.assertIn('Eric', sb.users)
        with self.assertRaises(B.AlreadyRunningError):
            B.SaltyBet(data_file=self.legacy)

    def test_save_never_uses_another_writers_temp_file(self):
        # Temp names are unique: a fixed <file>.tmp could be written or
        # moved into place by two writers at once.
        self.write({'Eric': record('Eric')})
        sb = B.SaltyBet(data_file=self.path, lock=False)
        other_tmp = self.path + '.tmp'
        with open(other_tmp, 'w') as f:
            f.write('another writer')
        sb.add_user('Cara')
        with open(other_tmp) as f:
            self.assertEqual(f.read(), 'another writer')
        self.assertEqual(set(self.disk()), {'Eric', 'Cara'})
        leftovers = [n for n in os.listdir(self.dir)
                     if n.endswith('.tmp') and n != 'users.json.tmp']
        self.assertEqual(leftovers, [])

    def test_stale_temp_files_are_removed_under_the_lock(self):
        self.write({'Eric': record('Eric')})
        for name in ('users.json.tmp', 'users.json.ab12_xyz.tmp'):
            with open(os.path.join(self.dir, name), 'w') as f:
                f.write('{')
        sb = self.make()
        self.assertIn('Eric', sb.users)
        self.assertEqual(sorted(n for n in os.listdir(self.dir)
                                if n.endswith('.tmp')), [])


class LockFileTests(TempDirTest):
    """N4: never run without the single-instance lock."""

    def setUp(self):
        super().setUp()
        if running_as_root():
            self.skipTest('root ignores permissions')
        self.write({'Eric': record('Eric')})

    def test_read_only_lock_file_still_locks(self):
        open(self.path + '.lock', 'w').close()
        os.chmod(self.path + '.lock', 0o444)
        a = self.make()
        self.assertIsNotNone(a._lock_file)
        with self.assertRaises(B.AlreadyRunningError):
            B.SaltyBet(data_file=self.path)
        a.add_user('FromA')
        a.close()
        b = self.make()
        self.assertIn('FromA', b.users)

    @unittest.skipIf(WINDOWS, 'a read-only handle can only be locked on '
                     'POSIX (flock); Windows needs the chmod repair')
    def test_lock_file_that_cannot_be_repaired_is_locked_read_only(self):
        open(self.path + '.lock', 'w').close()
        os.chmod(self.path + '.lock', 0o444)
        with mock.patch.object(B.os, 'chmod', side_effect=PermissionError):
            a = self.make()
            with self.assertRaises(B.AlreadyRunningError):
                B.SaltyBet(data_file=self.path)
        self.assertIsNotNone(a._lock_file)

    @unittest.skipIf(WINDOWS, POSIX_MODES)
    def test_no_lock_file_possible_refuses_to_start(self):
        os.chmod(self.dir, 0o555)
        self.addCleanup(os.chmod, self.dir, 0o755)
        before = self.disk()
        with self.assertRaises(B.LockUnavailableError) as cm:
            B.SaltyBet(data_file=self.path)
        self.assertIn('lock file', str(cm.exception))
        self.assertEqual(self.disk(), before)


class SymlinkAndModeTests(TempDirTest):
    """N5: saving keeps a symlinked data file a symlink, and its mode."""

    def test_symlinked_data_file_stays_a_symlink(self):
        real_dir = os.path.join(self.dir, 'synced')
        os.makedirs(real_dir)
        real = os.path.join(real_dir, 'real.json')
        with open(real, 'w') as f:
            json.dump({'Eric': record('Eric')}, f)
        link = os.path.join(self.dir, 'link.json')
        os.symlink(real, link)
        sb = B.SaltyBet(data_file=link)
        self.addCleanup(sb.close)
        sb.add_user('Cara')
        sb.add_user('Dee')
        self.assertTrue(os.path.islink(link))
        with open(real) as f:
            self.assertEqual(set(json.load(f)), {'Eric', 'Cara', 'Dee'})
        with open(real + '.bak') as f:  # .bak sits next to the real file
            self.assertEqual(set(json.load(f)), {'Eric', 'Cara'})
        self.assertEqual(sorted(os.listdir(real_dir)),
                         ['real.json', 'real.json.bak'])

    @unittest.skipIf(WINDOWS, POSIX_MODES)
    def test_file_mode_is_kept(self):
        self.write({'Eric': record('Eric')})
        os.chmod(self.path, 0o600)
        sb = self.make()
        sb.add_user('Cara')
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        os.chmod(self.path, 0o640)
        sb.add_user('Dee')
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o640)

    @unittest.skipIf(WINDOWS, POSIX_MODES)
    def test_new_file_gets_the_usual_mode(self):
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        sb = self.make()
        sb.add_user('Cara')
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o644)


if __name__ == '__main__':
    unittest.main()
