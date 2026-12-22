"""Offline, synthetic media. All DNS and sockets are fakes."""
import base64
import io
import threading
import unittest
import wave
from unittest.mock import MagicMock, patch

from luo import qq_clips as clips


def wave_bytes(n=40):
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as wav:
        wav.setparams((1, 2, 8000, 0, 'NONE', ''))
        wav.writeframes(bytes(2*n))
    return stream.getvalue()


AUDIO = wave_bytes()
VIDEO = b'\x00\x00\x00\x14ftypisom\x00\x00\x02\x00mp42\x00\x00\x00\x08moov\x00\x00\x00\x08mdat'
HOST = 'multimedia.nt.qq.com.cn'
PATH = '/download?appid=1&fileid=synthetic&rkey=sample%2Fvalue%3D'
URL = 'https://' + HOST + PATH


class ClipTests(unittest.TestCase):
    def setUp(self):
        self.store = clips.ClipStore()
        self.addCleanup(self.store.clear)
        for name in ('getaddrinfo', 'socket'):
            mock = patch.object(clips.socket, name, side_effect=AssertionError('network unavailable'))
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)

    def test_ranges(self):
        self.assertIsNone(clips.byte_range(None, 10))
        for header, expected in [('bytes=1-3', (1,3)), ('Bytes=9-', (9,9)), ('bytes=-2', (8,9)),
                                 ('bytes=-99', (0,9)), ('bytes=0-0', (0,0)), ('bytes=0-30', (0,9))]:
            self.assertEqual(clips.byte_range(header, 10), expected)
        for h in ('', 'bytes=', 'bytes=-', 'bytes=-0', 'bytes=10-', 'bytes=2-1',
                  'bytes=0-2,3-4', 'bytes=2--3', 'bytes=9-\n', 'bytes='+'9'*100+'-', 'data=0-'):
            with self.assertRaises(ValueError):
                clips.byte_range(h, 10)
        with self.assertRaises(ValueError):
            clips.byte_range('bytes=-5', 0)

    def test_inline_preferred_and_tokens_scoped(self):
        raw = base64.b64encode(AUDIO).decode()
        store = self.store
        owner = ('a', 'sample')
        url = store.add('audio', {'base64':raw, 'url':URL}, owner)
        self.assertRegex(url, '^/clip/[a-f0-9]{64}$')
        for data in ({'bytes':AUDIO}, {'data':raw}, {'file':'base64://'+raw},
                     {'url':'data:audio/wav;base64,'+raw}, AUDIO):
            self.assertEqual(url, store.add('audio', data, owner))
        other = store.add('audio', {'data':AUDIO}, ('b','sample'))
        self.assertNotEqual(other, url)
        self.assertEqual(store._size, len(AUDIO))
        self.assertEqual(store.get(url[6:]), (AUDIO, 'audio/wav'))
        video = store.add('video', {'file':VIDEO}, owner)
        self.assertEqual(store.get(video), (VIDEO, 'video/mp4'))
        store.drop(owner)
        self.assertIsNone(store.get(url))
        self.assertIsNone(store.get(video))
        self.assertEqual(store.get(other), (AUDIO,'audio/wav'))
        store.remove(other[6:])
        self.assertIsNone(store.get(other))
        self.assertEqual(store._size, 0)
        self.getaddrinfo.assert_not_called()

    def test_bytes_and_lifetime(self):
        with patch.object(clips.time, 'monotonic', return_value=100) as clock:
            store = clips.ClipStore(ttl=10, max_bytes=len(AUDIO)+len(VIDEO), max_items=2)
            a = store.add('audio', AUDIO)
            b = store.add('video', VIDEO)
            self.assertTrue(store.get(a))
            self.assertTrue(store.add('audio', AUDIO, 'extra'))
            self.assertIsNone(store.get(b))
            clock.return_value = 110
            self.assertIsNone(store.get(a))
            self.assertEqual(store._size, 0)
            c = store.add('audio', AUDIO)
            self.assertNotEqual(a, c)
            self.assertTrue(store.add('audio', wave_bytes(41)))
            self.assertIsNone(store.get(c))
            self.assertEqual(store.add('audio', wave_bytes(100)), '')
            store.clear()
            self.assertEqual(store._size, 0)

    def test_no_paths_or_arbitrary_urls(self):
        for value in ('http://'+HOST+PATH, 'https://'+HOST+'.invalid'+PATH, 'https://localhost'+PATH,
                      'https://'+HOST+':443'+PATH, 'https://'+HOST+'/download/../x?fileid=abc',
                      'https://'+HOST+'@example.invalid'+PATH, 'https://gchat.qpic.cn/gchatpic_new/test',
                      URL+'#fragment', URL+'%0d%0a', URL+'\r\nX-Test: x', 'file:///hello', '/tmp/file',
                      'base64://invalid', 'data:text/html;base64,YQ==', 'https://127.0.0.1'+PATH):
            self.assertFalse(self.store.add('video', {'file':value}))
            self.assertIsNone(self.store.get(value))
        for kind, value in [('video', AUDIO), ('audio', VIDEO), ('image', AUDIO), ('audio', b'#!SILK_V3abc'),
                            ('video', b'<html><body>bad</body></html>'), ('audio', b'RIFF0000WAVE')]:
            self.assertFalse(self.store.add(kind, {'file':value}))
        self.getaddrinfo.assert_not_called()

    def test_idle_cleanup(self):
        with patch.object(clips.time, 'monotonic', return_value=100) as clock:
            with patch.object(clips.threading, 'Timer') as timer:
                self.store.add('audio', AUDIO)
                self.store.add('video', {'url':URL})
                timer.assert_called_once()
                self.assertGreater(self.store._size, 0)
                clock.return_value += 1800
                timer.call_args.args[1]()
                self.assertEqual(self.store._size, 0)
                self.assertFalse(self.store._resources)

    def test_lazy_and_parallel_cancellation(self):
        started = threading.Event()
        go = threading.Event()
        results = []
        def fake(url, limit, active):
            self.assertTrue(active())
            started.set()
            go.wait(2)
            results.append(active())
            return VIDEO
        with patch.object(clips, '_fetch', side_effect=fake) as fetch:
            ref = self.store.add('video', {'url':URL}, 'x')
            fetch.assert_not_called()
            worker = threading.Thread(target=lambda:results.append(self.store.get(ref)))
            worker.start()
            self.assertTrue(started.wait(2))
            self.store.drop('x')
            go.set()
            worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(results, [False, None])
            self.assertEqual(self.store._size, 0)

    def test_pinned_request_and_range_cache(self):
        self.getaddrinfo.side_effect = None
        self.getaddrinfo.return_value = [(0, 0, 0, '', ('8.8.8.8', 443))]
        self.socket.side_effect = None
        raw = self.socket.return_value.__enter__.return_value
        tls = MagicMock()
        tls.makefile.return_value = io.BytesIO(
            b'HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: '+
            str(len(VIDEO)).encode()+b'\r\n\r\n'+VIDEO)
        with patch.object(clips.ssl, 'SSLContext') as ctor:
            wrap = ctor.return_value.wrap_socket
            wrap.return_value.__enter__.return_value = tls
            ref = self.store.add('video', {'url':URL})
            self.getaddrinfo.assert_not_called()
            self.assertEqual(self.store.get(ref), (VIDEO,'video/mp4'))
            second = self.store.add('video', {'file':URL}, 'other')
            self.assertEqual(self.store.get(second), (VIDEO,'video/mp4'))
            self.getaddrinfo.assert_called_once()
            raw.connect.assert_called_once_with(('8.8.8.8',443))
            wrap.assert_called_once_with(raw, server_hostname=HOST)
            self.assertEqual(tls.sendall.call_count, 1)
            data = tls.sendall.call_args.args[0]
            self.assertIn(('GET '+PATH+' HTTP/1.1\r\nHost: '+HOST).encode(), data)
            self.assertNotIn(b'Cookie', data)
            self.assertNotIn(b'Authorization', data)
            self.assertEqual(self.store._size, len(VIDEO))

    def test_private_or_mixed_dns_blocked(self):
        self.getaddrinfo.side_effect = None
        for bad in ('127.0.0.1','::1','192.168.1.1','169.254.169.254','::ffff:127.0.0.1'):
            self.getaddrinfo.return_value = [(0,0,0,'',(ip,443)) for ip in ('8.8.8.8',bad)]
            self.assertEqual(clips._fetch(URL,1024,lambda:True), b'')
        self.socket.assert_not_called()

    def test_redirect_oversize_truncation_and_html(self):
        self.getaddrinfo.side_effect = None
        self.getaddrinfo.return_value = [(0, 0, 0, '', ('8.8.8.8', 443))]
        self.socket.side_effect = None
        for header, data in ((b'302 Found\r\nLocation: https://example.invalid/',VIDEO),
                             (b'200 OK\r\nContent-Length: 99999999', VIDEO),
                             (b'200 OK\r\nContent-Length: 400', VIDEO),
                             (b'200 OK\r\nContent-Encoding: gzip', VIDEO),
                             (b'200 OK', b'<title>not a clip</title>')):
            with patch.object(clips.ssl, 'SSLContext') as ctor:
                tls = ctor.return_value.wrap_socket.return_value.__enter__.return_value
                tls.makefile.return_value = io.BytesIO(b'HTTP/1.1 '+header+b'\r\n\r\n'+data)
                store = clips.ClipStore()
                self.addCleanup(store.clear)
                ref = store.add('video', {'url':URL})
                self.assertIsNone(store.get(ref))
                self.assertIsNone(store.get(ref))
                self.assertEqual(tls.sendall.call_count, 1)


if __name__ == '__main__':
    unittest.main()
