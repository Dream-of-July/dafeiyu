import unittest,tempfile,threading,json,os
from types import SimpleNamespace as NS
from pathlib import Path
from unittest.mock import patch
from private_permissions import assert_private_file
from luo import controls

class Providers(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        home=Path(td.name)
        self.app=NS(home=home,plan=True,controls=dict(controls.DEFAULTS),mutex=threading.RLock())
        (home/'openai.secret').write_text('old')
        (home/'openai.secret').chmod(0o600)
        self.old={k:v for k,v in self.app.controls.items() if k not in controls.PROVIDERS}
        controls.emoji_library._write(home/'controls.json',json.dumps(self.old).encode())
        self.assertEqual(controls.load(home),self.app.controls)
    def save(self,keys=None,**updates):
        d=self.app.controls
        public={k:v for k,v in {**d,**updates}.items() if not k.endswith('Slot')}
        controls.save(self.app,public,controls.version(d),keys,True)
    def test_credential_isolation_and_hot_switch(self):
        self.assertRaises(LookupError,self.save,apiProvider='anthropic')
        self.save({'anthropic':'sk-ant-'+'A'*48},apiProvider='anthropic',route='api')
        self.assertEqual(controls.configured(self.app.home,self.app.controls),dict(openai=True,anthropic=True))
        self.assertNotIn('sk-',str(controls.load(self.app.home)))
        self.assertEqual(self.app.controls['apiProvider'],'anthropic')
        self.save({'openai':'sk-proj-'+'B'*48},apiProvider='openai',apiModel='o3',apiStyle='responses')
        self.assertEqual((self.app.home/'openai.secret').read_text(),'old')
        self.assertNotIn('sk-',(self.app.home/'controls.json').read_text())
        for path in self.app.home.glob('*.secret'):
            assert_private_file(self, path)
        self.save(route='subscription')
        self.assertTrue(controls.configured(self.app.home,self.app.controls)['anthropic'])
    def test_bad_key_and_slot_and_partial_save(self):
        for p in ({'anthropic':'sk-proj-'+'A'*35},{'openai':'sk-ant-'+'A'*35},{'openai':'bad'},{'other':'key'}):
            self.assertRaises(ValueError,self.save,p)
        for k,v in [('openaiSlot','a'*32),('apiProvider','bogus'),('claudeModel','claude-sk-key'),('apiModel','sk-private')]:
            self.assertRaises(ValueError,controls.save,self.app,dict(self.app.controls,**{k:v}),controls.version(self.app.controls))
        raw=controls.emoji_library._write
        def fail(path,b):
            if path.name=='controls.json':raise OSError()
            return raw(path,b)
        with patch.object(controls.emoji_library,'_write',fail):
            self.assertRaises(OSError,self.save,{'anthropic':'sk-ant-'+'A'*30},apiProvider='anthropic')
        self.assertEqual(controls.load(self.app.home),self.app.controls)
        self.assertFalse(controls.configured(self.app.home,self.app.controls)['anthropic'])

