"""Kimi 2.9 rejects --plan -p. Exercise the read-only profile and stream."""
import json
from pathlib import Path
import sys
from unittest import TestCase,mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import worker


class KimiReview(TestCase):
    def command(self,sid="",mode="isolated_plan"):
        with mock.patch.object(worker.ar,"find_bin",return_value="kimi"):
            return worker.build_command("kimi","测试",sid,Path("."),"test-model","","",Path("unused"),agy_mode=mode)

    def test_readonly(self):
        cmd,err=self.command()
        self.assertFalse(err)
        self.assertFalse(set(cmd)&{"--auto","-y","--yolo","--plan","-S"})
        self.assertEqual(cmd[-2:],["-p","测试"])
        self.assertEqual(cmd[cmd.index("--output-format")+1],"stream-json")
        profile=Path(cmd[cmd.index("--agent-file")+1]).read_text()
        self.assertIn("tools: [Read, Glob, Grep]",profile)
        self.assertIn("disallowedTools: [Bash, Edit, Write",profile)
        self.assertEqual(self.command("existing","execute")[0],["kimi","--output-format","stream-json","-m","test-model","-S","existing","-p","测试"])
        self.assertEqual(self.command("existing")[0],[])
        with mock.patch.object(Path,'is_file',return_value=False):
            self.assertEqual(self.command()[0],[])

    def test_stream(self):
        s=worker.KimiStream()
        sid="session_00000000-0000-4000-8000-000000000002"
        for event in (dict(role='meta',type='system.version',version="2.9.0"),
                      dict(role="assistant",content="checking",tool_calls=[{}]),
                      dict(role="tool",content="X"*300000,session_id="wrong",type="session.resume_hint"),
                      dict(role="assistant",content="核对完成"),
                      dict(role="meta",type="session.resume_hint",session_id=sid)):
            s.feed(json.dumps(event))
        self.assertEqual(s.result(0),(True,sid,"核对完成",""))
        self.assertFalse(s.result(1)[0])
        s.feed(json.dumps(dict(role='meta',type='session.resume_hint',session_id=sid[:-1]+"3")))
        self.assertFalse(s.result(0)[0])

    def test_no_final(self):
        for line in ('{}','[]','raw','{"role":"assistant","tool_calls":[{}],"content":"前言"}',
                     '{"role":"tool","content":"raw"}','{"role":"assistant","thinking":"private"}'):
            s=worker.KimiStream()
            s.feed(line)
            self.assertFalse(s.result(0)[0])
