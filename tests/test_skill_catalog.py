"""Offline discovery, routing, and invocation. No CLI, keys or personal data required."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import skill_catalog as skills, turns, inflight, transcript


class Catalog(TestCase):
    def setUp(self):
        home=TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home=Path(home.name).resolve()
        self.root=self.home/"project"
        self.sub=self.root/"src"
        self.sub.mkdir(parents=True)
        (self.root/".git").mkdir()
        for patch in (mock.patch.dict(os.environ,HOME=str(self.home),KIMI_CODE_HOME=str(self.home/".kimi-code"),
                                      DSH_AGENTS_HOME=str(self.home/".agents")),
                      mock.patch.object(skills.ar,"CODEX_HOME",self.home/".codex"),
                      mock.patch.object(skills.ar,"DSH_HOME",self.home/".dsh")):
            patch.start()
            self.addCleanup(patch.stop)

    def make(self,base,name="probe",flags="",flat=False):
        file=base/(name+".md" if flat else name+"/SKILL.md")
        file.parent.mkdir(parents=True,exist_ok=True)
        file.write_text("---\nname: "+name+"\ndescription: >-\n  Read this\n  example\n"+flags+"\n---\nSECRET BODY")
        return file

    def find(self,eng):
        return {i["name"]:i for i in skills.catalog(eng,self.sub)["items"]}

    def test_roots_precedence_and_no_body_or_path(self):
        self.make(self.home/".agents/skills")
        self.make(self.root/".agents/skills")
        self.make(self.sub/".agents/skills","subdir")
        for eng in skills.PREFIX:
            items=self.find(eng)
            self.assertEqual(items["probe"]["scope"],"项目")
            self.assertEqual(items["probe"]["description"],"Read this example")
            self.assertEqual("subdir" in items,eng in ("codex","agy"))
            self.assertNotIn("SECRET",json.dumps(items))
            self.assertNotIn(str(self.home),json.dumps(items))

    def test_private_directories_and_flat_deepseek(self):
        for eng,path in dict(codex=".codex",kimi=".kimi-code",deepseek=".dsh",agy=".gemini/config").items():
            self.make(self.home/path/"skills",eng)
        self.make(self.root/".dsh/skills","flat",flat=True)
        for eng in skills.PREFIX:
            self.assertEqual(set(self.find(eng))&set(skills.PREFIX),{eng})
            self.assertEqual("flat" in self.find(eng),eng=="deepseek")

    def test_approved_and_disabled_plugin_directories(self):
        config=self.home/".gemini/config"
        for key in ("on","off","default-off"):
            folder=config/"plugins"/key
            self.make(folder/"skills",key)
            (folder/"plugin.json").write_text(json.dumps({"disabled":key=="default-off"}))
        (config/"config.json").write_text(json.dumps({"plugins":{"off":{"enabled":False}}}))
        self.assertEqual(set(self.find("agy")),{"on"})
        self.assertFalse(self.find("codex"))

    def test_disabled_and_unsafe_entries(self):
        base=self.root/".agents/skills"
        for name,flags in [("no","user-invocable: false"),("bad name",""),("stop","disable-slash-command: true")]:
            self.make(base,name,flags)
        (base/"outside").symlink_to(self.make(self.home/"outside").parent)
        (base/"pipe").mkdir()
        os.mkfifo(base/"pipe/SKILL.md")
        self.assertFalse(self.find("agy"))
        self.assertIn("stop",self.find("codex"))
        for key in (".codex",".kimi-code"):
            p=self.home/key
            p.mkdir()
            (p/"config.toml").write_text('[[skills.config]]\nname="stop"\nenabled = false\n')
        self.assertNotIn("stop",self.find("codex"))
        self.assertNotIn("stop",self.find("kimi"))

    def test_native_prefix_and_stale_selection(self):
        file=self.make(self.root/".agents/skills")
        for eng,prefix in dict(codex="$",agy="/",kimi="/skill:",deepseek="/").items():
            pick=dict(engine=eng,name="probe",seat=0,id=self.find(eng)["probe"]["id"])
            self.assertEqual(skills.invoke(eng,pick,"hello",self.sub),prefix+"probe hello")
            self.assertEqual(skills.invoke(eng,pick,"",self.sub),prefix+"probe")
            with self.assertRaises(ValueError):skills.verify([pick],self.home)
        file.write_text("---\nname: probe\ndescription: replaced\n---\n")
        with self.assertRaises(ValueError):skills.invoke(eng,pick,"hello",self.sub)

    def test_queue_edit_cannot_retarget_or_duplicate(self):
        pick=dict(seat=2,engine="kimi",name="probe",id="0"*64)
        packet=dict(engine="codex",prompt="@Kimi A @Kimi[新建]【技能 probe】 B",invited=["kimi","kimi"],skills=[pick])
        check=lambda **kw:turns.validate_prompt("app_mention_send",{**packet,**kw})
        check()
        for patch in [dict(skills=[pick,pick]),dict(skills=[dict(pick,engine="agy")]),
                      dict(prompt="@Kimi【技能 probe】 A @Kimi B"),dict(prompt="@Kimi A @Kimi B"),
                      dict(skills=[dict(pick,seat=0)]),dict(skills=[dict(pick,name="../x")])]:
            with self.assertRaises(ValueError):check(**patch)

    def test_prefixed_shared_turn_is_private_in_transcript(self):
        for prefix in ("$probe ","/probe ","/skill:probe "):
            text=prefix+"【Poly Hub 共享资料】〔协作 0123456789abcdef〕private\n\n【本轮用户指令】\n执行"
            self.assertEqual(inflight.TAG.match(text)[1],"0123456789abcdef")
            self.assertEqual(transcript.clean(text),prefix+"执行")
