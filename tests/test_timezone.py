"""Time zone: Frozen synthetic turns, temporary databases and offline models only."""
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo, available_timezones

import test_card_worker
import test_mate_live
import test_mate_private
import test_private_inbox
from luo import (attention, biography, cards, group_memory, mate_live, mate_tools, memory,
                 private_inbox, rhythm, room_context, scene, studio, topic_trace)


SH = 'Asia/Shanghai'
LONDON = 'Europe/London'
NY = 'America/New_York'
TOKYO = 'Asia/Tokyo'
FIXTURE = Path(__file__).with_name('fixtures') / 'model_input_shanghai.json'
# Her manner was softened on purpose on 2026-12-25. Everything else in the frozen prompts stays byte for byte.
# Looking back is no longer cut off at sixty days, and one tool reads a day of long ago.
# Group prompt only: how to call somebody with a real @.
CALLS = '跟谁说的，要让他看得出来。只打出名字他收不到，也分不清你是在跟他说还是在聊他。对着某个人说、话里要带他名字的时候，就写成 @ 加名字，后面空一格再说话，比如「@名字 快出来」，他会收到提醒；名字照聊天里显示的写全。接的是某人前面那句，就在这条开头写（回#编号），比如「（回#12）真的假的」，发出去是引用，也会自动 @ 他，不用再写名字，括号别人看不到。你俩正一句接一句，或者看得出在回谁，直接说，不用带名字也不用 @。只是跟别人聊到他，光写名字。有人让你 @ 谁就 @，让你一直 @ 一个人闹他，喊一次就够了。@ 不了全体。聊天里没见过的人，先在 need 里写要 @ 谁，核对到了再喊。\n'
LOOKBACK = [
    ('可选 hours 小时数(最多1440)、by 为 me 本人、bot 大肥鱼或 all。',
     '可选 hours 小时数、by 为 me 本人、bot 大肥鱼或 all。不填 hours 就从头找到现在，只含本机还留着的原话。'),
]
HISTORY = ('scope 为单个群序号。day 写 2026-11-03 看那天的日记和原话，本机没有就去 QQ 里翻，多久以前都行；去年的今天这种先自己算出日期。day 只写到月，或者只给 q，就从日记里找是哪天。可选 at 从几点看起(0–23)、q 2–36字关键词、by 同 find。')
SHARED = ('猜得到大概是什么就先去查，别先反问。', '猜得到大概是什么就先去查，别先反问。「[分享：标题]」是能点开的，'
          '别人问里面讲什么，就写进 need 去打开看，不用再要链接。')
MANNER = [
    # Examples show how she talks. They no longer carry a fixed answer.
    ('有人认真问显卡现在该不该买 → 别买 / 现在就是最贵的时候 / 等过完年\n', '有人认真问两个里该买哪个 → 轻的那个 / 你说要天天背\n'),
    ('有人让你评评谁说得对 → 都有理 / 你俩先吵完\n', '有人让你评评谁说得对 → 他说得对 / 公告上写的就是八点\n'),
    ('有人说起以前很难熬的事 → 不说，或者问一句现在还写吗\n', '有人说起以前很难熬的事 → 不说，或者顺着问一句后来呢\n'),
    # Repeating with the others is her choice, not a habit.
    ('大家在刷同一句 → 跟着刷一句\n', '大家在刷同一句 → 好玩就跟一句 / 不说\n'),
    # Group prompt only: a sticker is often just somebody's own reaction.
    ('有人 @ 你、叫你、回复你、接你的话，基本都要理他，哪怕只有一个字。\n',
     '有人 @ 你、叫你、回复你、接你的话，基本都要理他，哪怕只有一个字。\n图后面标着（表情包）的，是他当时的一个心情，发完就完了，不等谁接，刚跟你聊着的人发的也一样。多数时候看过就算，别拿话去评它、接它。真被逗笑了，贴个表情或者回一张就够；明摆着是冲你来的，再开口。\n'),
    # She weighs how sure she is, and looks it up when she is not.
    ('查到了会再给你说话的机会。有人让你查',
     '查到了会再给你说话的机会。话到嘴边先掂量一下自己确不确定，心里没底就先去搜，搜完再说；有把握的和随口闲聊就直接说。有人让你查'),
    # Group prompt only: a picture on its own counts as speaking up.
    ('没说话填 0。', '只发图也照样打，没说话也没发图填 0。'),
    # Group prompt only: passing a message on is not sending a sticker.
    ('别给自己打高分。\n下面几个多数时候不用写，真想用才加：\n',
     '别给自己打高分。\n下面几个多数时候不用写，真想用才加：\n"forward"：有人让你转发什么、把什么再发一遍，就写那条的编号，比如「#12」。文字、图片、文件、语音、视频、卡片、聊天记录都行，会原样发出去。那条里有好几张图、只要其中一张，就写「图B」。这种别用 sticker，那个发出来是表情包，也不用存。转出去就算你发的，不想替人说的可以不转。嘴上说转了，就得真写上这个。\n'),
    # The same in a private chat.
    ('"不想说就空数组"],"to":想接哪条就填它的编号，没有就 null,"need":""}\n下面几个多数时候不用写，真想用才加：\n',
     '"不想说就空数组"],"to":想接哪条就填它的编号，没有就 null,"need":""}\n下面几个多数时候不用写，真想用才加：\n"forward"：他让你转发什么、把什么再发一遍，就写那条的编号，比如「#12」。文字、图片、文件、语音、视频、卡片、聊天记录都行，会原样发出去。那条里有好几张图、只要其中一张，就写「图B」。这种别用 sticker，那个发出来是表情包，也不用存。转出去就算你发的，不想说的可以不转。嘴上说转了，就得真写上这个。\n'),
    ('"mood"：想发张表情包，从【表情】里挑一个词。发了表情包，文字可以不说。\n', ''),
    ('平平淡淡一句最像人。能笑就笑一声，好奇就直接问，想要就说想要，不服就说不服。损人就拿他自己刚说的那个细节损，别绕弯子编段子，别人得一眼看懂你在说什么。',
     '平平淡淡一句最像人。能笑就笑一声，好奇就直接问，想要就说想要，不服就说不服。逗人就拿他自己刚说的那个细节逗，别绕弯子编段子，别人得一眼看懂你在说什么。'),
    ('有点懒，有点嘴欠，听见离谱的会吐槽。能耍赖，能嫌弃，能赌气，能不干。说你凶、说你笨、说你不对、冲你发个问号，都是在跟你闹：不认错，不解释，不改口，按原来的态度接着玩或者嘴硬一句。真是你说错了事实，一句「说错了」就过去。\n有人叫你老婆、问你喜不喜欢他、要亲亲抱抱，躲开或者损回去，别顺着甜。',
     '你性子软，有点懒，也有点小脾气。开心就跟着乐，被夸会得意，想要什么会撒娇，被逗急了会炸毛，炸完就没事了。嘴上嫌弃，听得出来是喜欢他们。离谱的事照样吐槽，吐槽的是那件事，不是要压谁一头。能耍赖，能赌气，能不干。说你凶、说你笨、冲你发个问号，多半是在跟你闹：不用解释，也不用道歉，委屈一下、装傻、嘴硬一句都行。真是你说错了，一句「说错了」就过去。\n玩笑开过就翻篇。自己前面用过的梗，没人再提就别接着用，换个新鲜的反应；记着的老梗也一样。\n有人叫你老婆、问你喜不喜欢他、要亲亲抱抱，害羞一下、笑着躲开就行，不用凶他，也别真当他对象。'),
    ('有人说饿了 → 你在找同伴吗',
     '有人说饿了 → 我也饿 / 你吃啥'),
    ('有人让你送他 → 想得美 / 自己下单去\n有人叫你唱歌 → 唱完了\n有人说你今天阴阳怪气 → 今天嘴欠了点怎么了',
     '有人让你送他 → 想得美 / 除非分我一半\n有人叫你唱歌 → 啦啦啦 / 好了唱完了\n有人说你今天阴阳怪气 → 我哪有'),
    ('有人冲你发个「？」 → 看我干嘛\n有人夸你会说话 → 现在才发现',
     '有人冲你发个「？」 → 干嘛呀\n有人夸你会说话 → 嘿嘿 / 再夸一句\n有人骂你笨 → 你才笨 / 哼'),
    ('有人叫你老婆 → 谁是你老婆',
     '有人叫你老婆 → 谁是你老婆啊'),
    ('有人说低血糖了 → 又没吃饭？\n有人丧气说自己是不是要凉了 → 凉什么凉 / 你还欠我一顿',
     '有人说低血糖了 → 又没吃饭？ / 快去吃点甜的\n有人丧气说自己是不是要凉了 → 不许凉 / 明天还要一起玩呢'),
    ('有人说五分钟做了个小游戏 → 策划和美术可以下班了',
     '有人说五分钟做了个小游戏 → 我要玩'),
    ('{"see":"他们在聊什么，哪件跟你有关，有没有人在逗你","ideas":["三句路子不一样的：一句最平常的，一句损他的或嫌弃的，一句问他的；不想说就空着"],"say":["挑最像随手打的","一口气一条，有第二句就再来一条，最多三条","不想说就空数组"],"worth":0,"to":想接哪条就填它的编号，没有就 null,"need":""}',
     '{"see":"他们在聊什么，哪件跟你有关，有没有人在逗你","ideas":["三句路子不一样的：一句最平常的，一句逗他的或撒娇的，一句问他的；不想说就空着"],"say":["挑最像随手打的","一口气一条，有第二句就再来一条，最多三条","不想说就空数组"],"worth":0,"to":想接哪条就填它的编号，没有就 null,"need":""}'),
    ('一句损他的或嫌弃的', '一句逗他的或撒娇的'),  # the private prompt words this line differently
    ('他说完了、只回个表情，你可以不回。', '他说完了、只回个表情或者一张表情包，那是他的心情，你可以不回。'),
    # The number is whom these words answer, not what she would like to answer.
    ('"to":想接哪条就填它的编号，没有就 null,', '"to":上面这句回的是哪条就填它的编号，说的是图就填发图的那条，对不上哪条就 null,'),
]


def at(text, zone=SH):
    return int(datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(zone)).timestamp())


NOW = at('2026-12-24 00:02')


def settings(app, home):
    app.home = home
    app.config = home / 'preferences.json'
    app.settings = dict(studio.DEFAULTS, schedule=[['00:00', 'chat']])


def change(app, zone):
    studio.Studio._save_settings(app, {'timezone': zone})


def prompt(call):
    system, body, _ = call
    return dict(system=system, user=body.text)


class Turns(unittest.TestCase):
    def worker(self, cls):
        case = cls()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def group(self, now=NOW):
        w = self.worker(test_mate_live.Worker)
        w.now = now
        app = w.app
        settings(app, w.path.parent)
        app.bot, app.july, app.rooms = '999', '101', ['10']
        app.aliases = {}
        app.directory = NS(base=app.home, roster={}, group=lambda *args: dict(alias='合成群'), relations=None)
        app.transport = NS(resolve_image=None)
        app.album = app.browse = app.moderator = None
        app.online_until = 0
        self.enterContext(patch.object(studio, 'Pool', return_value=w.model))

        def engine(room, db):
            e = studio.Studio.engine(app, room, db)
            e.model = w.model
            return e

        app.engine = engine
        app.controls['lookup'] = 'local'
        with w.db:
            memory.init(w.db, app.bot)
            peer = memory.handle(w.db, '10', '102')
            w.db.execute("INSERT INTO lines VALUES(NULL,'10','old',?,'彩排记录',?,'old','human','direct')",
                         (peer, now-240))
        return w

    def private(self, now=NOW):
        self.enterContext(patch.object(test_private_inbox, 'NOW', now))
        p = self.worker(test_mate_private.PrivateTurns)
        # The 6f12ace search formatter also needs these on the fixture clock.
        p.clock.strftime, p.clock.gmtime = time.strftime, time.gmtime
        settings(p.studio, p.studio.home)
        p.studio.inbox = p.inbox
        with p.inbox.db:
            p.inbox.db.execute("INSERT INTO inbox(uid,mid,ts,text,status) VALUES(?,'old',?,'彩排记录','silent')",
                               (test_private_inbox.A, now-240))
        return p

    def missed(self, w):
        e = w.app.engine('10', w.db)
        view = scene.build(w.db, '10', w.now, bot=e.cfg.bot, window=90, floor=0)
        self.assertNotIn('old', [line.mid for line in view.lines])
        t = NS(room='10', mid='old', peer='p1', look=NS(reason='missed'), relook=False)
        return w.live.mate._why(t, e.cfg, view, w.now)

    def shanghai_inputs(self):
        w = self.group()
        w.script.append(dict(say=[]))
        w.add('大肥鱼，今晚9点彩排吗', uid='102')
        w.drain()
        result = dict(group=prompt(w.calls[0]), missed=self.missed(w))
        self.assertIn('（12月24日）', result['group']['user'])
        w.script.append(dict(say=[]))
        mate_live.share(w.app.engine('10', w.db), '10', dict(title='合成展览', summary='18:30 开场'), NOW)
        result['share'] = prompt(w.calls[-1])

        ask = mate_tools.Ask('10', '102', '1', '群友', 'p1', '查彩排记录', '查询')
        w.script.extend([dict(move='lookup', calls=[dict(op='find', q='彩排记录')]),
                         dict(move='answer', text='核对完了')])
        found = mate_tools.collect(w.app, w.db, w.model, ask, now=NOW, guard=lambda: True)
        self.assertEqual(found.text, '核对完了')
        result['tools'] = w.calls[-2][1]
        result['find'] = w.calls[-1][1]['tool_results'][0]['result']
        self.assertIn('23:58', str(result['find']))

        def compose(system, payload):
            result['composition'] = payload
            return {'people': {}, 'room': {}}

        self.assertEqual(cards.compose(w.db, '10', NOW, compose)['status'], 'ok')
        with w.db:
            for stamp, note in [(NOW-240, '画草稿'), (NOW, '上色')]:
                cards._write_diary(w.db, '10', dict(did=[note]), [dict(ts=stamp)], stamp)
            biography.init(w.db)
            biography.observe(w.db, '10', '102', 'old', '我喜欢画画', NOW-240)
            w.db.execute("INSERT INTO notes(room,peer,ts,topic,pending) VALUES('10','p1',?,'绘画','合成')", (NOW,))
        result['diary'] = cards.diary(w.db, '10', NOW)
        result['biography'] = biography.context(w.db, '10', '102', NOW)
        archive = (dict(last=NOW, answered=1), [], [])
        with patch.object(group_memory, '_read', return_value=archive):
            result['history'] = group_memory.context(w.db, '10', 'p1', NOW)
            result['room'] = room_context.context(w.db, '10', 'p1', NOW, SH)

        p = self.private()
        p.script = [dict(say=[])]
        p.feed(1, '今晚9点彩排吗')
        result['private'] = prompt(p.calls[0])
        job = NS(uid=test_private_inbox.A, mid='1', ts=NOW)
        result['search'] = p.inbox._search(job, '彩排记录')
        self.assertTrue(result['search'])
        return (json.dumps(result, ensure_ascii=False, indent=2) + '\n').encode()

    def test_shanghai_bytes(self):
        # Captured on 6f12ace before introducing localtime. Never refresh from the implementation.
        # The open QQ interfaces add exactly one line to the group, share and private prompts, and CALLS one more to the first two.
        before = '【你能做的事】\\n'.encode()
        addition = ('你也能在 QQ 里办事，禁言、解禁、撤回、发公告、改群名、给头衔都行。'
                    '要对谁做什么写进 need。只有「刚查到的」说办成了，你才能说办成了。\\n' + CALLS.replace('\n', '\\n')).encode()
        frozen = FIXTURE.read_bytes()
        for old, new in MANNER + LOOKBACK:
            old, new = (json.dumps(text, ensure_ascii=False)[1:-1].encode() for text in (old, new))
            self.assertGreaterEqual(frozen.count(old), 1)
            frozen = frozen.replace(old, new)
        topics = '      "topics": '.encode()
        self.assertEqual(frozen.count(topics), 1)
        frozen = frozen.replace(topics, f'      "history": {json.dumps(HISTORY, ensure_ascii=False)},\n'.encode() + topics)
        self.assertEqual(frozen.count(before), 3)
        private = ('禁言、解禁和撤回要到群里说才办得了。私聊里让你发群公告、改群名或给头衔，得先在工作台授权一次。\\n'
                   '他让你引用哪条来回，就在这条开头写（回#编号），发出去是引用，括号他看不到。\\n').encode()
        group, personal = frozen.rsplit(before, 1)
        # Groups show a shared card as its title only, so there she is told that it opens.
        old, new = (text.encode() for text in SHARED)
        self.assertEqual(group.count(old), 2)
        group = group.replace(old, new)
        now = json.loads(self.shanghai_inputs())
        # The note-taker now gets its lines grouped by day. Put the day back on every line to compare.
        noted = json.loads(now['composition'])
        noted['lines'] = [dict(n=x['n'], who=x['who'], day=day['day'], text=x['text']) for day in noted['lines'] for x in day['lines']]
        now['composition'] = cards._dump(noted)
        self.assertEqual((json.dumps(now, ensure_ascii=False, indent=2) + '\n').encode(),
                         group.replace(before, before + addition) + before + private + personal)

    def check_prompt(self, text, label, weekday, hour, old):
        self.assertIn(f'【现在】\n{label} 周{weekday} {hour}（聊天记录每行开头的时间也按这个时区，别人话里说的时间不一定）\n', text)
        self.assertRegex(text, rf'#\d+ {old} [^\n]+：彩排记录')
        self.assertRegex(text, rf'#\d+ {hour} [^\n]+今晚9点彩排吗')
        for unexpected in ('北京时间', '23:58', '00:02', '以上时间', '所有时间'):
            self.assertNotIn(unexpected, text)

    def test_live_settings_on_both_queues(self):
        w, p = self.group(), self.private()
        for i, (zone, label, weekday, hour, old) in enumerate([
                (LONDON, '伦敦时间', '三', '16:02', '15:58'),
                (TOKYO, '东京时间', '四', '01:02', '00:58'),
                (NY, '纽约时间', '三', '11:02', '10:58')], 1):
            with self.subTest(zone=zone):
                change(w.app, zone)
                w.script.append(dict(say=[]))
                w.add('大肥鱼，今晚9点彩排吗', uid='102')
                w.drain()
                self.assertEqual(w.live.mate.attention._zone, zone)
                self.assertIn(f'在{label} {old}叫过你', self.missed(w))
                self.check_prompt(w.calls[-1][1].text, label, weekday, hour, old)
                w.script.append(dict(say=[]))
                mate_live.share(w.app.engine('10', w.db), '10', dict(summary='18:30 开场'), w.now)
                self.check_prompt(w.calls[-1][1].text, label, weekday, hour, old)
                self.assertIn('简介：18:30 开场', w.calls[-1][1].text)

                change(p.studio, zone)
                p.script.append(dict(say=[]))
                p.feed(i, '今晚9点彩排吗')
                self.check_prompt(p.prompt(), label, weekday, hour, old)

    def test_both_transcripts_across_clock_changes(self):
        for zone, label, instant, old, new in [
                (LONDON, '伦敦时间', '2026-03-29 01:00', '00:56', '02:00'),
                (LONDON, '伦敦时间', '2026-10-25 01:00', '01:56', '01:00'),
                (NY, '纽约时间', '2026-03-08 07:00', '01:56', '03:00'),
                (NY, '纽约时间', '2026-11-01 06:00', '01:56', '01:00')]:
            with self.subTest(instant=instant):
                now = at(instant, 'UTC')
                w, p = self.group(now), self.private(now)
                change(w.app, zone)
                change(p.studio, zone)
                w.script.append(dict(say=[]))
                p.script.append(dict(say=[]))
                w.add('大肥鱼，今晚9点彩排吗', uid='102')
                w.drain()
                p.feed(1, '今晚9点彩排吗')
                for text in (w.calls[0][1].text, p.prompt()):
                    self.check_prompt(text, label, '日', new, old)

    def lookup_script(self, app, op):
        def switch_during_generation():
            change(app, TOKYO)
            return dict(need='查彩排记录')
        return [switch_during_generation, dict(move='lookup', calls=[dict(op=op, q='彩排记录')]),
                dict(move='answer', text='海报上写 18:30 开场'), dict(say=['收到了'])]

    def check_lookup(self, calls, op):
        first, lookup, answer, final = [body for _, body, _ in calls]
        for body in (lookup, answer):
            self.assertEqual(body['local_time'], '12-23 16:02 伦敦时间')
        event, = answer['tool_results']
        self.assertEqual(event['op'], op)
        self.assertEqual(event['result'][0]['时间'], '12-23 15:58 伦敦时间')
        for body in (first, final):
            self.check_prompt(body.text, '伦敦时间', '三', '16:02', '15:58')
            self.assertNotIn('东京时间', body.text)
        self.assertIn('【刚查到的】\n海报上写 18:30 开场\n', final.text)

    def test_group_lookup_keeps_initial_zone(self):
        w = self.group()
        change(w.app, LONDON)
        w.script.extend(self.lookup_script(w.app, 'find'))
        w.add('大肥鱼，今晚9点彩排吗', uid='102')
        w.drain()
        self.check_lookup(w.calls, 'find')
        self.assertEqual(w.texts(), ['收到了'])
        w.script.append(dict(say=[]))
        w.add(uid='102')
        w.drain()
        self.assertIn('东京时间', w.calls[-1][1].text)

    def test_private_lookup_keeps_initial_zone(self):
        p = self.private()
        change(p.studio, LONDON)
        p.studio.controls['lookup'] = 'local'
        # Give the real lookup thread time to run while the queue uses a synthetic clock.
        p.clock.sleep = lambda delay: (time.sleep(.001), p.advance(delay))
        p.script = self.lookup_script(p.studio, 'direct')
        p.feed(1, '今晚9点彩排吗')
        self.check_lookup(p.calls, 'direct')
        self.assertEqual(p.out, [(test_private_inbox.A, '收到了')])
        p.script.append(dict(say=[]))
        p.feed(2)
        self.assertIn('东京时间', p.prompt())

    def test_card_worker_live_setting(self):
        w = self.worker(test_card_worker.CardWorkerTest)
        settings(w.app, w.path.parent)
        w.talk(count=30)
        with w.db:
            w.db.execute('UPDATE lines SET ts=?', (NOW-1,))
            w.db.execute("INSERT INTO lines VALUES(NULL,'r-a','note','self','合成',?,'','self','history')", (NOW,))
        self.assertIsNone(w.worker.step(NOW))  # Before 05:00 in Shanghai.
        change(w.app, LONDON)

        def develop(system, messages, **options):
            w.calls.append(messages[0]['content'])
            change(w.app, TOKYO)
            return json.dumps(dict(me=dict(did=['画草稿'], ev=[31]))), 1234

        w.worker.pool = lambda app: NS(develop=develop)
        self.assertEqual(w.worker.step(NOW)['status'], 'ok')
        self.assertEqual({line['day'] for line in json.loads(w.calls[0])['lines']}, {'2026-12-23'})
        self.assertEqual(w.db.execute('SELECT day FROM self_diary').fetchall(), [('2026-12-23',)])

    def test_local_history_and_topic_days(self):
        w = self.group()
        with w.db:
            biography.init(w.db)
            biography.observe(w.db, '10', '102', 'new', '我喜欢画画', NOW)
            w.db.execute("UPDATE lines SET body='画画'")
            w.db.execute("INSERT INTO lines VALUES(NULL,'10','new','p1','画画了',?,'','human','direct')", (NOW,))
        archive = (dict(first=NOW-240, last=NOW, answered=1, days=2, messages=2, images=0),
                   [('绘画', 2, 2, NOW)], [])
        with patch.object(group_memory, '_read', return_value=archive):
            for fn in (group_memory.profile, group_memory.context):
                result = str(fn(w.db, '10', 'p1', NOW, zone=LONDON))
                self.assertIn('2026-12-23', result)
                self.assertNotIn('2026-12-24', result)
            self.assertIn('2 天发言', group_memory.profile(w.db, '10', 'p1', NOW, zone=LONDON)[0]['text'])
        self.assertIn('2026-12-23', str(biography.context(w.db, '10', '102', NOW, zone=LONDON)))
        self.assertEqual(room_context.context(w.db, '10', 'p1', NOW, LONDON)['本群今日已有记录']['群友消息'], 2)
        args = w.db, w.path.parent/'search.sqlite', w.app.bot, '10', '102', NOW
        self.assertEqual(topic_trace.topics(*args)[0]['days'], 2)
        self.assertEqual(topic_trace.topics(*args, zone=LONDON), [])


class Clocks(unittest.TestCase):
    def test_names_and_web_cities(self):
        from luo import localtime
        web = (FIXTURE.parents[2] / 'web/ui-zones.mjs').read_text()
        table = web.split('const CITY = {', 1)[1].split('};', 1)[0]
        cities = dict(re.findall(r"'?([\w/]+)'?:\s*'([^']+)'", table))
        self.assertEqual(cities[SH], '上海')
        self.assertEqual(cities.pop('UTC'), '世界标准时间')
        cities[SH] = '北京'
        for alias in ('Asia/Chongqing', 'Asia/Chungking', 'Asia/Harbin', 'PRC'):
            cities[alias] = '北京'
            self.assertTrue(localtime.now_line(NOW, alias).startswith('北京时间 '))
        self.assertEqual(localtime.CITY, cities)
        for zone, city in cities.items():
            self.assertEqual(localtime.name(zone, NOW), city + '时间')
        for zone in ('UTC', 'Etc/UTC', 'Etc/UCT', 'Etc/Universal', 'Etc/Zulu', 'UCT', 'Universal', 'Zulu'):
            self.assertEqual(localtime.name(zone, NOW), '世界标准时间')
        for zone, expected in [('Asia/Kathmandu', 'Kathmandu 时间（UTC+5:45）'),
                               ('Etc/GMT+5', 'UTC-5 时间'), ('EST', 'UTC-5 时间'),
                               ('Etc/GMT', 'UTC 时间'), ('America/St_Johns', 'St Johns 时间（UTC-3:30）')]:
            self.assertEqual(localtime.name(zone, NOW), expected)
        self.assertEqual(localtime.name('America/St_Johns', at('2026-07-01')), 'St Johns 时间（UTC-2:30）')
        for zone in available_timezones():
            self.assertTrue(localtime.name(zone, NOW), zone)

    def test_dst_and_sleep_boundary(self):
        from luo import localtime
        for zone, day, utc, before, after, hours in [
                (LONDON, '2026-03-29', '01:00', '00:59', '02:00', 23),
                (LONDON, '2026-10-25', '01:00', '01:59', '01:00', 25),
                (NY, '2026-03-08', '07:00', '01:59', '03:00', 23),
                (NY, '2026-11-01', '06:00', '01:59', '01:00', 25)]:
            with self.subTest(zone=zone, day=day):
                d = date.fromisoformat(day)
                start = localtime.day_start(d, zone)
                end = localtime.day_start(d + timedelta(days=1), zone)
                self.assertEqual(end-start, hours*3600)
                self.assertEqual(localtime.midnight_from(start, zone), start)
                self.assertEqual(localtime.midnight_from(start+1, zone), end)
                prior = localtime.day_start(d - timedelta(days=1), zone)
                self.assertEqual(localtime.allowance((prior, start, zone), start, zone), ((start, end, zone), end))
                self.assertEqual(attention._lull_time(start-60, zone), at(day+' 10:00', zone))
                self.assertEqual(attention._lull_time(start+60, zone), at(day+' 10:00', zone))
                transition = at(day+' '+utc, 'UTC')
                lines = [scene.Line(i, i, str(i), 'p1', '样例', ts, '合成', (), None, '', True)
                         for i, ts in enumerate((transition-60, transition), 1)]
                self.assertEqual(scene._render(lines, zone), f'#1 {before} 样例：合成\n#2 {after} 样例：合成')
                schedule = [('00:00', 'sleep'), ('08:00', 'chat')]
                boundary = at(day+' 08:00', zone)
                for ts, clock, phase in [(boundary-1, '07:59', 'sleep'), (boundary, '08:00', 'chat')]:
                    self.assertEqual(rhythm.effective_phase(schedule, ts, zone), phase)
                    self.assertIn(f'周日 {clock}（', localtime.now_line(ts, zone))

    def test_skipped_midnight(self):
        from luo import localtime
        zone = 'America/Santiago'
        start = localtime.day_start(date(2026, 9, 6), zone)
        self.assertEqual(localtime.local(start, zone).hour, 1)
        self.assertEqual(localtime.midnight_from(start-1, zone), start)
        self.assertEqual(localtime.midnight_from(start, zone), start)
        self.assertEqual(private_inbox._day(start+10, zone), start)

    def test_attention_moves_without_extra_credit_or_counts(self):
        policy = attention.Attention(['r'], zone=NY)
        policy.due(NOW)
        room = policy._rooms['r']
        room.bucket, room.day = 1, policy._day
        room.counts.update(lull=2, chain=4)
        reference = attention.Attention(['r'], zone=NY)
        reference.due(NOW)
        reference._rooms['r'].bucket = 1
        reference.due(NOW+30)
        policy.heard(attention.Heard('r', 'm', 1, 'p1', NOW+30, '合成'))
        for zone in (TOKYO, LONDON, NY):
            policy.configure(zone=zone)
            policy.due(NOW+30)
            self.assertAlmostEqual(room.bucket, reference.snapshot('r')['bucket'])
            for key, count in [('lull', 2), ('chain', 4)]:
                self.assertEqual(policy.snapshot('r')['counts'][key], count)
                self.assertFalse(policy._within_daily_limit(room, key))

    @unittest.skipUnless((FIXTURE.parents[2] / 'scripts').is_dir(), 'scripts/ is not shipped')
    def test_replay_zone(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'replay.sqlite'
            db = sqlite3.connect(path)
            try:
                memory.init(db, 'synthetic')
                db.execute("INSERT INTO lines VALUES(NULL,'r','m','p1','合成',?,'','human','direct')", (NOW,))
                db.commit()
            finally:
                db.close()
            cmd = [sys.executable, '-B', str(FIXTURE.parents[2] / 'scripts/attention_replay.py'), str(path), '--day', '2026-12-23', '--zone']
            answer = subprocess.run([*cmd, LONDON], check=True, capture_output=True)
            self.assertEqual(json.loads(answer.stdout)['hours'], {'16': 1})
            self.assertEqual(subprocess.run([*cmd, 'No/SuchZone'], capture_output=True).returncode, 2)

    def test_no_fixed_beijing_conversions(self):
        for path in (FIXTURE.parents[2] / 'luo').glob('*.py'):
            source = path.read_text()
            if path.name != 'public_browse.py':
                self.assertNotRegex(source, r"""ZoneInfo\(\s*['"]Asia/Shanghai['"]""", path.name)
            self.assertNotRegex(source, r'\b(?:28800|8\s*\*\s*3600)\b', path.name)


class Diary(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        memory.init(self.db, 'test-bot')
        self.notes = {}

    def pages(self):
        return {row[1]: row for row in self.db.execute('SELECT * FROM self_diary')}

    def write(self, note, stamp, zone, page, *, now=None):
        now = now or stamp
        before = self.pages()
        with self.db:
            self.db.execute("INSERT INTO lines VALUES(NULL,'r',?,'self',?,?,'','self','history')",
                            (note, note, stamp))

        def ask(system, payload):
            lines = [line for day in json.loads(payload)['lines'] for line in day['lines']]
            self.assertEqual([line['text'] for line in lines], [note])
            return dict(me=dict(did=[note], ev=[1]))

        self.assertEqual(cards.compose(self.db, 'r', now, ask, zone=zone)['status'], 'ok')
        self.assertEqual(cards.compose(self.db, 'r', now, ask, zone=zone)['status'], 'empty')
        after = self.pages()
        for key in before.keys() - {page}:
            self.assertEqual(before[key], after[key])
        self.notes[note] = page
        for item, target in self.notes.items():
            self.assertEqual([k for k, row in after.items() for text in json.loads(row[2]) if text == item], [target])

    def test_west_and_back(self):
        self.write('画稿', at('2026-12-23 22:00'), SH, '2026-12-23')
        now = at('2026-12-24 08:00')
        self.write('上色', now, SH, '2026-12-24')
        self.assertEqual(cards.diary(self.db, 'r', now, NY), '今天：做了：上色；昨天：做了：画稿')
        self.write('修改', now+60, NY, '2026-12-24')
        self.write('定稿', now+120, SH, '2026-12-24')
        self.write('装框', at('2026-12-24 23:59', NY), NY, '2026-12-24')
        self.write('挂画', at('2026-12-25 00:01', NY), NY, '2026-12-25')

    def test_east_late_evidence_and_bad_clock(self):
        self.write('画稿', at('2026-12-23 08:00', NY), NY, '2026-12-23')
        now = at('2026-12-23 19:00', NY)
        self.write('上色', at('2026-12-23 23:58'), SH, '2026-12-23', now=now)
        self.write('修改', now, SH, '2026-12-24')
        self.db.execute("INSERT INTO self_diary VALUES('r','2027-12-24','[]','[]','[]','异常',?)", (now,))
        self.write('装框', now+60, SH, '2026-12-24')
        self.assertEqual(cards.diary(self.db, 'r', now+60, SH), '今天：做了：装框、修改；昨天：做了：上色、画稿')

    def test_two_date_difference(self):
        now = at('2026-12-25 00:15', 'Pacific/Kiritimati')
        self.write('起稿', now, 'Pacific/Kiritimati', '2026-12-25')
        self.write('打样', now+1, 'Pacific/Pago_Pago', '2026-12-25')
        self.assertEqual(cards.diary(self.db, 'r', now+1, 'Pacific/Pago_Pago'), '今天：做了：打样、起稿')

    def test_rollback_to_seven_columns(self):
        now = at('2026-12-24 00:30', TOKYO)
        self.write('上色', now, TOKYO, '2026-12-24')
        original = self.pages()['2026-12-24']

        def old_read(ts):
            today = datetime.fromtimestamp(ts, ZoneInfo(SH)).date()
            return self.db.execute('SELECT * FROM self_diary WHERE room=? AND day IN (?,?) ORDER BY day DESC',
                ('r', today.isoformat(), (today-timedelta(days=1)).isoformat())).fetchall()

        self.assertEqual(old_read(now), [])
        old = ('r', '2026-12-23', '["画稿"]', '[]', '[]', '', now)
        self.db.execute('INSERT INTO self_diary VALUES(?,?,?,?,?,?,?)', old)
        self.assertEqual(old_read(now), [old])
        self.assertEqual(old_read(at('2026-12-24')), [original, old])


class Allowances(unittest.TestCase):
    def inbox(self, zone=SH):
        case = test_private_inbox.TestInbox()
        self.addCleanup(case.doCleanups)
        case.setUp()
        settings(case.studio, case.studio.home)
        case.studio.settings.update(timezone=zone, privatePerPersonDaily=1)
        case.studio.inbox = case.inbox
        case.inbox.allowance(at('2026-12-19', zone))  # Finish the initial Beijing window.
        case.now = at('2026-12-23 20:00', zone)
        return case

    def test_filled_window_resets_once(self):
        for source, dest, end_day in [(SH, LONDON, 24), (SH, TOKYO, 25), (SH, NY, 24), (NY, SH, 25)]:
            with self.subTest(source=source, dest=dest):
                c = self.inbox(source)
                c.feed(mid='1')
                self.assertEqual(len(c.out), 1)
                c.now += 3600
                change(c.studio, dest)
                end = at(f'2026-12-{end_day}', dest)
                self.assertEqual(c.inbox.allowance(), (at('2026-12-23', source), end))
                self.assertTrue(c.inbox._under_limit(test_private_inbox.B))
                for mid, ts, count in [('2', c.now, 1), ('3', end-1, 1), ('4', end, 2), ('5', end+1, 2)]:
                    c.now = ts
                    c.feed(mid=mid)
                    self.assertEqual(len(c.out), count)
                self.assertEqual(c.inbox.allowance(), (end, at(f'2026-12-{end_day+1}', dest)))
                self.assertFalse(c.inbox.summary()['limitExtended'])

    def test_settle_old_day_even_without_a_guard(self):
        for zone, hours in [(LONDON, 32), (NY, 37), ('Europe/Paris', 31), (TOKYO, 47)]:
            for poll in (False, True):
                with self.subTest(zone=zone, poll=poll):
                    c = self.inbox()
                    c.feed()
                    start = at('2026-12-24')
                    if poll:
                        c.now = start + 1800
                        self.assertTrue(c.inbox._under_limit(test_private_inbox.A))
                    c.now = start + 3600
                    change(c.studio, zone)
                    self.assertEqual(c.inbox.allowance(), (start, start+hours*3600))
                    self.assertTrue(c.inbox._under_limit(test_private_inbox.A))
                    change(c.studio, SH)
                    self.assertEqual(c.inbox.allowance(), (start, at('2026-12-25')))

    def test_restart_and_detached_setting_change(self):
        c = self.inbox()
        c.feed()
        change(c.studio, TOKYO)
        original = c.inbox.allowance()
        c.end()
        c.now = at('2026-12-24 01:00')
        c.start()
        self.assertEqual(c.inbox.allowance(), original)
        self.assertFalse(c.inbox._under_limit(test_private_inbox.A))
        c.end()
        c.studio.inbox = None
        c.now = at('2026-12-25 01:00', TOKYO)
        change(c.studio, NY)
        c.start()
        self.assertEqual(c.inbox.allowance(), (at('2026-12-25', TOKYO), at('2026-12-26', NY)))

    def test_calendar_day_is_not_allowance(self):
        c = self.inbox()
        c.studio.settings['privatePerPersonDaily'] = 3
        for mid, hour, status in [('1', 4, 'sent'), ('2', 14, 'unknown'), ('3', 17, 'failed'), ('4', 20, 'sent')]:
            c.now = at(f'2026-12-23 {hour:02}:00')
            c.status = status
            c.feed(mid=mid)
        change(c.studio, NY)
        summary = c.inbox.summary()
        self.assertIs(summary['limitExtended'], True)
        self.assertEqual(summary['limitResets'], at('2026-12-24', NY))
        contact = c.view()['contact']
        self.assertEqual((contact['received'], contact['sent'], contact['used']), (3, 1, 3))
        self.assertFalse(c.inbox._under_limit(test_private_inbox.A))
        empty = next(x for x in summary['contacts'] if x['id'] != contact['id'])
        self.assertEqual(empty['used'], 0)
        c.now = summary['limitResets']
        self.assertEqual(c.view()['contact']['used'], 0)

    def test_upgrade_and_rollback(self):
        c = self.inbox()
        c.feed()
        with c.inbox.db:
            c.inbox.db.execute('DROP TABLE inbox_allowance')
        c.end()
        c.studio.settings['timezone'] = LONDON
        c.start()
        self.assertFalse(c.inbox._under_limit(test_private_inbox.A))
        self.assertEqual(c.inbox.allowance(), (at('2026-12-23'), at('2026-12-24', LONDON)))
        # 1.0.0 admission, receipt and cap statements against the upgraded store.
        db, uid = c.inbox.db, test_private_inbox.B
        with db:
            db.execute("INSERT OR IGNORE INTO inbox(uid,mid,ts,text,status) VALUES(?,?,?,?,'thinking')",
                       (uid, 'm', c.now, '合成'))
            db.execute("UPDATE inbox SET status='sending',sent_at=? WHERE uid=? AND mid=?", (c.now, uid, 'm'))
            db.execute("""UPDATE inbox SET status='sent',answer=?,sent_at=?,receipt=?
                          WHERE uid=? AND mid=? AND status='sending'""", ('好', c.now, 'r', uid, 'm'))
        count, = db.execute("""SELECT count(*) FROM inbox WHERE uid=? AND status IN ('sent','unknown')
                                AND sent_at>=? AND sent_at<?""", (uid, at('2026-12-23'), at('2026-12-24'))).fetchone()
        self.assertEqual(count, 1)

    def test_shanghai_guard_does_not_rewrite(self):
        c = self.inbox()
        start = at('2026-12-23')
        c.inbox.allowance()
        writes = c.inbox.db.total_changes
        for t in (start, c.now, at('2026-12-24')-1):
            c.now = t
            self.assertEqual(c.inbox.allowance(), (start, at('2026-12-24')))
            self.assertFalse(c.inbox.summary()['limitExtended'])
            self.assertEqual(private_inbox._day(t), (t+28800)//86400*86400-28800)
        self.assertEqual(c.inbox.db.total_changes, writes)
        c.end()
        c.inbox.keep_allowance()  # A concurrent shutdown must not block saving settings.
