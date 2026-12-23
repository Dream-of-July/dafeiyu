"""Offline regression suite for local generated tools. No service calls."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from luo import tool_runtime as tr

def wrap(expr):
    return 'def solve(text):\n    return '+expr

class Tools(unittest.TestCase):
    def test_run(self):
        self.assertEqual(tr.run(wrap('text.strip().upper()[::-1]'),' aBc '),'CBA')
        self.assertEqual(tr.run(wrap('str((int(text)**2 + 4)//2)'), '12'),'74')
        self.assertEqual(tr.run(wrap('str(round(float(text)/2,2))'),'3.21'),'1.6')
        self.assertEqual(tr.run(wrap('str(sum(range(10)))'),'abc'),'45')
        self.assertEqual(tr.run(wrap("','.join(sorted(text.split()))"),'c a b'),'a,b,c')
        self.assertEqual(tr.run(wrap("text.replace(' ', '-').lower()"),'Hi There'),'hi-there')

    def test_batch_only_once_and_isolated(self):
        src='''def solve(text):
    parts=[]
    for ch in text:
        if ch.isspace():
            continue
        if ch == "!":
            break
        if ch.isalpha() or ch.isdigit():
            parts.append(ch.lower())
    return "".join(parts)
'''
        with patch.object(subprocess,'run',wraps=subprocess.run) as spy:
            actual=tr.check(src,[dict(input=x,expected='UNRELATED_EXPECTATION') for x in ('你好， A9!', ' B ')*32])
            self.assertEqual(actual,['你好a9','b']*32)
            spy.assert_called_once()
            self.assertIn('-I',spy.call_args.args[0])
            self.assertIn('-S',spy.call_args.args[0])
            self.assertNotIn(b'UNRELATED_EXPECTATION',spy.call_args.kwargs['input'])
            expected_env = {}
            if sys.platform == 'win32' and 'SystemRoot' in os.environ:
                expected_env['SystemRoot'] = os.environ['SystemRoot']
            self.assertEqual(spy.call_args.kwargs['env'], expected_env)

    def test_loops(self):
        src='''def solve(text):
    count = 0
    while count < len(text):
        count += 1
    return str(count) if count else ""
'''
        self.assertEqual(tr.run(src,'哈'*1024),'1024')
        self.assertEqual(tr.run(src,''),'')
        self.assertEqual(tr.run('def solve(text):\n    out=""\n    for c in text:\n        out+=c\n    return out','z'*1024),'z'*1024)

    def test_restricted(self):
        invalid=['import os\n'+wrap('text'), 'def solve(text):\n    import sys\n    return text',
                 '@hidden\n'+wrap('text'),'def solve(text=unknown): return text','def solve(other): return other',
                 'def solve(text):\n    if False:\n        open("private")\n    return text']
        for expr in ('eval(text)','exec(text)','open(text)','__import__("os")','text.__class__','text.__class__.__mro__',
                     'getattr(text,"upper")','text.format()','"{}".format(text)','(lambda: text)()',
                     'f"{text:100000000}"','str(1 << 64)','solve(text)','[text]','None','1','unknown'):
            invalid.append(wrap(expr))
        for source in invalid:
            with self.subTest(src=source):
                with self.assertRaises(tr.RuntimeFault) as error:
                    tr.run(source,'SENSITIVE_TEST')
                self.assertNotIn('SENSITIVE_TEST',str(error.exception))
                self.assertRegex(str(error.exception),r'^[\u4e00-\u9fff0-9 ，。]{1,48}$')

    def test_limits(self):
        for source in (wrap('text*1000000000'),wrap("str(2**100000000)"),wrap("'%10000000000s'%text"),
                       wrap("text.replace('',text*2)"),wrap("'-'.join([text]*1024)"),wrap("str(sorted(range(100000000)))"),
                       'def solve(text):\n    while True:\n        pass\n    return text',
                       'def solve(text):\n    a=[]\n    a.append(a)\n    return text',
                       'def solve(text):\n    while True:\n        text=text+text\n    return text',
                       wrap('str(1/0)'),wrap('text[9999]'),wrap('text+"!"'),wrap('(' * 400+'text'+')' * 400)):
            with self.subTest(src=source[:80]):
                with self.assertRaises(tr.RuntimeFault):
                    tr.run(source,'x'*1024)
        for source,text in [('a'*4001,'x'),(wrap('text'),'x'*1025),(None,''),(wrap('text'),b'bytes')]:
            with self.assertRaises(tr.RuntimeFault):tr.run(source,text)
        for cases in ([dict(input='',expected='')]*65,[{}],[dict(input=1,expected='')],[dict(input='',expected=None)]):
            with self.assertRaises(tr.RuntimeFault):tr.check(wrap('text'),cases)

    def test_timeout(self):
        with patch.object(subprocess,'run',side_effect=subprocess.TimeoutExpired('sensitive',1)):
            with self.assertRaises(tr.RuntimeFault) as exc:tr.run(wrap('text'),'sensitive')
            self.assertNotIn('sensitive',str(exc.exception))

    def test_worker_rejects_request_if_process_limits_fail(self):
        output = io.BytesIO()
        with (
            patch.object(tr, '_limits', side_effect=tr.RuntimeFault('工具资源超限')),
            patch.object(sys, 'stdin') as stdin,
            patch.object(sys, 'stdout', SimpleNamespace(buffer=output)),
        ):
            tr._worker()
        stdin.buffer.read.assert_not_called()
        self.assertEqual(json.loads(output.getvalue()), '工具资源超限')

    def test_full_batch(self):
        source='def solve(text):\n    out=[]\n    for c in text:\n        out.append(c)\n    return "".join(out)'
        cases=[dict(input='开'*1024,expected='')]*64
        self.assertEqual(tr.check(source,cases),['开'*1024]*64)
        self.assertEqual(tr.check(wrap('text'),[{'input':'\x00'*1024,'expected':''}]*64),['\x00'*1024]*64)

    def test_alias_and_mutation(self):
        source="""def solve(text):
    a=list(text)
    b=a
    a+=[text]
    b.pop()
    a[0]='z'
    a.reverse()
    return ''.join(b)"""
        self.assertEqual(tr.run(source,'abc'),'cbz')
        source="""def solve(text):
    a=[]
    b=a
    for i in range(100):
        b.append(text)
    return 'oops'"""
        with self.assertRaises(tr.RuntimeFault):
            tr.run(source,'x'*1024)

if __name__=='__main__':unittest.main()
