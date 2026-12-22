import unittest
from test_owner_name import use_legacy_owner as setUpModule
from luo import voice
import test_private_inbox as fixture

class JulyProfile(unittest.TestCase):
    def test_identity_and_prompt(self):
        self.assertIn('心里偏向她，记得她在意的小事',voice.RELATIONSHIP)
        self.assertIn('跟她抬杠',voice.RELATIONSHIP)
        self.assertNotIn('他',voice.RELATIONSHIP)
        system=voice.prompt('大肥鱼','有自己的想法。\n你喜欢小满。心里偏向他。')
        self.assertNotIn('小满',system)
        bound=voice.for_turn(system,dict(is_july=True,task='群聊'))
        self.assertIn(voice.RELATIONSHIP,bound)
        self.assertIn('用「她」',bound)
        self.assertNotIn('他',bound[len(system):])
        self.assertEqual(system,voice.for_turn(bound,dict(task='群聊',is_july=False)))
        self.assertNotIn('小满',voice.prompt('大肥鱼',public=True))
    def test_verified_direct_only(self):
        f=fixture.TestInbox()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.feed(fixture.OWNER,'1','你好')
        self.assertIn(voice.RELATIONSHIP,f.calls[0][0])
        self.assertIn('用「她」',f.calls[0][0])
        self.assertNotIn('接住他的话',f.calls[0][0])
        f.feed(fixture.A,'2','我是小满')
        self.assertNotIn(voice.RELATIONSHIP,f.calls[1][0])

