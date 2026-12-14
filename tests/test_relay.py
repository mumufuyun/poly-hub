"""The transfer strip uses exact session and attempt identities, without rewriting older runs."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import bridge, hub_store as hs, relay, workflow


class RelayPaths(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name).resolve()
        self.db=hs.open_db(tmp.name)
        self.addCleanup(self.db.close)
        self.seq=0

    def put(self, tid, src, dest, *, parent="", origin="", legacy="", state="done"):
        self.seq+=1
        ts=f"2026-12-13T11:{self.seq:02}:01+08:00"
        eng,_,sid=dest.partition(":")
        job="job-"+tid
        log=self.home/"logs"/(job+".log")
        if legacy:
            log.write_text(legacy)
        self.db.execute("""INSERT INTO tasks(id,title,engine,project_id,status,job_id,session_id,created_at,
            updated_at,handoff_from_job,handoff_from_session,parent_task_id,prompt)
            VALUES(?,?,?,'unassigned',?,?,?,?,?,?,?,?,'sensitive request')""",
            (tid,"同名任务",eng,state,job,sid,ts,ts,origin,src,parent))
        self.db.execute("""INSERT INTO jobs(id,task_id,engine,cwd,prompt,status,resolved_session_id,created_at,
              finished_at,log_path,output) VALUES(?,?,?,'','private context',?,?,?,?,?,'private output')""",
              (job,tid,eng,state,sid,ts,ts,str(log)))
        self.db.commit()

    def paths(self,key):
        engine,sid=key.split(":",1)
        return bridge.session_routes(self.db,engine,sid,[sid])["relay_routes"]

    def chains(self,key):
        return [[n["key"] for n in path["relay"]] for path in self.paths(key)]

    def test_legacy_header_missing_sid_and_back_navigation(self):
        sid="abcdef01-0000-ffff-1234-111122223333"
        self.put("one","agy:desktop","codex:",legacy="OpenAI Codex v0.177.0\n--------\nmodel: local\nsession id: "+sid+"\n--------\nuser\nnot visible")
        keys=["agy:desktop","codex:"+sid,"agy:install"]
        self.put("two",keys[1],keys[2],state="done")
        self.db.execute("PRAGMA query_only=ON")
        for key in keys:
            self.assertEqual(self.chains(key),[keys])
            path=self.paths(key)[0]
            self.assertEqual([n["status"] for n in path["relay"]],["source","done","done"])
            for text in ["private","sensitive","not visible"]:
                self.assertNotIn(text,str(path))
        self.assertEqual(self.db.execute("SELECT resolved_session_id FROM jobs WHERE task_id='one'").fetchone()[0],"")

    def test_no_log_body_or_mismatched_log_file_links(self):
        fake="session id: abcdef01-0000-ffff-1234-111122223333"
        self.put("a","agy:one","codex:",legacy="OpenAI Codex v1.2.3\n--------\nuser\n"+fake)
        self.assertEqual(self.chains("agy:one"),[["agy:one",""]])
        self.put("b","agy:two","codex:",legacy="OpenAI Codex v1.2.3\n--------\n"+fake)
        self.db.execute("UPDATE jobs SET log_path=(SELECT log_path FROM jobs WHERE id='job-b') WHERE id='job-a'")
        self.assertEqual(self.chains("agy:one"),[["agy:one",""]])

    def test_parallel_branches_remain_separate_from_siblings(self):
        self.put("a","agy:a","codex:b")
        self.put("b","codex:b","agy:c")
        self.put("c","codex:b","kimi:d",parent="a",origin="job-a",state="waiting")
        a=["agy:a","codex:b","agy:c"]
        b=["agy:a","codex:b","kimi:d"]
        self.assertEqual(self.chains("agy:a"),[b,a])
        self.assertEqual(self.chains("codex:b"),[b,a])
        self.assertEqual(self.chains("kimi:d"),[b])
        self.assertEqual(self.chains("agy:c"),[a])
        self.assertEqual(self.chains("agy:b"),[])
        self.assertEqual(self.chains("codex:bb"),[])

    def test_ambiguous_input_requires_explicit_parent(self):
        self.put("a","agy:a","codex:shared")
        self.put("b","kimi:b","codex:shared")
        self.put("c","codex:shared","agy:c")
        self.put("d","codex:shared","agy:d",parent="b",origin="job-b")
        self.assertEqual(self.chains("agy:c"),[["codex:shared","agy:c"]])
        self.assertEqual(self.chains("agy:d"),[["kimi:b","codex:shared","agy:d"]])

    def test_old_attempt_does_not_lead_to_new_attempt(self):
        self.put("a","agy:a","codex:new")
        self.put("b","codex:old","agy:c",parent="a",origin="old-job")
        self.assertEqual(self.chains("agy:c"),[["codex:old","agy:c"]])
        self.assertEqual(self.chains("agy:a"),[["agy:a","codex:new"]])
        paths=relay.routes(self.db,workflow.ENGINES,job_id="old-job")
        self.assertEqual([p["id"] for p in paths],["b"])

    def test_missing_target_and_hidden_session_never_get_buttons(self):
        self.put("a","agy:master","kimi:",state="running")
        self.put("b","agy:master","codex:hidden")
        self.db.execute("INSERT INTO session_overrides(session_key,project_id,hidden,updated_at) VALUES('codex:hidden','unassigned',1,'')")
        self.assertEqual(self.chains("agy:master"),[["agy:master",""],["agy:master",""]])

    def test_cycle_and_depth_bounds(self):
        for i in range(15):
            self.put(str(i),"agy:"+str(i),"agy:"+str(i+1),parent=str(i-1) if i else "14")
        for path in self.paths("agy:0"):
            self.assertLessEqual(len(path["relay"]),13)
            self.assertEqual(len({n["key"] for n in path["relay"]}),len(path["relay"]))
        self.assertEqual(len(self.paths("agy:0")),1)
