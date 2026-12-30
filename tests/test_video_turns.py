"""Offline turn tests use the normal group worker and private queue with a gated clip store."""
import base64
import threading
import time
import unittest
from unittest.mock import patch

import test_mate_live as group
import test_mate_private as private
from test_owner_name import use_legacy_owner as setUpModule
from test_private_inbox import PNG
from test_qq_clips import VIDEO
from luo import mate, mate_live, preview_image, timeline, video
from platforms import capabilities
from windows import media


def segment(kind='video'):
    return dict(type=kind,data=dict(file='base64://'+base64.b64encode(VIDEO).decode()))


def sheets(data, *, alternatives):
    # Distinguish complete reduced selections from the first pages of the longer selection.
    for n in (1,2,3):
        alternatives[n] = [bytes([n,i]) for i in range(n)]
    return alternatives[3]


def selected(images):
    return [tuple(base64.b64decode(uri.partition(',')[2])) for uri in images]


class Gated(unittest.TestCase):
    def install(self, app):
        app.manual = dict(mediaPaused=False)
        log = self.log = app.timeline = timeline.Timeline(app)
        self.addCleanup(log.clips.clear)
        self.enterContext(patch.object(preview_image,'film',side_effect=sheets))
        self.started, self.release = threading.Event(), threading.Event()
        self.workers = []
        original = log.clips.get

        def download(url):
            self.workers.append(threading.current_thread())
            self.started.set()
            self.release.wait(3)
            return original(url)

        self.enterContext(patch.object(log.clips,'get',side_effect=download))
        self.addCleanup(self.finish)

    def finish(self):
        self.release.set()
        for worker in self.workers:
            worker.join(3)
            self.assertFalse(worker.is_alive())


class Groups(Gated):
    def setUp(self):
        g = self.g = group.Worker()
        g.setUp()
        self.addCleanup(g.doCleanups)
        g.app.bot, g.app.rooms, g.app.home = g.live.bot, g.live.rooms, g.path.parent
        self.room, self.other = sorted(g.live.rooms)
        self.scope = timeline.channel(self.room,None)
        self.call = dict(type='at',data=dict(qq=g.live.bot))
        self.install(g.app)

    def ingest(self, parts, **kwargs):
        self.g.add(parts,room=self.room,**kwargs)
        event = self.g.live._queues[self.room][-1].event
        self.log.capture(event)
        self.g.step()
        return event

    def begin(self):
        event = self.ingest([self.call,segment()])
        self.assertTrue(self.started.wait(1))
        self.g.now += 7
        self.g.step()
        self.assertEqual(len(self.g.live.mate.waiting),1)
        self.assertFalse(self.g.calls)
        return event

    def test_arrival_and_wait_yield_to_other_room_then_full_scene(self):
        g = self.g
        self.begin()
        g.add(room=self.other)
        g.step()
        g.script.extend([dict(say=[]),dict(say=[])])
        g.now += 7
        g.step()
        self.assertEqual(len(g.calls),1)
        self.assertNotIn('[视频',g.calls[0][1].text)
        self.assertTrue(self.workers[0].is_alive())
        self.finish()
        g.step()
        self.assertIn('[视频：图A图B图C]',g.calls[-1][1].text)
        self.assertEqual(selected(g.calls[-1][2]),[(3,0),(3,1),(3,2)])
        self.assertFalse(g.db.execute('SELECT 1 FROM display_media').fetchone())
        self.assertNotIn('base64',self.log.path.read_text())

    def test_windows_wait_can_cover_slow_decode_but_resumes_as_soon_as_it_finishes(self):
        self.enterContext(patch.object(video.capabilities, 'media', return_value=capabilities.WINDOWS))
        self.enterContext(patch.object(media, 'video_budget_available', return_value=True))
        g = self.g
        self.begin()
        self.assertEqual(g.live.mate.waiting[0].batch.video_until - g.now, media.VIDEO_REPLY_WAIT)
        g.now += 18
        self.assertIsNone(g.live.mate.pick()[0])
        self.finish()
        g.script.append(dict(say=[]))
        g.step()
        self.assertEqual(selected(g.calls[0][2]), [(3,0),(3,1),(3,2)])

    def test_total_wait_timeout_and_next_look(self):
        g = self.g
        self.begin()
        g.script.extend([dict(say=[]),dict(say=[])])
        g.now += 14.9
        self.assertIsNone(g.live.mate.pick()[0])
        g.now += .1
        g.step()
        self.assertFalse(g.calls[0][2])
        self.assertIn('[视频]',g.calls[0][1].text)
        self.assertIn('别猜视频',g.calls[0][1].text)
        self.finish()
        g.add(room=self.room)
        g.drain()
        self.assertIn('[视频：图A图B图C]',g.calls[-1][1].text)
        self.assertEqual(g.calls[-1][1].parts[:-1], g.calls[0][1].parts)
        self.assertIn('[视频：图A图B图C]',g.calls[-1][1].parts[-1])
        self.assertNotIn('别猜视频',g.calls[-1][1].parts[-1])
        self.assertEqual(g.calls[-1][1].text.count('别猜视频'), 1)

    def test_only_addressed_new_or_quoted_waits(self):
        g = self.g
        event = self.ingest([segment('short_video')])
        self.assertTrue(self.started.wait(1))
        worker = g.live.mate
        cfg = g.engine(self.room,g.db).cfg
        def turn(reason,mid):
            look = mate_live.attention.Look(self.room,reason,mid,(),g.now,False,g.now)
            return mate_live._Turn(mate_live._Batch(look,1),'',mid)
        mid = event['message_id']
        result = worker._scene(turn('glance',mid),cfg,g.now)
        self.assertIn('[视频]',result[0].text)
        self.assertFalse(worker.waiting)
        worker.seen[self.room] = result[0].lines[-1].seq
        other = self.ingest([self.call,dict(type='text',data=dict(text='合成问题'))])
        self.assertIsNotNone(worker._scene(turn('addressed',other['message_id']),cfg,g.now))
        quoted = self.ingest([self.call,dict(type='reply',data=dict(id=mid))])
        self.assertIsNone(worker._scene(turn('addressed',quoted['message_id']),cfg,g.now))

    def test_recall_wakes_waiter_and_prevents_late_result(self):
        event = self.begin()
        self.log.notice(dict(event,post_type='notice',notice_type='group_recall',time=int(self.g.now)))
        self.g.step()
        self.finish()
        self.assertFalse(self.g.calls)
        self.assertIsNone(self.log.films.get(self.scope,event['message_id']))

    def test_group_switch_and_epoch_cannot_resurrect(self):
        event = self.begin()
        self.g.app.modes[self.room] = 'mute'
        self.g.live.revoke(self.room)
        self.g.app.modes.clear()
        self.g.step()
        self.finish()
        self.assertFalse(self.g.calls)
        self.assertIsNone(self.log.films.get(self.scope,event['message_id']))

    def test_pause_blocks_late_decode(self):
        event = self.begin()
        self.g.app.manual['mediaPaused'] = True
        self.g.script.append(dict(say=[]))
        self.g.step()
        self.finish()
        self.g.app.manual['mediaPaused'] = False
        self.assertIsNone(self.log.films.get(self.scope,event['message_id']))
        self.assertIn('别猜视频',self.g.calls[-1][1].text)
        self.assertFalse(self.g.calls[-1][2])

    def reply_with_bystander(self, invalidate):
        event = self.ingest([segment()],uid=private.B)
        self.assertTrue(self.started.wait(1))
        self.finish()
        def answer():
            invalidate(event)
            return dict(say=['合成答复'])
        self.g.script.append(answer)
        self.ingest([self.call,dict(type='text',data=dict(text='合成问题'))])
        self.g.drain()
        self.assertIn('[视频：图A图B图C]',self.g.calls[0][1].text)
        self.assertEqual(self.g.texts(),['合成答复'])

    def test_bystander_recall_during_generation(self):
        self.reply_with_bystander(lambda event: self.log.notice(
            dict(event,post_type='notice',notice_type='group_recall',time=int(self.g.now))))

    def test_expiry_during_generation(self):
        def expire(event):
            self.log.films.get(self.scope,event['message_id']).stamp -= 600
            self.log.films.trim()
        self.reply_with_bystander(expire)

    def test_eviction_during_generation(self):
        def evict(event):
            self.log.films.get(self.scope,event['message_id']).size = 25*1024**2
            self.log.films.trim()
        self.reply_with_bystander(evict)

    def test_pause_during_generation(self):
        def pause(event):
            self.g.app.manual['mediaPaused'] = True
            self.log.films.trim()
        self.reply_with_bystander(pause)

    def test_one_recall_keeps_waiting_for_second_video(self):
        first = self.ingest([segment()],uid=private.B)
        self.assertTrue(self.started.wait(1))
        self.ingest([self.call,segment()])
        self.g.now += 7
        self.g.step()
        self.assertEqual(len(self.g.live.mate.waiting[0].watching),2)
        self.log.notice(dict(first,post_type='notice',notice_type='group_recall',time=int(self.g.now)))
        self.assertIsNone(self.g.live.mate.pick()[0])
        self.finish()
        self.g.script.append(dict(say=[]))
        self.g.drain()
        self.assertEqual(selected(self.g.calls[0][2]),[(3,0),(3,1),(3,2)])

    def test_asker_picture_before_other_video(self):
        self.ingest([dict(type='image',data=dict(file=PNG))])
        self.ingest([segment()],uid=private.B)
        self.assertTrue(self.started.wait(1))
        self.finish()
        self.ingest([self.call,dict(type='text',data=dict(text='合成问题'))])
        self.g.script.append(dict(say=[]))
        self.g.drain()
        _, prompt, images = self.g.calls[0]
        self.assertIn('[图A]',prompt.text)
        self.assertIn('[视频：图B图C]',prompt.text)
        self.assertNotIn('别猜图',prompt.text)
        self.assertEqual(selected(images[1:]),[(2,0),(2,1)])

    def test_asker_picture_survives_many_newer_bystander_pictures(self):
        photo = dict(type='image',data=dict(file=PNG))
        self.ingest([photo])
        for _ in range(2):
            self.ingest([photo]*2,uid=private.B)
        self.ingest([segment()],uid=private.B)
        self.assertTrue(self.started.wait(1))
        self.finish()
        self.ingest([self.call,dict(type='text',data=dict(text='合成问题'))])
        self.g.script.append(dict(say=[]))
        self.g.drain()
        _, prompt, images = self.g.calls[0]
        self.assertIn('[图A]',prompt.text)
        self.assertNotIn('别猜图',prompt.text)
        self.assertEqual(selected(images[1:]),[(2,0),(2,1)])

    def test_quoted_video_first_and_displaced_asker_picture_warns(self):
        self.ingest([dict(type='image',data=dict(file=PNG))])
        other = self.ingest([segment()],uid=private.B)
        self.assertTrue(self.started.wait(1))
        self.finish()
        self.ingest([self.call,dict(type='reply',data=dict(id=other['message_id']))])
        self.g.script.append(dict(say=[]))
        self.g.drain()
        _, prompt, images = self.g.calls[0]
        self.assertEqual(selected(images),[(3,0),(3,1),(3,2)])
        self.assertIn('[图]',prompt.text)
        self.assertIn('别猜图',prompt.text)

    def test_quoted_picture_before_new_video_even_if_seen(self):
        photo = self.ingest([dict(type='image',data=dict(file=PNG))],uid=private.B)
        self.g.live.mate.seen[self.room] = self.g.db.execute('SELECT max(seq) FROM lines').fetchone()[0]
        self.ingest([segment()])
        self.assertTrue(self.started.wait(1))
        self.finish()
        self.ingest([self.call,dict(type='reply',data=dict(id=photo['message_id']))])
        self.g.script.append(dict(say=[]))
        self.g.drain()
        _,prompt,images = self.g.calls[0]
        self.assertIn('[图A]',prompt.text)
        self.assertEqual(selected(images[1:]),[(2,0),(2,1)])

    def test_typed_video_caption_before_real_segment(self):
        self.ingest([self.call,dict(type='text',data=dict(text='例子[视频 · 样片]，实拍')),segment()])
        self.assertTrue(self.started.wait(1))
        self.finish()
        self.g.script.append(dict(say=[]))
        self.g.drain()
        _,prompt,images = self.g.calls[0]
        self.assertIn('，实拍[视频：图A图B图C]',prompt.text)
        self.assertEqual(selected(images),[(3,0),(3,1),(3,2)])

    def test_typed_video_before_real_segment(self):
        self.ingest([self.call,dict(type='text',data=dict(text='[视频]文字')),segment()])
        self.assertTrue(self.started.wait(1))
        self.finish()
        self.g.script.append(dict(say=[]))
        self.g.drain()
        prompt = self.g.calls[0][1].text
        self.assertIn('[视频]文字[视频：图A图B图C]',prompt)
        self.assertNotIn('别猜视频',prompt)

    def test_trigger_photo_and_reduced_video_before_later_photo(self):
        photo = dict(type='image',data=dict(file=PNG))
        event = self.ingest([self.call,photo,segment()])
        self.assertTrue(self.started.wait(1))
        self.finish()
        self.ingest([photo])
        worker = self.g.live.mate
        mid = event['message_id']
        look = mate_live.attention.Look(self.room,'addressed',mid,(),self.g.now,False,self.g.now)
        t = mate_live._Turn(mate_live._Batch(look,1),'',mid)
        view,images,_,_ = worker._scene(t,self.g.engine(self.room,self.g.db).cfg,self.g.now)
        self.assertIn('[图A][视频：图B图C]',view.text)
        self.assertEqual(view.lines[-1].text,'[图]')
        self.assertEqual(selected(images[1:]),[(2,0),(2,1)])
        self.assertEqual(mate.parse({'say':['[视频：图B图C]']},view)[1],'marker')
        self.g.now += 600
        self.assertIsNone(self.log.films.get(self.scope,mid))

    def test_bounded_queue_and_single_worker(self):
        self.ingest([segment()])
        self.assertTrue(self.started.wait(1))
        with self.assertLogs(video.__name__,'WARNING') as logs:
            for _ in range(7):
                self.ingest([segment()])
        self.assertIn('队列已满',logs.output[0])
        self.assertEqual(len(self.log.films.queue),6)
        self.finish()
        self.assertEqual(len(set(self.workers)),1)


class Private(Gated):
    def setUp(self):
        p = self.p = private.PrivateTurns()
        p.setUp()
        self.addCleanup(p.doCleanups)
        p.studio.inbox = p.inbox
        self.install(p.studio)
        self.scope = timeline.channel(None,private.A)
        # Give the real background thread a chance while the inbox's simulated clock advances.
        def advance(seconds):
            p.advance(seconds)
            if self.started.is_set() and self.release.is_set():
                time.sleep(.002)
            else:
                time.sleep(0)
        p.clock.sleep = advance

    def recall(self, mid):
        self.log.notice(dict(post_type='notice',notice_type='friend_recall',user_id=private.A,
                             self_id=self.p.studio.bot,message_id=str(mid),time=int(time.time())))

    def test_recall_video_during_generation_rebuilds_text_turn(self):
        p = self.p
        self.release.set()
        p.events = [(1,lambda: p.submit(2,[segment()]))]
        p.script = [lambda: self.recall(2) or dict(say=['旧结果']),dict(say=['新结果'])]
        p.feed(1,'保留的文字')
        self.assertEqual(len(p.calls),2)
        self.assertTrue(p.calls[0][2])
        self.assertFalse(p.calls[1][2])
        self.assertIn('保留的文字',p.prompt())
        self.assertNotIn('[视频',p.prompt())
        self.assertEqual(p.out,[(private.A,'新结果')])

    def test_recall_last_video_while_waiting_keeps_text(self):
        p = self.p
        p.events = [(1,lambda: p.submit(2,[segment()])),(8,lambda: self.recall(2))]
        p.script = [dict(say=['合成答复'])]
        p.feed(1,'保留的文字')
        self.assertTrue(self.started.is_set())
        self.assertEqual(p.out,[(private.A,'合成答复')])
        self.assertLess(p.at[0],9)
        self.assertNotIn('[视频',p.prompt())
        self.assertIn('保留的文字',p.prompt())
        self.assertEqual([r[:2] for r in p.rows()],[('1','sent'),('2','skipped')])

    def test_pausing_an_old_video_does_not_cancel_text(self):
        p = self.p
        self.release.set()
        def pause():
            p.studio.manual['mediaPaused'] = True
            self.log.films.trim()
            return dict(say=['合成答复'])
        p.script = [dict(say=[]),pause]
        p.feed(1,[segment()])
        p.feed(2,'保留的文字')
        self.assertTrue(p.calls[1][2])
        self.assertEqual(p.out,[(private.A,'合成答复')])

    def test_last_pictures_fail_and_earlier_pictures_still_show(self):
        p = self.p
        p.events = [(1,lambda: p.submit(2,[dict(type='image',data={})]*3))]
        p.script = [dict(say=[])]
        p.feed(1,[dict(type='image',data=dict(file=PNG))]*2)
        self.assertEqual(len(p.calls[0][2]),2)
        self.assertIn('[图A][图B]',p.prompt())
        self.assertIn('[图][图][图]',p.prompt())

    def test_private_trigger_video_displaces_earlier_picture_with_warning(self):
        self.release.set()
        p = self.p
        p.events = [(1,lambda: p.submit(2,[segment()]))]
        p.script = [dict(say=[])]
        p.feed(1,[dict(type='image',data=dict(file=PNG))])
        self.assertEqual(selected(p.calls[0][2]),[(3,0),(3,1),(3,2)])
        self.assertIn('别猜图',p.prompt())

    def test_newest_private_pictures_first_and_reused(self):
        p = self.p
        p.studio.controls['lookup'] = 'local'
        photo = dict(type='image',data=dict(file=PNG))
        p.events = [(1,lambda: p.submit(2,[photo])),(2,lambda: p.submit(3,'合成问题'))]
        p.script = [dict(say=[]),dict(say=[])]
        p.feed(1,[photo]*3)
        self.assertIn('[图B][图C][图]',p.prompt())
        self.assertEqual(len(p.calls[0][2]),3)
        p.feed(4,'再看刚才的图')
        self.assertEqual(p.calls[1][2],p.calls[0][2])

    def remembered(self, *script):
        """She has already looked at one photo, so a later question can refer to it."""
        self.p.studio.controls['lookup'] = 'local'
        self.release.set()
        self.p.script = [dict(say=[]),*script]
        self.p.feed(1,[self.photo()])

    @staticmethod
    def photo():
        return dict(type='image',data=dict(file=PNG))

    def test_remembered_picture_survives_a_new_one_during_generation(self):
        p = self.p
        self.remembered(lambda: p.submit(3,[self.photo()]) or dict(say=['旧']),dict(say=['新']))
        p.feed(2,'刚才的图和下一张比哪个好')
        self.assertEqual([len(c[2]) for c in p.calls],[1,1,2])
        self.assertEqual(p.calls[-1][1].image_counts,(1,1))
        self.assertIn('[图A]',p.calls[-1][1].text)

    def test_recall_during_wait_loads_the_remaining_pictures(self):
        p = self.p
        self.remembered(dict(say=['新']))
        self.release.clear()
        now = p.seconds
        p.events = [(now+1,lambda:p.submit(3,[segment()])),(now+8,lambda:self.recall(3))]
        p.feed(2,'刚才的图里是什么')
        self.assertEqual(len(p.calls[-1][2]),1)
        self.assertIn('[图A]',p.calls[-1][1].text)

    def test_recall_during_wait_frees_the_slots_it_had_taken(self):
        p = self.p
        p.script = [dict(say=['新'])]
        p.events = [(1,lambda:p.submit(2,[*[self.photo()]*3,segment()])),(8,lambda:self.recall(2))]
        p.feed(1,[self.photo(),dict(type='text',data=dict(text='这是什么'))])
        self.assertEqual(len(p.calls),1)
        self.assertEqual(len(p.calls[0][2]),1)
        self.assertIn('[图A]',p.calls[0][1].text)

    def test_quoted_album_replaces_an_older_remembered_picture(self):
        p = self.p
        self.remembered(dict(say=[]),dict(say=[]))
        now = p.seconds
        p.events = [(now+1,lambda:p.submit(3,[self.photo()])),
                    (now+2,lambda:p.submit(4,[dict(type='reply',data=dict(id='2')),
                                              dict(type='text',data=dict(text='这个'))]))]
        p.feed(2,[self.photo()]*3)
        p.feed(5,'刚才的图里是什么')
        self.assertEqual(len(p.calls[-1][2]),3)

    def test_typed_marker_split_between_text_parts(self):
        self.release.set()
        self.p.script = [dict(say=[])]
        self.p.feed(1,[dict(type='text',data=dict(text='[视')),
                       dict(type='text',data=dict(text='频]文字')),segment()])
        self.assertIn('[视频]文字[视频：图A图B图C]',self.p.prompt())
        self.assertNotIn('别猜视频',self.p.prompt())

    def test_typed_video_after_real_segment(self):
        self.release.set()
        self.p.script = [dict(say=[])]
        self.p.feed(1,[segment(),dict(type='text',data=dict(text='文字[视频]'))])
        self.assertIn('[视频：图A图B图C]文字[视频]',self.p.prompt())
        self.assertNotIn('别猜视频',self.p.prompt())

    def test_only_video_seen_then_cutoff(self):
        p = self.p
        self.release.set()
        p.script = [dict(say=[]),dict(say=[])]
        p.feed(1,[segment()])
        self.assertEqual(selected(p.calls[0][2]),[(3,0),(3,1),(3,2)])
        self.assertIn('[视频：图A图B图C]',p.prompt())
        self.assertEqual(p.inbox.db.execute('SELECT text FROM inbox').fetchone(),('[视频]',))
        p.inbox.forget(private.A,p.now)
        self.assertIsNone(self.log.films.get(self.scope,'1'))
        p.advance(2)
        p.feed(2)
        self.assertFalse(p.calls[-1][2])
        self.assertNotIn('[视频',p.prompt())

    def test_forget_during_wait_drops_late_result(self):
        p = self.p
        p.events = [(7,lambda: p.inbox.forget(private.A,p.now))]
        p.feed(1,[segment()])
        self.finish()
        self.assertFalse(p.calls)
        self.assertIsNone(self.log.films.get(self.scope,'1'))

    def test_stop_during_wait(self):
        p = self.p
        p.events = [(7,lambda: p.submit(2,'别回了'))]
        p.feed(1,[segment()])
        self.finish()
        self.assertFalse(p.calls)
        self.assertEqual(p.rows()[-1][1],'stopped')
        self.assertFalse(self.log.films.get(self.scope,'1'))

    def test_windows_private_fast_video_does_not_wait_for_the_extended_deadline(self):
        self.enterContext(patch.object(video.capabilities, 'media', return_value=capabilities.WINDOWS))
        self.enterContext(patch.object(media, 'video_budget_available', return_value=True))
        p = self.p
        p.script = [dict(say=[])]
        p.events = [(5, self.finish)]
        p.feed(1,[segment()])
        self.assertEqual(selected(p.calls[0][2]), [(3,0),(3,1),(3,2)])
        self.assertGreaterEqual(p.at[0], 5)
        self.assertLess(p.at[0], 6)

    def test_windows_private_reply_stops_waiting_at_completion(self):
        self.enterContext(patch.object(video.capabilities, 'media', return_value=capabilities.WINDOWS))
        self.enterContext(patch.object(media, 'video_budget_available', return_value=True))
        p = self.p
        p.script = [dict(say=[])]
        # Private turns start waiting after their three-second collection window.
        p.events = [(20, self.finish)]
        p.feed(1,[segment()])
        self.assertEqual(selected(p.calls[0][2]), [(3,0),(3,1),(3,2)])
        self.assertGreaterEqual(p.at[0], 20)
        self.assertLess(p.at[0], 21)

    def test_mixed_timeout_warns_and_only_video_failure_stays_unsupported(self):
        p = self.p
        p.script = [dict(say=[])]
        p.feed(1,[segment(),dict(type='text',data=dict(text='合成问题'))])
        self.assertIn('别猜视频',p.prompt())
        self.assertFalse(p.calls[-1][2])
        self.assertAlmostEqual(p.at[-1],18)
        self.finish()
        with self.assertLogs(video.__name__,'WARNING'):
            p.feed(2,[dict(type='video',data={})])
        self.assertEqual(p.rows()[-1][1],'unsupported')
        self.assertEqual(len(p.calls),1)


if __name__ == '__main__':
    unittest.main()
