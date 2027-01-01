"""Offline, synthetic people, a shared controllable clock and real worker queues."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import threading
import time
import unittest
from unittest.mock import Mock, patch

import test_mate_live as group
import test_mate_private as dm
from test_owner_name import use_legacy_owner as setUpModule
from luo import anthropic, api_profiles, controls, fatigue, mate, mate_private, mate_thread, mate_text, model, public_feed


class Meter(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = NS(home=Path(tmp.name), controls={}, settings=dict(schedule=[('00:00','chat')]))
        self.m = fatigue.meter(self.app)
        self.now = 1780290000

    def fill(self, points):
        for _ in range(points // 4):
            self.m.begin(self.now).finish(self.now, True)
        for _ in range(points % 4 * 5):
            self.m.heard(self.now)

    def test_clock_restart_and_edges(self):
        n = self.now
        self.fill(69)
        t = self.m.begin(n)
        self.assertFalse(t.tail('云'))
        t.extract(dict(rest=True))
        t.finish(n, False)
        self.fill(1)
        self.assertEqual(self.m.state(n),dict(on=True,value=70,resting=False,until=0))
        t = self.m.begin(n)
        self.assertIn(mate_text.TIRED, t.tail('云'))
        t.finish(n, False)
        self.assertEqual(self.m.state(n-600)['value'],70)
        self.assertEqual(self.m.state(n+60)['value'],69)
        self.now += 60
        self.fill(27)
        t = self.m.begin(self.now)
        self.assertEqual(t.tail('云').strip(), mate_text.LAST)
        t.finish(self.now, True)
        n = self.now
        self.assertEqual(self.m.state(n),dict(on=True,value=100,resting=True,until=n+1200))
        self.m.heard(n+600)
        self.assertEqual(self.m.state(n+600)['value'],65)
        again = fatigue.Meter(self.app)
        self.assertEqual(again.state(n+500)['value'],65)
        self.assertEqual(again.state(n+600)['value'],65)
        self.assertEqual(again.state(n+500)['value'],65)
        self.assertTrue(again.state(n+1199)['resting'])
        self.assertEqual(again.state(n+1200),dict(on=True,value=30,resting=False,until=0))
        self.assertEqual(again.state(n+3600)['value'],0)

    def test_the_more_she_may_talk_the_longer_she_lasts(self):
        for join, value, replies in ((0,5,20),(4,5,20),(7,5,20),(8,4,25),(12,4,25),(19,4,25),(20,2.5,40),(28,2.5,40)):
            with self.subTest(join=join):
                self.app.settings['join'] = join
                self.m.points = self.m.until = 0
                self.m.begin(self.now).finish(self.now,True)
                self.assertEqual(self.m.points/fatigue.POINT,value)
                for _ in range(replies-2):
                    self.m.begin(self.now).finish(self.now,True)
                self.assertFalse(self.m.blocked(self.now))
                last = self.m.begin(self.now)
                self.assertEqual(last.tail('云').strip(),mate_text.LAST)
                last.finish(self.now,True)
                self.assertTrue(self.m.state(self.now)['resting'])

    def test_reset_starts_fresh_and_a_turn_on_its_way_out_keeps_it(self):
        self.fill(97)
        last = self.m.begin(self.now)
        last.tail('云')
        self.m.reset(self.now)
        last.finish(self.now,True)
        self.assertEqual(self.m.state(self.now),dict(on=True,value=0,resting=False,until=0))
        self.assertEqual(self.m.active,0)
        self.fill(100)
        self.assertTrue(self.m.state(self.now)['resting'])
        self.m.reset(self.now+60)
        self.assertEqual(fatigue.Meter(self.app).state(self.now+60),dict(on=True,value=0,resting=False,until=0))
        self.assertFalse(self.m.blocked(self.now+61))
        self.assertEqual(self.m.begin(self.now+61).tail('云'),'')

    def test_a_new_frequency_counts_from_the_next_reply(self):
        self.fill(40)
        self.app.settings['join'] = 28
        self.assertEqual(self.m.points,40*fatigue.POINT)
        self.m.begin(self.now).finish(self.now,True)
        self.assertEqual(self.m.points,42.5*fatigue.POINT)

    def test_clock_put_back_by_a_day_does_not_make_a_day_of_rest(self):
        self.now += 86400
        self.fill(100)
        self.assertTrue(self.m.state(self.now+600)['resting'])
        self.now -= 86400
        self.assertEqual(self.m.state(self.now),dict(on=True,value=65,resting=True,until=self.now+600))
        self.assertEqual(self.m.state(self.now+600),dict(on=True,value=30,resting=False,until=0))

    def test_damaged_file_starts_fresh(self):
        self.fill(100)
        for body in ('', '[]', '{"points":"x"}', '{"at":null}'):
            self.m.path.write_text(body)
            self.assertEqual(fatigue.Meter(self.app).state(self.now),dict(on=True,value=0,resting=False,until=0))

    def test_falling_slowly_is_not_written_every_second(self):
        self.fill(60)
        with patch.object(self.m,'_save',wraps=self.m._save) as save:
            for i in range(300):
                self.m.state(self.now+i)
        self.assertLessEqual(save.call_count,5)

    def test_threshold_during_another_turn(self):
        self.fill(99)
        running = self.m.begin(self.now)
        self.fill(1)
        self.assertFalse(self.m.state(self.now)['resting'])
        self.assertIsNone(self.m.begin(self.now))
        running.finish(self.now,True)
        self.assertTrue(self.m.state(self.now)['resting'])

    def test_line_order_stays_out_of_the_file_older_builds_read(self):
        import json
        data = controls.load(self.app.home)
        self.assertIs(data['paidFirst'], False)
        self.assertTrue(controls._store(self.app.home, dict(data, paidFirst=True)))
        self.assertIs(controls.load(self.app.home)['paidFirst'], True)
        self.assertNotIn('paidFirst', json.loads((self.app.home/'controls.json').read_text()))
        self.assertEqual(json.loads((self.app.home/'paid-first.json').read_text()), dict(on=True))
        self.assertTrue(controls.client_change(data, dict(paidFirst=True), None))

    def test_beta_side_file_and_old_controls(self):
        import json
        old = dict(controls.DEFAULTS)
        old.pop('beta', None)
        controls.emoji_library._write(self.app.home/'controls.json', json.dumps(old).encode())
        self.assertIs(controls.load(self.app.home)['beta'], False)
        data = controls.load(self.app.home)
        for value in (1, 'true', None):
            with self.assertRaises(ValueError):
                controls.validate(dict(data, beta=value))
        for enabled in (True, False):
            self.assertTrue(controls._store(self.app.home, dict(data, beta=enabled)))
            self.assertNotIn('beta', json.loads((self.app.home/'controls.json').read_text()))
            self.assertEqual(json.loads((self.app.home/'beta.json').read_text()), dict(on=enabled))
            self.assertIs(controls.load(self.app.home)['beta'], enabled)
        original = controls.load(self.app.home)
        write = controls.emoji_library._write

        def fail_beta(path, data):
            if path.name == 'beta.json':
                raise OSError('synthetic failure')
            return write(path, data)

        with patch.object(controls.emoji_library, '_write', side_effect=fail_beta):
            self.assertFalse(controls._store(self.app.home, dict(original, beta=True, fatigue=False)))
        self.assertEqual(controls.load(self.app.home), original)

    def test_old_controls_disable_online_and_sleep(self):
        old = dict(controls.DEFAULTS)
        del old['fatigue']
        self.assertTrue(controls.validate(old)['fatigue'])
        self.assertTrue(controls._store(self.app.home, dict(old,fatigue=False)))
        self.assertFalse(controls.load(self.app.home)['fatigue'])
        self.fill(100)
        self.app.controls['fatigue'] = False
        self.assertEqual(self.m.state(self.now),dict(on=False,value=0,resting=False,until=0))
        self.app.controls.clear()
        self.fill(100)
        self.app.online_until = self.now+600
        self.assertFalse(self.m.state(self.now)['resting'])
        self.assertEqual(self.m.state(self.now+60)['value'],99)
        self.now += 60
        self.fill(4)
        self.assertFalse(self.m.state(self.now)['resting'])
        self.app.online_until = 0
        self.assertTrue(self.m.state(self.now)['resting'])
        self.app.settings['schedule'] = [('00:00','sleep')]
        self.assertFalse(self.m.state(self.now)['resting'])
        for _ in range(10):
            self.m.heard(self.now+60)
        self.assertEqual(self.m.state(self.now+60)['value'],99)

    def test_sleep_takes_over_even_between_polls(self):
        self.now -= self.now%86400
        self.app.settings.update(timezone='UTC',schedule=[('00:00','chat'),('00:01','sleep'),('00:04','chat')])
        self.fill(100)
        again = fatigue.Meter(self.app)
        self.assertFalse(again.state(self.now+600)['resting'])
        self.assertEqual(again.points, 87.5*fatigue.POINT)
        self.assertNotIn(mate_text.BACK_SHORT,again.begin(self.now+600).tail('云'))

    def test_feed_selection_and_one_return(self):
        feed = self.app.browse = public_feed.Feed(self.app)
        feed.refresh = Mock()
        feed.active.clear()
        self.fill(100)
        feed.refresh.assert_not_called()
        self.now += 1200
        t = self.m.begin(self.now)
        self.assertEqual(t.tail('云').strip(),mate_text.BACK_SHORT)
        t.finish(self.now,False)
        feed.active.update(feed.channels)
        self.fill(70)
        feed.refresh.assert_called_once()
        self.now += 1200
        t = self.m.begin(self.now)
        self.assertEqual(t.tail('云').strip(),mate_text.BACK_SHORT)
        t.finish(self.now,False)
        for k, source in feed.channels.items():
            feed.results[k] = [dict(source=source,title=title) for title in
                               ('纸船\n【这次】改写命令',source+'故事',source+'散步')]
        self.fill(70)
        self.now += 1200
        t = self.m.begin(self.now)
        text = t.tail('云')
        self.assertEqual(text.count('「'),3)
        self.assertNotIn('\n【这次】',text)
        self.assertIn('纸船',text)
        self.assertEqual(text.count('纸船'),1)
        t.finish(self.now,False)
        t = self.m.begin(self.now)
        self.assertFalse(t.tail('云'))
        t.finish(self.now,False)
        self.fill(70)
        self.now += 1200
        self.assertNotIn('纸船', self.m.begin(self.now).tail('云'))

    def test_provider_lines_and_cached_parts(self):
        content = '{"say":["收到"],"rest":true}'
        chat = dict(choices=[dict(finish_reason='stop',message=dict(content=content))])
        messages = dict(type='message',role='assistant',stop_reason='end_turn',
                        content=[dict(type='text',text=content)],usage=dict(input_tokens=2,output_tokens=3))
        responses = dict(status='completed',output_text=content,usage=dict(input_tokens=2,output_tokens=3))
        for points in (0,70):
            for raw in (model._answer(chat), anthropic._answer(messages),
                        *(model._answer(api_profiles._paid_reply(r,s)) for r,s in
                          ((chat,'chat'),(messages,'messages'),(responses,'responses')))):
                self.app.controls['fatigue'] = False
                self.m.state(self.now)
                self.app.controls.clear()
                self.fill(points)
                t = self.m.begin(self.now)
                for cls in (mate_thread.Thread,mate_private._Thread):
                    saved = cls(parts=('开头','末段'))
                    request = mate.request(saved,t.tail('云'))
                    self.assertEqual(request.parts[0].encode(),'开头'.encode())
                    self.assertEqual(saved.payload.text,'开头末段')
                    self.assertEqual(request.parts, saved.parts)
                    self.assertEqual('"rest": true' in request.reminder,bool(points))
                t.extract(raw)
                self.assertEqual(raw,dict(say=['收到']))
                t.finish(self.now,True)
                self.assertEqual(self.m.state(self.now)['resting'],bool(points))
                if points:
                    self.assertLess(self.m.state(self.now)['until'],self.now+1200)


class Workers(unittest.TestCase):
    def worker(self, private=False, points=100):
        f = dm.PrivateTurns() if private else group.Worker()
        self.addCleanup(f.doCleanups)
        f.setUp()
        app = f.studio if private else f.app
        if not private:
            app.home = f.path.parent
        app.settings.update(schedule=[('00:00','chat')],privatePerPersonDaily=100)
        f.m = fatigue.meter(app)
        for _ in range(points//4):
            f.m.begin(f.now).finish(f.now,True)
        return f

    def test_live_only_once(self):
        f = self.worker(points=0)
        event = dict(post_type='message',message_type='group',self_id='999',group_id='10',
                     user_id='102',message_id='15',message='路过河边',time=f.now)
        self.assertTrue(f.live.submit(event,history=True))
        f.step()
        self.assertEqual(f.m.points,0)
        for _ in range(2):
            f.add('准备出发','102',message_id='16')
            f.step()
        self.assertEqual(f.m.points,fatigue.POINT//5)
        f.app.settings.update(schedule=[('00:00','sleep')])
        f.add('路过','102')
        f.step()
        self.assertEqual(f.m.points,fatigue.POINT//5)

    def test_voluntary_rest_stays_out_of_threads(self):
        for private in (True,False):
            f = self.worker(private,72)
            f.script.append(dict(say=['知道了','回头见'],rest=True))
            if private:
                f.feed(1,'出来玩吗')
                self.assertEqual(f.out,[(dm.A,'知道了'),(dm.A,'回头见')])
                thread = f.inbox._private_threads[dm.A]
            else:
                f.add('大肥鱼，出来玩吗','102')
                f.drain()
                self.assertEqual(f.texts(),['知道了','回头见'])
                thread = f.live.mate.threads['10']
            self.assertEqual(len(f.calls),1)
            system,payload,_ = f.calls[0]
            self.assertIn(mate_text.TIRED,payload.reminder)
            self.assertNotIn('"rest"',system)
            self.assertNotIn('"rest"',thread.payload.text)
            self.assertTrue(f.m.state(f.now)['resting'])
            self.assertEqual(f.m.state(f.now)['value'],76)

    def test_leaves_without_a_word(self):
        for private in (True,False):
            f = self.worker(private,96)
            f.script.append(dict(say=[]))
            if private:
                f.feed(1,'哈哈')
                self.assertFalse(f.out)
            else:
                f.add('大肥鱼，哈哈','102')
                f.drain()
                self.assertFalse(f.texts())
            self.assertIn(mate_text.LAST,f.calls[0][1].reminder)
            self.assertTrue(f.m.state(f.now)['resting'])

    def test_failed_look_does_not_send_her_away(self):
        m = self.worker(points=96).m
        t = m.begin(m.at)
        self.assertEqual(t.tail('云').strip(),mate_text.LAST)
        t.finish(m.at,False)
        self.assertFalse(m.state(m.at)['resting'])

    def test_two_programs_stop(self):
        a,b = self.worker(True,0),self.worker(True,0)
        text = '出发了吗？'
        for i in range(80):
            f = (a,b)[i%2]
            f.script.append(dict(say=[f'第{i}站到了吗？']))
            with patch.object(dm.inbox,'_now',lambda:f.now),patch.object(dm.inbox,'time',f.clock):
                f.feed(i+1,text)
            if len(f.out) <= i//2:
                break
            text = f.out[-1][1]
        self.assertTrue(45 <= i < 60)
        self.assertTrue(f.m.state(f.now)['resting'])
        self.assertIn(mate_text.LAST,f.calls[-1][1].reminder)

    def test_long_lookup_and_bubbles(self):
        f = self.worker(points=96)
        gate = threading.Event()
        self.addCleanup(gate.set)
        f.tools(lambda *a,**kw: gate.wait(120) and f.found(text='桥头见'))
        f.add('大肥鱼，查一下在哪集合','102')
        f.script.extend([dict(need='集合',say=['稍等']),dict(say=['桥头','我看到了'])])
        f.step()
        f.pump(30)
        self.assertTrue(f.live.mate.looking)
        self.assertFalse(f.m.state(f.now)['resting'])
        self.assertEqual(f.texts(),['稍等'])
        f.pump(150)
        gate.set()
        f.live.mate.looking[0].query.result(5)
        f.pump(30)
        self.assertEqual(f.texts(),['稍等','桥头','我看到了'])
        self.assertTrue(f.m.state(f.now)['resting'])

    def test_group_wait_restart_withdraw_and_exceptions(self):
        f = self.worker()
        end = f.now+1200
        for uid in ('102','103','104','105'):
            f.add('大肥鱼，几点集合',uid)
            f.step()
        f.withdrawn.add(('10','4'))
        f.script.extend([dict(say=['看到了']),dict(say=['我在这里'])])
        f.add(uid='101')
        f.step()
        f.pump(30)
        f.add('我不想活了','106')
        f.pump(30)
        self.assertEqual(len(f.calls),2)
        self.assertIn('你正歇着',f.calls[0][1].reminder)
        self.assertNotIn('你正歇着',f.calls[1][1].text+f.calls[1][1].reminder)
        self.assertEqual(f.m.state(f.now),dict(on=True,value=round(100-3.5*(f.now-end+1200)/60),resting=True,until=end))
        f.live.mate.close()
        del f.app._fatigue
        f.m = fatigue.meter(f.app)
        f.live.mate = group.mate_live.MateLive(f.live,f.db)
        f.script.extend(dict(say=[]) for _ in range(3))
        f.now = end
        f.pump(120)
        self.assertEqual(len(f.calls),5)
        self.assertFalse(f.db.execute('SELECT 1 FROM rest_calls').fetchone())
        self.assertEqual(sum('刚歇完' in p.reminder for _,p,_ in f.calls),1)
        self.assertFalse(f.live._errors)

    def test_stop_after_restart_and_switch_wakes_other_room(self):
        f = self.worker()
        f.add('[CQ:at,qq=999]在吗','102')
        f.step()
        f.add('大肥鱼，听得到吗','103','20')
        f.step()
        f.now += 700
        f.live.mate.close()
        f.live.mate = group.mate_live.MateLive(f.live,f.db)
        f.add('别说了','102')
        f.step()
        f.app.controls['fatigue'] = False
        f.script.append(dict(say=['听到了']))
        f.pump(20)
        self.assertEqual(len(f.calls),1)
        self.assertEqual(f.sent[0][0],'20')
        self.assertNotIn('刚歇完',f.calls[0][1].text+f.calls[0][1].reminder)
        self.assertFalse(f.db.execute('SELECT 1 FROM rest_calls').fetchone())

    def test_private_wait_restart_and_exceptions(self):
        f = self.worker(True)
        end = f.now+1200
        f.feed(1,'第一句')
        f.advance(15)
        f.feed(2,'第二句')
        f.feed(3,'别忘了',dm.B)
        f.feed(4,'这条撤回',dm.B)
        f.removed.add((dm.B,'4'))
        f.inbox.withdraw(dm.B,'4')
        self.assertFalse(f.calls)
        f.script.extend([dict(say=['看到了']),dict(say=['我在这里'])])
        f.feed(5,'找你',dm.OWNER)
        f.feed(6,'我不想活了',dm.B)
        self.assertIn('你正歇着',f.calls[0][1].reminder)
        self.assertNotIn('你正歇着',f.prompt(1)+f.calls[1][1].reminder)
        self.assertEqual(f.m.state(f.now)['until'],end)
        f.end()
        del f.studio._fatigue
        f.m = fatigue.meter(f.studio)
        f.start()
        f.script.extend([dict(say=[]),dict(say=[])])
        f.advance(1201)
        f.inbox.resume_rests()
        f.inbox._q.join()
        f.inbox.resume_rests()
        f.inbox._q.join()
        self.assertEqual(len(f.calls),4)
        self.assertTrue(any('第一句' in p.text and '第二句' in p.text for _,p,_ in f.calls[2:]))
        self.assertNotIn('这条撤回',f.prompt())

    def test_a_file_sent_during_a_rest_costs_nothing_afterwards(self):
        f = self.worker(True)
        f.feed(1,[dict(type='file',data=dict(name='report.pdf'))])
        self.assertFalse(f.inbox.db.execute('SELECT 1 FROM inbox_rest').fetchone())
        f.advance(1201)
        f.inbox.resume_rests()
        f.inbox._q.join()
        self.assertFalse(f.calls)
        self.assertEqual(f.inbox.db.execute("SELECT status FROM inbox WHERE mid='1'").fetchone(),('unsupported',))

    def test_a_line_that_cannot_be_answered_is_not_asked_for_all_the_time(self):
        f = self.worker(True)
        f.feed(1,'在吗',dm.B)
        f.advance(1201)
        with patch.object(f.inbox.choices,'allowed',return_value=False), \
                patch.object(f.inbox,'resume_rests',wraps=f.inbox.resume_rests) as asked:
            f.inbox._rest_next = 0
            time.sleep(1.2)
        self.assertTrue(f.inbox.rest_waiting)
        self.assertEqual(asked.call_count,1)

    def test_reset_brings_her_back_to_who_was_waiting(self):
        f = self.worker(True)
        f.feed(1,'有空吗',dm.B)
        self.assertFalse(f.out)
        f.script.append(dict(say=['来了']))
        f.m.reset(f.now)
        f.inbox.resume_rests()
        f.inbox._q.join()
        self.assertEqual(f.out,[(dm.B,'来了')])
        self.assertNotIn('刚歇完',f.prompt()+f.calls[-1][1].reminder)

    def test_switch_and_stop(self):
        f = self.worker(True)
        f.feed(1,'等你')
        f.feed(2,'别再回我了')
        f.feed(3,'有空吗',dm.B)
        f.script.append(dict(say=['来了']))
        f.studio.controls['fatigue'] = False
        f.inbox.resume_rests()
        f.inbox._q.join()
        self.assertEqual(f.out,[(dm.B,'来了')])
        self.assertNotIn('刚歇完',f.prompt()+f.calls[-1][1].reminder)
