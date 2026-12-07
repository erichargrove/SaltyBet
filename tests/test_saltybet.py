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


class DeleteUserGUITests(TempDirTest):
    """The Delete User button path, with dialogs patched."""

    def setUp(self):
        super().setUp()
        try:
            import SaltyBetGUI
        except ImportError as e:  # no tkinter
            self.skipTest(f"tkinter not available: {e}")
        self.gui_mod = SaltyBetGUI
        self.write({'Eric': record('Eric', 500), '007': record('007', 7)})
        self.sb = self.make()

    def run_delete(self, selected, answer=True):
        fake = mock.Mock(salty_bet=self.sb)
        fake.selected_user_name.return_value = selected
        with mock.patch.object(self.gui_mod, 'messagebox') as mb:
            mb.askyesno.return_value = answer
            self.gui_mod.SaltyBetGUI.delete_user_gui(fake)
        return fake, mb

    def test_confirmed_delete(self):
        fake, mb = self.run_delete('Eric')
        text = mb.askyesno.call_args[0][1]
        self.assertIn("'Eric'", text)
        self.assertIn('500 WrestleBucks', text)
        self.assertNotIn('Eric', self.sb.users)
        self.assertNotIn('Eric', self.disk())
        fake.update_display.assert_called_once()
        mb.showinfo.assert_called_once()
        fake.warn_save_failed.assert_not_called()

    def test_declined_delete_changes_nothing(self):
        fake, mb = self.run_delete('Eric', answer=False)
        self.assertIn('Eric', self.sb.users)
        self.assertIn('Eric', self.disk())
        fake.update_display.assert_not_called()

    def test_no_selection(self):
        fake, mb = self.run_delete(None)
        mb.askyesno.assert_not_called()
        mb.showerror.assert_called_once()

    def test_open_bet_shows_error(self):
        self.sb.setup_match('One on One', ['A', 'B'])
        self.sb.place_bet('Eric', 'A', 10)
        fake, mb = self.run_delete('Eric')
        mb.askyesno.assert_not_called()
        self.assertIn('open bet', mb.showerror.call_args[0][1])
        self.assertIn('Eric', self.sb.users)

    def test_saving_blocked_shows_error_without_confirm(self):
        self.sb.close()
        self.write('{"Eric": ')  # truncated JSON
        self.sb = self.make()
        self.assertTrue(self.sb.load_failed)
        self.sb.users = {'Eric': B.User('Eric')}  # pretend something is shown
        fake, mb = self.run_delete('Eric')
        mb.askyesno.assert_not_called()
        self.assertIn('saving is disabled', mb.showerror.call_args[0][1])
        self.assertIn('Eric', self.sb.users)
        with open(self.path) as f:
            self.assertEqual(f.read(), '{"Eric": ')

    def test_unknown_user_shows_error_without_confirm(self):
        fake, mb = self.run_delete('Nobody')
        mb.askyesno.assert_not_called()
        self.assertIn('not found', mb.showerror.call_args[0][1])
        fake.update_display.assert_called_once()

    def test_save_failure_warns(self):
        with mock.patch.object(B.os, 'replace', side_effect=OSError('ro')):
            fake, mb = self.run_delete('Eric')
        fake.warn_save_failed.assert_called_once()
        mb.showinfo.assert_not_called()
        self.assertIn('Eric', self.sb.users)

    def test_real_window_refreshes_lists(self):
        """Select a row in the real users list, delete it, check the lists."""
        self.sb.close()
        env = {'SALTYBET_DATA_FILE': self.path}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(self.gui_mod, 'messagebox') as mb:
            try:
                gui = self.gui_mod.SaltyBetGUI()
            except self.gui_mod.tk.TclError as e:  # no display
                self.skipTest(f"no display: {e}")
            self.addCleanup(gui.salty_bet.close)
            self.addCleanup(gui.root.destroy)
            mb.askyesno.return_value = True
            # Single selection: only one user can be picked for deletion.
            self.assertEqual(str(gui.users_tree.cget('selectmode')), 'browse')
            gui.betting_user_var.set('007')
            gui.users_tree.selection_set('007')
            self.assertEqual(gui.selected_user_name(), '007')
            gui.delete_user_gui()
        self.assertIn("'007' with 7 WrestleBucks", mb.askyesno.call_args[0][1])
        self.assertEqual(list(gui.users_tree.get_children()), ['Eric'])
        self.assertEqual(list(gui.betting_user_combo['values']), ['Eric'])
        self.assertEqual(gui.betting_user_var.get(), '')
        self.assertNotIn('007', gui.stats_text.get('1.0', 'end'))
        self.assertEqual(list(self.disk()), ['Eric'])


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



class LoadFailureDialogTests(TempDirTest):
    """A load failure with no backup copy must keep saving blocked."""

    def setUp(self):
        super().setUp()
        try:
            import SaltyBetGUI
        except ImportError as e:  # no tkinter
            self.skipTest(f"tkinter not available: {e}")
        self.gui_mod = SaltyBetGUI
        self.write('{"Eric": ')  # truncated JSON

    def run_dialog(self, sb, answer):
        fake = mock.Mock(salty_bet=sb)
        with mock.patch.object(self.gui_mod, 'messagebox') as mb:
            mb.askyesno.return_value = answer
            self.gui_mod.SaltyBetGUI.report_load_failure(fake)
        fake.update_status_bar.assert_called_once()
        return mb

    def test_no_backup_does_not_offer_start_over(self):
        with mock.patch.object(B.SaltyBet, '_backup_corrupt_file',
                               return_value=None):
            sb = self.make()
        self.assertTrue(sb.load_failed)
        self.assertIsNone(sb.corrupt_backup)
        mb = self.run_dialog(sb, answer=True)
        mb.askyesno.assert_not_called()
        text = mb.showerror.call_args[0][1]
        self.assertIn('could NOT be made', text)
        self.assertIn('copy the data file', text)
        self.assertNotIn('copy above is kept', text)
        self.assertTrue(sb.load_failed)
        self.assertFalse(sb.save_users_to_file())
        with open(self.path) as f:
            self.assertEqual(f.read(), '{"Eric": ')

    def test_with_backup_start_over_is_offered(self):
        sb = self.make()
        self.assertIsNotNone(sb.corrupt_backup)
        mb = self.run_dialog(sb, answer=True)
        mb.askyesno.assert_called_once()
        self.assertIn('copy above is kept', mb.askyesno.call_args[0][1])
        self.assertIn(sb.corrupt_backup, mb.showerror.call_args[0][1])
        self.assertFalse(sb.load_failed)
        self.assertTrue(sb.save_users_to_file())

    def test_with_backup_declining_keeps_saving_blocked(self):
        sb = self.make()
        self.run_dialog(sb, answer=False)
        self.assertTrue(sb.load_failed)
        self.assertFalse(sb.save_users_to_file())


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


if __name__ == '__main__':
    unittest.main()
