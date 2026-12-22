"""Failed image reads must carry an explicit reason, not a bare placeholder."""
import unittest

from luo import media_repair, qq_media


class ImageReasonTest(unittest.TestCase):
    def setUp(self):
        qq_media.take_reason()

    def test_room_miss_records_reason_once(self):
        qq_media.miss('123456', 'get_image_timeout')
        self.assertEqual(qq_media.take_reason(), 'get_image_timeout')
        self.assertEqual(qq_media.take_reason(), '')

    def test_roomless_miss_still_records(self):
        qq_media.miss(None, 'reference_timeout')
        self.assertEqual(qq_media.take_reason(), 'reference_timeout')

    def test_unknown_reason_ignored(self):
        qq_media.miss('123456', 'nonsense')
        self.assertEqual(qq_media.take_reason(), '')

    def test_describe(self):
        self.assertIn('超时', qq_media.describe('reference_timeout'))
        self.assertIn('重试', qq_media.describe('reference_timeout'))
        self.assertTrue(qq_media.describe(''))

    def test_reason_suffix_keeps_repair_mark(self):
        text = '[图片未读取]' + '（' + qq_media.describe('reference_timeout') + '）'
        self.assertEqual(text.count(media_repair.MARK), 1)


if __name__ == '__main__':
    unittest.main()
