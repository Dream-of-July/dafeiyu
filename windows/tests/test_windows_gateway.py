"""Exercise the subscription worker with a synthetic OAuth issuer and model replies."""
import base64
from contextlib import ExitStack, closing, contextmanager, redirect_stderr
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

from platforms import native
from windows import gateway, supervisor
from windows.credentials import CredentialVault


ROOT = Path(__file__).resolve().parents[2]


class ProcessContainer:
    """Run the same pipe protocol on the developer's machine without impersonating Windows."""

    def __init__(self, _name):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def sid_string(self):
        return ''

    @contextmanager
    def start(self, executable, args, *, stdio, directory, service):
        with subprocess.Popen([str(executable), *args], cwd=directory, stdin=stdio[0],
                              stdout=stdio[1], stderr=stdio[2]) as process:
            try:
                yield process.pid, lambda timeout: process.wait(timeout)
            finally:
                process.terminate()


class Listener(socket.socket):
    """A listener on a free port. macOS cannot answer whether a socket is listening."""
    def __init__(self):
        super().__init__()
        self.bind(('127.0.0.1', 0))
        self.listen()

    def getsockopt(self, level, option, *size):
        return 1 if option == socket.SO_ACCEPTCONN else super().getsockopt(level, option, *size)


class MemoryVault:
    def __init__(self):
        self.values = {}

    def get_document(self, name):
        return self.values.get(name)

    def set_document(self, name, value):
        self.values[name] = value


class Life(unittest.TestCase):
    """The real plan-worker.mjs behind the real pipes, on a port and in a process of its own."""

    TOKEN = 'https://auth.openai.com/api/accounts/oauth/token'

    def setUp(self):
        self.processes, self.payloads, self.spent, self.options = [], [], [], []
        self.delay = 0
        self.live = 'R1'
        self.vault = MemoryVault()
        self.vault.values = {'subscription-host.json': 'synthetic-host', 'subscription.json': dict(
            access_token='old', refresh_token='R1', scope='openid resource.invoke chatgpt.tokens.use.direct',
            eligible=True, sub='synthetic', client_id='synthetic', expires=int(time.time())-10)}
        test = self

        class Container(ProcessContainer):
            @contextmanager
            def start(self, executable, args, **options):
                with super().start(executable, [*test.options, *args], **options) as (pid, wait):
                    test.processes.append(pid)
                    yield pid, wait

        def listen(_port):
            listener = Listener()
            self.address = listener.getsockname()
            return listener

        for name, value in (('AppContainer', Container), ('open_workbench', listen), ('upstream', self.upstream)):
            self.enterContext(patch.object(gateway, name, value))
        self.log = self.enterContext(tempfile.TemporaryFile())
        self.notes = self.enterContext(redirect_stderr(io.StringIO()))

    def upstream(self, payload):
        self.payloads.append(payload)
        status, answer = 200, None
        if payload['url'] == self.TOKEN:
            used = parse_qs(payload['body'])['refresh_token'][0]
            self.spent.append(used)
            time.sleep(self.delay)
            if used == self.live:
                self.live = 'R2'
                answer = dict(access_token='new', refresh_token='R2', expires_in=3600,
                              scope='resource.invoke chatgpt.tokens.use.direct')
            else:
                status, answer = 400, dict(error=dict(code='refresh_token_reused'))
            answer = json.dumps(answer)
        else:
            answer = 'data: '+json.dumps({'type': 'response.completed', 'response': {
                'status': 'completed', 'output_text': '{"say":["synthetic"]}'}})+'\n\n'
        return dict(status=status, body=base64.b64encode(answer.encode()).decode('ascii'))

    def serve(self, node=None):
        node = node or Path(shutil.which('node')).resolve()
        return gateway.serve(node, ROOT, ROOT, 'fixture', self.vault, self.log, grant_read=lambda *_: None)

    def send(self, key, path='/health', content=None):
        headers = {'Host': gateway.HOST, 'Authorization': 'Bearer '+key}
        if content is not None:
            headers['Content-Type'] = 'application/json'
            content = json.dumps(content)
        with closing(HTTPConnection(*self.address, timeout=8)) as connection:
            connection.request('POST' if content else 'GET', path, content, headers)
            reply = connection.getresponse()
            return reply.status, json.loads(reply.read()) if reply.status == 200 else None

    def chat(self, key, cap=1536):
        return self.send(key, '/v1/chat/completions', dict(
            model='gpt-6.1-terra', stream=False, max_tokens=cap, response_format={'type': 'json_object'},
            messages=[{'role': 'system', 'content': ''}, {'role': 'user', 'content': 'Fixture'}]))[0]

    def eventually(self, check):
        until = time.monotonic()+15
        while not (found := check()) and time.monotonic() < until:
            time.sleep(.05)
        return found

    def test_a_refreshed_login_survives_a_failed_write(self):
        failures = [OSError('held by a scanner'), OSError('held by a scanner')]
        write = self.vault.set_document

        def refuse_twice(name, value):
            if failures:
                raise failures.pop()
            write(name, value)

        self.vault.set_document = refuse_twice
        with self.serve() as key:
            self.assertEqual([self.chat(key), self.chat(key)], [200, 200])
            self.assertEqual(self.spent, ['R1'])
            self.assertTrue(self.eventually(
                lambda: self.vault.values['subscription.json']['refresh_token'] == 'R2'))

    def test_a_slow_answer_to_the_refresh_is_kept(self):
        # The limits of the worker pass 20 times faster, so this is an answer after 16 seconds.
        self.options = ['--import', 'data:text/javascript,const real=AbortSignal.timeout;'
                                    'AbortSignal.timeout=ms=>real.call(AbortSignal,ms/20)']
        self.delay = .8
        with self.serve() as key:
            self.assertEqual([self.chat(key), self.chat(key)], [200, 200])
        self.assertEqual(self.vault.values['subscription.json']['refresh_token'], 'R2')
        self.assertEqual(self.spent, ['R1'])

    def test_a_worker_that_ends_is_replaced_and_keeps_the_newest_login(self):
        self.vault.set_document = Mock(side_effect=OSError('the disk is full'))
        with self.serve() as key:
            self.assertEqual(self.chat(key), 200)
            os.kill(self.processes[0], signal.SIGTERM)
            self.assertTrue(self.eventually(lambda: self.send(key)[0] == 502))
            self.assertTrue(self.eventually(lambda: self.send(key)[0] == 200))
            self.assertEqual(self.chat(key), 200)
        self.assertEqual((self.spent, len(self.processes)), (['R1'], 2))
        self.assertIn('正在重新启动', self.notes.getvalue())

    def test_a_login_that_cannot_be_read_does_not_stop_the_start(self):
        for error in (OSError('Windows could not unlock or protect the credential'), ValueError('damaged')):
            with self.subTest(error=error), patch.object(self.vault, 'get_document', side_effect=error), \
                    patch('windows.credentials.time.sleep'), self.serve() as key:
                self.assertFalse(self.send(key)[1]['subscription'])
                self.assertIn('重新登录', self.notes.getvalue())

    def test_a_login_file_that_is_held_for_a_moment_is_read(self):
        answers = [OSError('held by a scanner'), self.vault.values['subscription.json'], 'synthetic-host']
        with patch.object(self.vault, 'get_document', side_effect=answers), self.serve() as key:
            self.assertTrue(self.send(key)[1]['subscription'])
        self.assertEqual(self.notes.getvalue(), '')

    def test_a_worker_that_cannot_start_is_reported_at_once(self):
        started = time.monotonic()
        with self.assertRaisesRegex(OSError, '订阅网关未能启动（0x0000000'), self.serve(Path(sys.executable)):
            pass
        self.assertLess(time.monotonic()-started, 8)

    def test_a_worker_that_ends_before_it_reads_is_reported_with_its_code(self):
        start = ProcessContainer.start

        @contextmanager
        def ended(*args, **options):
            with start(*args, **options) as (pid, wait):
                wait(5)
                yield pid, wait

        with patch.object(ProcessContainer, 'start', ended), \
                self.assertRaisesRegex(OSError, '订阅网关未能启动（0x0000000'), self.serve(Path(sys.executable)):
            pass

    def hurry(self, factor):
        """Let the limit for a start pass faster."""
        return patch.object(gateway, 'time', Mock(monotonic=lambda: time.monotonic()*factor))

    def test_a_slow_first_start_is_waited_for(self):
        self.options = ['--import', 'data:text/javascript,await new Promise(done=>setTimeout(done,1100))']
        with self.hurry(8), self.serve() as key:
            self.assertEqual(self.send(key)[0], 200)

    def test_a_worker_that_never_reads_is_given_up_in_time(self):
        self.vault.values['subscription.json']['id_token'] = 'x'*100000  # More than a pipe holds
        self.options = ['-c', 'import time; time.sleep(15)']
        with self.hurry(20), self.assertRaisesRegex(OSError, '等待就绪超时'), self.serve(Path(sys.executable)):
            pass

    def test_a_restart_in_progress_does_not_hold_back_the_end(self):
        with self.serve():
            self.options = ['--import', 'data:text/javascript,await new Promise(done=>setTimeout(done,20000))']
            os.kill(self.processes[0], signal.SIGTERM)
            self.assertTrue(self.eventually(lambda: len(self.processes) == 2))
            started = time.monotonic()
        self.assertLess(time.monotonic()-started, 5)

    def test_only_long_calls_get_the_long_limits(self):
        with self.serve() as key:
            self.assertEqual([self.chat(key), self.chat(key, 8000)], [200, 200])
        self.assertEqual([payload['long'] for payload in self.payloads if payload['url'] != self.TOKEN],
                         [False, True])
        body = json.dumps(dict(max_tokens=8000)).encode()
        self.assertEqual(gateway._patience('/v1/chat/completions', body), 180)
        for path, body, seconds in (('/v1/chat/completions', b'{"max_tokens":1536}', 47),
                                    ('/v1/chat/completions', b'[]', 47), ('/health', b'', 47),
                                    ('/auth/callback?code=synthetic', b'', 50)):
            self.assertEqual(gateway._patience(path, body), seconds)


class Upstream(unittest.TestCase):
    """The provider client against a local server, with a clock that the test moves."""

    def setUp(self):
        test = self
        self.requests, self.answer, self.now = [], b'{}', 1000

        class Provider(BaseHTTPRequestHandler):
            def do_POST(self):
                test.requests.append(self.rfile.read(int(self.headers['Content-Length'])))
                self.send_response(200)
                self.send_header('Content-Length', str(len(test.answer)))
                self.end_headers()
                self.wfile.write(test.answer)

            def log_message(self, *_):
                pass

        server = self.enterContext(ThreadingHTTPServer(('127.0.0.1', 0), Provider))
        server.handle_error = lambda *_: None  # An oversized answer is cut off.
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.address = server.server_address
        self.enterContext(patch.object(gateway, 'HTTPSConnection', HTTPConnection))
        self.enterContext(patch.object(gateway, 'time', Mock(monotonic=lambda: self.now)))

    def send(self, host, path, *, connecting, **options):
        def dial(*_):
            self.now += connecting
            return socket.create_connection(self.address, 3)

        with patch.object(gateway, '_connect', dial):
            reply = gateway.upstream(dict(url='https://'+host+path, method='POST', body='synthetic', **options))
        return base64.b64decode(reply['body'])

    def login(self, connecting):
        return self.send('auth.openai.com', '/api/accounts/oauth/token', connecting=connecting,
                         headers={'content-type': 'application/x-www-form-urlencoded'})

    def model(self, connecting, **options):
        return self.send('api.openai.com', '/v1/responses', connecting=connecting,
                         headers={'content-type': 'application/json', 'Authorization': 'Bearer synthetic'},
                         **options)

    def test_a_login_token_is_only_spent_while_its_answer_can_still_arrive(self):
        self.assertEqual(self.login(connecting=20), b'{}')
        self.assertEqual(len(self.requests), 1)
        with self.assertRaises(TimeoutError):
            self.login(connecting=26)
        self.assertEqual(len(self.requests), 1)

    def test_a_member_card_may_take_longer_and_be_larger_than_a_reply(self):
        self.answer = bytes(3*1024*1024)
        self.assertEqual(self.model(connecting=100, long=True), self.answer)
        for wrong in (dict(connecting=1), dict(connecting=1, long='yes')):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                self.model(**wrong)
        self.answer = b'{}'
        self.assertEqual(self.model(connecting=30), b'{}')
        with self.assertRaises(TimeoutError):
            self.model(connecting=41)
        self.answer = bytes(8*1024*1024+1)
        with self.assertRaises(ValueError):
            self.model(connecting=1, long=True)


class Gateway(unittest.TestCase):
    def test_login_callback_persists_and_runs_a_subscription_turn(self):
        node = Path(shutil.which('node')).resolve()
        with tempfile.TemporaryDirectory(prefix='subscription-') as temporary, ExitStack() as stack:
            base = Path(temporary).absolute()
            release = base / 'release'
            for filename in ('web/plan.mjs', 'web/profile_gateway.mjs', 'web/plan_socket.mjs',
                             'windows/plan-worker.mjs'):
                file = release / filename
                file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / filename, file)
            if sys.platform == 'win32':
                runtime = release / 'node.exe'
                shutil.copyfile(node, runtime)
                records = base / 'records'
                native.private_mkdir(records)
                vault = CredentialVault(records)
                grant = supervisor.grant_read
            else:
                runtime = node
                vault = MemoryVault()
                grant = lambda *_: None
                stack.enter_context(patch.object(gateway, 'AppContainer', ProcessContainer))
                stack.enter_context(patch.object(gateway, 'open_workbench',
                                                 lambda port: socket.create_server(('127.0.0.1', port))))
            log = stack.enter_context(tempfile.TemporaryFile())
            response = {}
            seen, unsent = [], []
            body = dict(model='gpt-6.1-terra',stream=False,max_tokens=1536,response_format={'type':'json_object'},
                        messages=[{'role':'system','content':'Synthetic only'},{'role':'user','content':'Fixture'}])

            def upstream(payload):
                url = payload['url']
                seen.append(url)
                data = json.dumps(response[url]).encode('utf-8')
                if url.endswith('/responses'):
                    data = b'data: '+data+b'\n\n'
                return dict(status=200, body=base64.b64encode(data).decode('ascii'))

            stack.enter_context(patch.object(gateway, 'upstream', upstream))

            def send(path, *, key=None, post=False, content=None):
                headers = {'Authorization':'Bearer '+key} if key else {}
                if content is not None:
                    headers['Content-Type'] = 'application/json'
                    content = json.dumps(content)
                with closing(HTTPConnection('127.0.0.1', gateway.PORT, timeout=8)) as connection:
                    connection.request('POST' if post else 'GET', path, content, headers)
                    reply = connection.getresponse()
                    unsent.append(reply.getheader('X-Not-Sent'))
                    return reply.status, reply.getheader('Location'), reply.read()

            @contextmanager
            def start():
                try:
                    with gateway.serve(runtime, release, release, 'fixture-subscription', vault, log, grant_read=grant) as key:
                        yield key
                except OSError as error:
                    log.seek(0)
                    self.fail(f'{error}\n{log.read(4096).decode("utf-8", "replace")}')

            with start() as key:
                self.assertEqual(send('/health')[0], 403)
                self.assertEqual(send('/auth/callback?state=invalid')[0], 400)
                self.assertEqual(send('/v1/chat/completions',key=key,post=True,content=body)[0], 503)
                self.assertEqual(unsent.pop(), '1')
                self.assertFalse(seen)
                status, _, page = send('/authorize', key=key, post=True)
                self.assertEqual(status, 200)
                authorization = urlsplit(json.loads(page)['url'])
                self.assertEqual(authorization.netloc, 'auth.openai.com')
                query = parse_qs(authorization.query)
                self.assertEqual(query['redirect_uri'], ['http://127.0.0.1:18766/auth/callback'])
                fixture = subprocess.run([str(node), '-e', """
                  const {generateKeyPairSync,sign}=require('node:crypto');
                  const {privateKey,publicKey}=generateKeyPairSync('rsa',{modulusLength:2048});
                  const encode=x=>Buffer.from(JSON.stringify(x)).toString('base64url');
                  const claims={iss:'https://auth.openai.com',sub:'synthetic-account',
                    aud:'synthetic-client',nonce:process.argv[1],exp:Math.floor(Date.now()/1000)+600};
                  const input=encode({alg:'RS256',kid:'fixture'})+'.'+encode(claims);
                  console.log(JSON.stringify({token:input+'.'+sign('RSA-SHA256',Buffer.from(input),privateKey).toString('base64url'),
                    key:{...publicKey.export({format:'jwk'}),kid:'fixture'}}));
                """, '--', query['nonce'][0]], capture_output=True, check=True, timeout=20)
                token = json.loads(fixture.stdout)
                response.update({
                    'https://auth.openai.com/api/accounts/oauth/token': {
                        'id_token': token['token'], 'access_token': 'synthetic-model-access',
                        'refresh_token': 'synthetic-refresh', 'expires_in': 3600,
                        'scope': 'resource.invoke chatgpt.tokens.use.direct',
                    },
                    'https://auth.openai.com/.well-known/jwks.json': {'keys':[token['key']]},
                    'https://api.openai.com/v1/models': {'models':[{'slug':'gpt-6.1-terra','visibility':'list'}]},
                    'https://api.openai.com/v1/responses': {'type':'response.completed','response':{
                        'status':'completed','output_text':'{"say":["synthetic answer"]}'}},
                })
                callback = '/auth/callback?'+urlencode(dict(state=query['state'][0], code='synthetic-code',
                                                            client_id='synthetic-client'))
                self.assertEqual(send(callback)[:2], (303,'http://127.0.0.1:8000/subscription-return'))
                self.assertEqual(send(callback)[0], 400)  # The successful state cannot be reused.
                self.assertEqual(vault.get_document('subscription.json')['refresh_token'],'synthetic-refresh')
                if sys.platform == 'win32':
                    self.assertNotIn(b'synthetic-refresh',(records / 'subscription.json.dpapi').read_bytes())

            with start() as key:
                self.assertTrue(json.loads(send('/health',key=key)[2])['subscription'])
                code, _, content = send('/v1/chat/completions',key=key,post=True,content=body)
                self.assertEqual((code,unsent.pop()),(200,None),content)
                self.assertIn('synthetic answer', json.loads(content)['choices'][0]['message']['content'])

    def test_two_chat_calls_leave_room_for_a_long_call_the_model_list_and_a_login(self):
        together, finished, kinds = gateway.threading.Barrier(5), gateway.threading.Semaphore(0), []

        def upstream(_payload):
            try:
                together.wait(5)  # breaks unless all five are under way
            except gateway.threading.BrokenBarrierError:
                raise OSError from None
            return dict(status=200, body='')

        with tempfile.TemporaryFile() as source, patch.object(gateway, 'upstream', upstream):
            for number in range(1, 6):
                source.write(json.dumps(dict(kind='request', id=number, op='fetch', payload={})).encode() + b'\n')
            source.seek(0)
            pipe = gateway.Pipe(source, None, *({},) * (gateway.Pipe.__init__.__code__.co_argcount - 3))
            pipe.send = lambda reply: (kinds.append(reply['kind']), finished.release())
            pipe.read()
            self.assertTrue(all(finished.acquire(timeout=6) for _ in range(5)))
        self.assertEqual(kinds, ['reply'] * 5)

    def test_rejects_non_provider_https_and_other_auth_paths_before_opening_a_socket(self):
        for url in ('https://127.0.0.1/internal','https://auth.openai.com/admin',
                    'https://api.openai.com:443/v1/models','https://api.openai.com/v1/models?secret=fixture'):
            with self.subTest(url=url), patch.object(gateway,'_connect',side_effect=AssertionError):
                with self.assertRaises((KeyError,ValueError)):
                    gateway.upstream(dict(url=url,method='GET',headers={},body=''))
