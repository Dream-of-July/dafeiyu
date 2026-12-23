"""Offline checks for the public API and private release content."""
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from catalog_mode import COUNTS, EXTENDED
from luo import _sdk_file, onebot_catalog as public, qq_broker, qq_policy as policy, qq_scaffold
from luo import sdk_shapes, selfupdate, snow_catalog, snow_tools
from test_selfupdate import APP, fake_tree, load_manager, write_patch

LOCAL = Path('luo/_sdk_local.json')


class Catalog(unittest.TestCase):
    def test_active_inventory_and_public_contract(self):
        self.assertEqual((APP / LOCAL).is_file(), EXTENDED)
        self.assertEqual(qq_scaffold.integrity(), COUNTS)
        self.assertEqual(snow_tools.search('', 300)['count'], COUNTS['total'])
        self.assertEqual(set(public.ACTIONS), set(public.SHAPES))
        self.assertEqual(len(public.ACTIONS), 40)
        self.assertEqual(public.OPEN_PARAMS, ())
        self.assertEqual(set(public.ITEMS), {'get_group_member_list', 'get_friend_list', 'get_group_list'})
        self.assertEqual(public.ITEMS['get_group_list'], public.SHAPES['get_group_info'][1])
        self.assertEqual(public.SHAPES['get_group_honor_info'][0], {'group_id': 'number', 'type': 'string'})
        self.assertEqual(public.SHAPES['get_forward_msg'][0], {'id': 'string'})
        self.assertEqual(public.SHAPES['get_record'][0], {'file': 'string', 'out_format': 'string'})
        if not EXTENDED:
            self.assertIs(snow_catalog.ACTIONS, public.ACTIONS)
            self.assertIs(sdk_shapes.SHAPES, public.SHAPES)
            self.assertIs(sdk_shapes.ITEMS, public.ITEMS)
            self.assertEqual(snow_tools.search('poke')['count'], 1)
            self.assertFalse(snow_tools.buildable('send_poke'))

    def test_public_tiers_and_scope_even_on_an_extended_machine(self):
        ctx = dict(room='42', peer='73', message='91')
        with patch.object(snow_catalog, 'ACTIONS', public.ACTIONS), \
                patch.object(sdk_shapes, 'SHAPES', public.SHAPES), \
                patch.object(sdk_shapes, 'OPEN_PARAMS', public.OPEN_PARAMS):
            self.assertEqual(policy.counts(), dict(total=40, free=24, grant=10, sealed=6))
            for action in ('get_credentials', 'get_login_info', 'set_restart', 'clean_cache'):
                self.assertEqual(policy.decide_call(action, {}, ctx, None)[0], 'sealed')
            for action in ('set_group_admin', 'set_group_name', 'set_group_kick'):
                verdict, request = policy.decide_call(action, dict(group_id=43), ctx, None)
                self.assertEqual((verdict, request['scope']), ('needs_grant', '43'))
            for action in ('get_group_msg_history', 'get_group_member_list', 'group_poke'):
                self.assertEqual(policy.decide_call(action, {}, ctx, None)[0], 'run')
                self.assertEqual(policy.decide_call(action, dict(group_id=43), ctx, None)[0], 'needs_grant')
            self.assertEqual(policy.decide_call('get_msg', dict(message_id=92), ctx, None)[0], 'refused')
            self.assertEqual(policy.decide_call('get_msg', dict(message_id=91), ctx, None)[0], 'run')

    def test_missing_action_cannot_be_granted_or_dispatched(self):
        wire = SimpleNamespace(connected=True, policy_call=lambda *a, **kw: self.fail('unexpected call'))
        broker = qq_broker.Broker(SimpleNamespace(app=SimpleNamespace(transport=wire)))
        absent = ['get_not_in_the_catalog', 'set_not_in_the_catalog']
        if not EXTENDED:
            absent.extend(['get_friend_msg_history', 'send_poke', 'delete_friend', 'send_packet'])
        for action in absent:
            self.assertEqual(qq_scaffold.describe(action)['mode'], 'unavailable')
            self.assertFalse(qq_scaffold.template(action)['fields'])
            self.assertFalse(snow_tools.buildable(action))
            with self.assertRaises(ValueError):
                broker.grants.request(action, '42')
            broker.grants.grants[action, 'all'] = 1
            self.assertFalse(broker.grants.allowed(action, '42'))
            self.assertEqual(broker.execute(action, {}, dict(room='42', peer='73'))['status'], 'unavailable')
        self.assertFalse(broker.grants.pending())

    def test_pending_action_cannot_be_approved_while_unavailable(self):
        grants = policy.Grants()
        request = grants.request('set_group_name', '42')
        with patch.object(snow_catalog, 'ACTIONS', {}):
            self.assertFalse(grants.pending())
            self.assertFalse(grants.decide(request, True))
        self.assertFalse(grants.allowed('set_group_name', '42'))
        self.assertEqual(grants.pending()[0]['id'], request)

    def test_only_absence_selects_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / LOCAL.name
            catalog, shapes = _sdk_file.load(local)
            self.assertIs(catalog['ACTIONS'], public.ACTIONS)
            self.assertIs(shapes['SHAPES'], public.SHAPES)
            for data in (b'', b'{', b'{}', b'{"sdk_shapes":{},"sdk_shapes":{}}',
                         b' ' * (_sdk_file.LIMIT + 1), b'\xff'):
                local.write_bytes(data)
                with self.assertRaisesRegex(RuntimeError, '_sdk_local.json'):
                    _sdk_file.load(local)
            if EXTENDED:
                data = (APP / LOCAL).read_bytes()
                local.write_bytes(data.replace(b'group_poke', b'group_fake'))
                with self.assertRaisesRegex(RuntimeError, '摘要'):
                    _sdk_file.load(local)
            local.unlink()
            local.symlink_to('absent')
            with self.assertRaisesRegex(RuntimeError, '_sdk_local.json'):
                _sdk_file.load(local)


@unittest.skipIf(sys.platform == 'win32', 'Packages and rolls back releases with the macOS manager')
class Release(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.manager = load_manager(root / 'install')
        self.manager.RELEASES.mkdir(parents=True)
        self.source = fake_tree(root / 'source')

    def test_installer_and_patch_trial_inherit_only_the_release_catalog(self):
        m = self.manager
        (self.source / 'luo/unrelated.json').write_bytes(b'{}')
        before = m.fingerprint(self.source)
        self.assertNotIn(LOCAL, m.contents(self.source))
        (self.source / LOCAL).write_bytes(b'private fixture')
        self.assertNotEqual(m.fingerprint(self.source), before)
        release = m.stage(m.fingerprint(self.source), self.source)
        self.assertFalse((release / 'luo/unrelated.json').exists())
        self.assertEqual((release / LOCAL).read_bytes(), b'private fixture')
        write_patch(m.HOME, 'ok', {'luo/pacing.py': 'VALUE = 2'})
        seen = []

        def trial(tree):
            seen.append((tree / LOCAL).read_bytes())
            (tree / LOCAL).write_bytes(b'test side effect')
            return True, 1, 0, 'OK'

        updater = selfupdate.SelfUpdate(m.HOME, release, manager=m, run_tests=trial)
        built = updater.prepare('ok')
        self.assertTrue(built['ok'])
        staging = Path(built['staging_dir'])
        self.addCleanup(shutil.rmtree, staging.parent)
        self.assertEqual(seen, [b'private fixture'])
        next_release = m.stage(m.fingerprint(staging), staging)
        self.assertEqual((next_release / LOCAL).read_bytes(), (release / LOCAL).read_bytes())

    def test_patch_and_trusted_snapshot_reject_add_change_and_removal(self):
        m = self.manager
        update = selfupdate.SelfUpdate(m.HOME, self.source, manager=m)
        snapshot = m.ROOT / 'run/tmp/candidate'
        shutil.copytree(self.source, snapshot)
        service = m.broker.Broker(m, self.source, 0, [])
        self.addCleanup(service.close)
        for original, candidate in ((None, b'added'), (b'original', b'changed'), (b'original', None)):
            for tree, value in ((self.source, original), (snapshot, candidate)):
                if value is None:
                    (tree / LOCAL).unlink(missing_ok=True)
                else:
                    (tree / LOCAL).write_bytes(value)
            for name in (str(LOCAL), str(LOCAL).upper()):
                write_patch(m.HOME, 'bad', {name: 'changed'})
                self.assertTrue(update.evaluate('bad')['refused'])
                self.assertFalse(update.prepare('bad')['ok'])
            with patch.object(m.broker, 'run_tests') as run:
                with self.assertRaises(m.broker.Refused):
                    service.test(str(snapshot), lambda: False)
                run.assert_not_called()
            self.assertFalse(service.tickets)
