import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from luo import directory


class GroupDisplay(unittest.TestCase):
    def test_authorized_cache_and_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            def reopen():
                return directory.Directory(Path(tmp), '123456', ['81001','81002'], '654321')
            app = SimpleNamespace(directory=reopen(), mutex=threading.Lock(),
                chats=SimpleNamespace(reading=threading.Lock(), _current=lambda:True),
                transport=SimpleNamespace(connected=True, directory=Mock(return_value=[
                    dict(id='81001',name='第一群'), dict(id='81002',name='第二群'), dict(id='81003',name='其他群')])))
            with patch.object(directory, '_group_photo', side_effect=[b'fixture', OSError()]) as fetch:
                self.assertFalse(directory.sync_groups(app))
                self.assertEqual([c.args[0] for c in fetch.call_args_list], ['81001','81002'])
            cached = reopen()
            self.assertEqual(cached.group('81001','')['alias'], '第一群')
            self.assertTrue(cached.group('81001','')['avatar'].startswith('/media/'))
            self.assertEqual(cached.group('81002',''), dict(alias='第二群', avatar=''))
            self.assertEqual(cached.group('81001','自定义')['alias'], '自定义')
            self.assertNotIn('81003', cached.group_names)
            app.transport.directory.return_value = []
            self.assertFalse(directory.sync_groups(app))
            self.assertEqual(reopen().group('81001','')['alias'], '第一群')
