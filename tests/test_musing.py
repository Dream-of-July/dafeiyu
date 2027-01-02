"""What she thought before a reply: kept apart, shown to the owner, gone with the message."""
from contextlib import closing
import copy
import json
from pathlib import Path
import sqlite3
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import test_mate_live
import test_mate_private
import test_recovery
from test_owner_name import use_legacy_owner as setUpModule
from luo import anthropic, api_profiles, member_details, memory, model, musing, mate_live, person

ASIDE = dict(see='p1 在逗她', ideas=['回一句', '不接'])


def answer(chain='', **more):
    return musing.keep(dict(ASIDE, **more), chain)


class Shapes(unittest.TestCase):
    def test_direct_clients_discard_credentials_before_truncation(self):
        key = 'synthetic-vendor-key'
        env = dict(LUO_MODEL='m', LUO_ALLOW_REMOTE='1', LUO_API_KEY=key,
                   LUO_BASE_URL='https://api.openai.com/v1', ANTHROPIC_API_KEY=key)
        with sqlite3.connect(':memory:') as db:
            for thought in ('safe thought', 'x' * (musing.LONGEST - 2) + key, '\ud800'):
                wanted = 'safe thought' if thought == 'safe thought' else ''
                for style in ('chat', 'messages', 'responses'):
                    with self.subTest(style=style, thought=thought[:20]):
                        reply = test_recovery.Provider.reply(style, '{}')
                        if style == 'chat':
                            reply['choices'][0]['message']['reasoning_content'] = thought
                        elif style == 'messages':
                            reply['content'].insert(0, dict(type='thinking', thinking=thought))
                        else:
                            reply['output'] = [dict(type='reasoning', summary=[dict(text=thought)])]
                        route = dict(id='a'*32, base='https://example.test/v1', model='m', style=style)
                        clients = [(api_profiles.PaidModel(NS(meter=db), env, selection=(route, key)),
                                    patch.object(api_profiles, '_ask', return_value=copy.deepcopy(reply)))]
                        if style == 'chat':
                            clients.append((model.Model(db, env=env), patch.object(model, '_post', return_value=reply)))
                        elif style == 'messages':
                            clients.append((anthropic.ClaudeModel(db, env=env), patch.object(anthropic, '_post', return_value=reply)))
                        for client, mock in clients:
                            with mock:
                                self.assertEqual(musing.chain_of(client.generate('s', {}, [], 1)), wanted)

    def test_split_credentials_and_literal_tags(self):
        key = 'synthetic-vendor-key'
        parts = [dict(text=key[:10]), dict(text=key[10:])]
        self.assertEqual(musing.chain(dict(reasoning_details=parts), key), '')
        self.assertEqual(musing.responses([dict(type='reasoning', summary=parts)], key), '')
        blocks = [dict(type='thinking', thinking=part['text']) for part in parts]
        self.assertEqual(musing.claude(blocks, key), '')
        self.assertEqual(musing.chain(dict(content='{"say":["<think>literal</think>"]}')), '')

    def test_recreated_mind_does_not_reuse_erased_id(self):
        with sqlite3.connect(':memory:') as db, patch('time.time', return_value=101):
            musing.init(db)
            musing.save(db, '10', 'first', 100, ASIDE)
            ident = musing.ids(db, '10', ['first'])['first']
            musing.erase(db, '10')
            musing.save(db, '10', 'second', 101, ASIDE)
            self.assertIsNone(musing.read(db, '10', ident))

    def test_legacy_and_readonly_connections_and_expired_rows(self):
        with sqlite3.connect(':memory:') as db:
            self.assertEqual(musing.ids(db, '10', ['1']), {})
            self.assertIsNone(musing.read(db, '10', 1))
            musing.erase(db, '10')
            musing.init(db)
            musing.save(db, '10', '1', 100, ASIDE)
            with patch('time.time', return_value=100):
                ident = musing.ids(db, '10', ['1'])['1']
            db.execute('PRAGMA query_only=ON')
            self.assertEqual(musing.ids(db, '10', ['1'], now=100), {'1': ident})
            self.assertEqual(musing.read(db, '10', ident, now=100), ASIDE)
            with patch('time.time', return_value=100+musing.KEEP+1):
                self.assertEqual(musing.ids(db, '10', ['1']), {})
                self.assertIsNone(musing.read(db, '10', ident))

    def test_every_way_a_model_hands_over_its_thoughts(self):
        read = dict(chat=musing.chain, claude=musing.claude, responses=musing.responses)
        for kind, value, wanted in json.loads((Path(__file__).parent/'fixtures/musings.json').read_text(encoding='utf-8')):
            with self.subTest(kind=kind, value=value):
                self.assertEqual(read[kind](value), wanted)
        self.assertEqual(len(musing.chain(dict(reasoning_content='长'*20000))), musing.LONGEST)

    def test_codes_become_names_and_broken_answers_are_left_out(self):
        self.assertEqual(musing.note(answer('p1 和 p12 和 mp1'), dict(p1='小满')),
                         dict(see='小满 在逗她', ideas=['回一句', '不接'], chain='小满 和 p12 和 mp1'))
        for raw in (None, 'x', dict(say=['好']), dict(see=1, ideas='x'), dict(ideas=[1, None])):
            self.assertIsNone(musing.note(raw))


class Group(unittest.TestCase):
    for name in ('setUp', 'engine', 'generate', 'send', 'add', 'step', 'drain'):
        locals()[name] = getattr(test_mate_live.Worker, name)
    del name

    def kept(self, mid='1'):
        found = musing.ids(self.db, '10', [mid])
        return found and musing.read(self.db, '10', found[mid])

    def test_a_reply_and_a_silence_both_keep_the_thought(self):
        for say in (['好'], []):
            self.script.append(answer('思维', say=say))
            self.add()
            self.drain()
            self.now += 600
        for mid in '12':
            self.assertEqual(self.kept(mid)['chain'], '思维')
            self.assertEqual(self.kept(mid)['ideas'], ASIDE['ideas'])
        self.assertNotIn('p1', self.kept()['see'])
        lines = memory.rows(self.db, "SELECT *,CASE side WHEN 'self' THEN '1' END AS cause FROM lines WHERE room='10'")
        member_details.annotate(self.db, '10', dict(room='10', lines=lines))
        self.assertEqual([bool(x.get('mind')) for x in lines], [True]*3)
        for system, payload, _ in self.calls:
            self.assertNotIn('不接', str(getattr(payload, 'text', payload)))
            self.assertNotIn('思维', system + str(getattr(payload, 'text', payload)))
        ident = musing.ids(self.db, '10', ['1'])['1']
        self.assertIsNone(musing.read(self.db, '20', ident))

    def test_a_withdrawn_message_takes_later_thoughts_with_it(self):
        for _ in range(2):
            self.script.append(answer(say=['好']))
            self.add()
            self.drain()
            self.now += 600
        with self.db:
            memory.withdraw(self.db, '10', '2', int(self.now))
        self.assertTrue(self.kept('1'))
        self.assertFalse(self.kept('2'))
        with self.db:
            memory.withdraw(self.db, '10', '1', int(self.now))
        self.assertFalse(self.kept('1'))

    def test_withdrawn_while_she_was_thinking(self):
        def gone():
            with closing(sqlite3.connect(self.path)) as db, db:  # Windows cannot remove a file that is still open.
                memory.withdraw(db, '10', '1', int(self.now))
            return answer(say=[])
        self.script.append(gone)
        self.add()
        self.drain()
        self.assertFalse(self.kept())

    def test_optional_group_write_failure_preserves_lookup_log(self):
        self.script.append(answer(say=['好']))
        with patch.object(musing, 'save', side_effect=sqlite3.OperationalError('synthetic failure')):
            self.add()
            self.drain()
        self.assertTrue(self.sent)
        self.assertTrue(self.db.execute("SELECT 1 FROM lookup_log WHERE room='10' AND mid='1'").fetchone())

    def test_timeline_withdrawal_while_thinking(self):
        def gone():
            self.withdrawn.add(('10', '1'))
            return answer(say=[])
        self.script.append(gone)
        self.add()
        self.drain()
        self.assertFalse(self.kept())

    def test_forget_between_turn_removal_and_musing_write(self):
        self.app.bot, self.app.july, self.app.live, self.app.inbox = '999', '101', self.live, None
        paid = mate_live.MateLive._paid
        called = []

        def forget(worker, turn):
            paid(worker, turn)
            called.append(turn.target)
            with closing(sqlite3.connect(self.path)) as db, db:
                person.forget_all(self.app, db, '101', int(self.now))

        self.script.append(answer(say=['好']))
        with patch.object(mate_live.MateLive, '_paid', forget), patch('luo.workshop_runs.erase'):
            self.add()
            self.drain()
        self.assertEqual(called, ['1'])
        self.assertFalse(self.kept())

    def test_old_ones_go(self):
        self.script.append(answer(say=['好']))
        self.add()
        self.drain()
        with self.db:
            musing.save(self.db, '20', 'x', int(self.now)+musing.KEEP+60, None)
        self.assertFalse(self.kept())

    def test_normal_cleanup_removes_thoughts_even_without_another_answer(self):
        self.script.append(answer(say=['好']))
        self.add()
        self.drain()
        self.now += musing.KEEP+60
        with self.db:
            memory.cleanup(self.db, '10', int(self.now))
        self.assertEqual(self.db.execute('SELECT count(*) FROM musings').fetchone(), (0,))


class Private(test_mate_private.PrivateTurns):
    def test_optional_musing_write_failure_does_not_escape(self):
        self.script = [answer(say=['好'])]
        self.feed(1, '在吗')
        job, trail = NS(uid=test_mate_private.A, mid='1', ts=self.now), musing.Trail()
        trail.think(self.now, dict(ASIDE))
        with patch.object(musing, 'save', side_effect=sqlite3.OperationalError('synthetic failure')):
            self.inbox._muse(job, trail)
        self.assertEqual(self.rows()[0][1:3], ('sent', '好'))

    def kept(self, mid='1', uid=test_mate_private.A):
        found = musing.ids(self.inbox.db, uid, [mid], now=self.now)
        return found and musing.read(self.inbox.db, uid, found[mid], now=self.now)

    def test_kept_shown_and_forgotten(self):
        self.script = [answer('思维', say=['好']), answer(say=[])]
        self.feed(1, '在吗')
        self.feed(2, '嗯')
        self.assertEqual(self.kept()['chain'], '思维')
        self.assertTrue(self.kept('2'))
        contact = next(k for k, v in self.inbox.ids.items() if v == test_mate_private.A)
        items = self.inbox.detail(contact)['items']
        self.assertEqual([(x['side'], bool(x.get('mind'))) for x in items], [('human', True), ('self', True), ('human', True)])
        self.assertEqual(self.inbox.mind(contact, items[1]['mind'])['chain'], '思维')
        other = next(k for k, v in self.inbox.ids.items() if v == test_mate_private.B)
        self.assertIsNone(self.inbox.mind(other, items[1]['mind']))
        for system, payload, _ in self.calls:
            self.assertNotIn('思维', system + str(getattr(payload, 'text', payload)))
        self.studio.timeline.forget = lambda *a: None
        self.inbox.forget(test_mate_private.A, self.now)
        self.assertFalse(self.kept() or self.kept('2'))

    def test_forget_uses_original_message_time(self):
        self.script = [answer(say=['好'])]
        self.feed(1, '在吗')
        uid = test_mate_private.A
        self.assertTrue(self.kept())
        ts, = self.inbox.db.execute('SELECT ts FROM inbox WHERE uid=? AND mid=?', (uid,'1')).fetchone()
        self.assertGreater(self.inbox.db.execute('SELECT ts FROM musings').fetchone()[0], ts)
        self.studio.timeline.forget = lambda *a: None
        self.inbox.forget(uid, ts)
        self.assertFalse(self.kept())

    def test_private_cleanup_without_a_new_thought(self):
        self.script = [answer(say=['好']), model.ModelError('synthetic')]
        self.feed(1, '在吗')
        self.advance(musing.KEEP+60)
        self.feed(2, '嗯')
        self.assertEqual(self.inbox.db.execute('SELECT count(*) FROM musings').fetchone(), (0,))

    def test_a_withdrawn_private_message(self):
        self.script = [answer(say=['好'])]
        self.feed(1, '在吗')
        self.inbox.withdraw(test_mate_private.A, '1')
        self.assertFalse(self.kept())

    def test_withdrawn_in_private_while_she_was_thinking(self):
        def gone():
            self.inbox.withdraw(test_mate_private.A, '1')
            return answer(say=['好'])
        self.script = [gone]
        self.feed(1, '在吗')
        self.assertFalse(self.kept())


for name in dir(test_mate_private.PrivateTurns):  # Only the harness is borrowed, not its tests.
    if name.startswith('test_') and name not in Private.__dict__:
        setattr(Private, name, None)
del name

if __name__ == '__main__':
    unittest.main()
