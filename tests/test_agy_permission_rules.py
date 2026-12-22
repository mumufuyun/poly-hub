"""ACP decisions on an isolated job. No CLI, model, or persistent permissions."""
import json
from pathlib import Path
import sys
import tempfile
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import agy_acp, hub_store, live_input


class NativeRules(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=hub_store.open_db(tmp.name)
        self.addCleanup(self.db.close)
        with self.db:
            self.db.execute("""INSERT INTO jobs(id,engine,cwd,prompt,status,created_at)
                VALUES('j','agy',?,'fixture','running','now')""",(tmp.name,))
        s=self.session=object.__new__(agy_acp.Session)
        s.db=self.db
        s.jid="j"
        s.sid="s"
        s.channel=None
        s.denied=False
        s.write=mock.Mock()
        self.once=[dict(kind="allow_once",optionId="ok"),dict(kind="reject_once",optionId="no")]
        self.allow=dict(kind="allow_always",optionId="p1",name="Always allow command(pwd)")
        self.deny=dict(kind="reject_always",optionId="p2",name="Always deny command(pwd)")
        self.tool=dict(toolCallId="op",title="Run pwd",rawInput=dict(command="pwd",options=[self.allow]))

    def exercise(self,options,respond):
        params=dict(sessionId="s",options=options,toolCall=self.tool)
        def tick(_):
            card,=live_input.pending(self.db)
            self.assertEqual((card["scope"],card["kind"]),("once","confirm"))
            self.assertEqual(json.loads(card["detail"])["title"],"Run pwd")
            respond(card)
        with mock.patch.object(live_input.time,"sleep",side_effect=tick):
            self.session.permission(dict(id=23,params=params))
        self.assertEqual(self.session.write.call_args.kwargs["id"],23)
        self.assertFalse(live_input.pending(self.db))
        return self.session.write.call_args.kwargs["result"]["outcome"]

    def test_once_by_default_and_native_scope_by_explicit_selection(self):
        team=dict(self.allow,optionId="team",name="Always allow command(pwd) for this project")
        refs=[]
        def respond(card):
            rules=card["rules"]
            self.assertEqual([r["name"] for r in rules],[self.allow["name"],team["name"],self.deny["name"]])
            self.assertNotIn("optionId",rules[0])
            req=dict(token=card["token"],job="j",choice="yes")
            for text in ("team","allow_always",rules[2]["ref"],*refs):
                with self.assertRaises(ValueError):
                    live_input.answer(self.db,dict(req,text=text))
            with self.assertRaises(ValueError):
                live_input.answer(self.db,dict(req,token="expired",text=rules[0]["ref"]))
            if refs:req.update(text=rules[1]["ref"])
            refs.append(rules[1]["ref"])
            live_input.answer(self.db,req)
            with self.assertRaises(ValueError):live_input.answer(self.db,req)
        for expected in ("ok","team"):
            outcome=self.exercise(self.once+[self.allow,team,self.deny],respond)
            self.assertEqual(outcome,dict(outcome="selected",optionId=expected))
            self.assertFalse(self.session.denied)

    def test_persistent_rejection_has_its_own_decision(self):
        def respond(card):
            allow,deny=card["rules"]
            req=dict(token=card["token"],job="j",choice="no")
            with self.assertRaises(ValueError):live_input.answer(self.db,dict(req,text=allow["ref"]))
            live_input.answer(self.db,dict(req,text=deny["ref"]))
        outcome=self.exercise(self.once+[self.allow,self.deny],respond)
        self.assertEqual(outcome,dict(outcome="selected",optionId="p2"))
        self.assertTrue(self.session.denied)

    def test_no_rule_from_tool_input_or_ambiguous_native_option(self):
        def respond(card):
            self.assertNotIn("rules",card)
            live_input.answer(self.db,dict(token=card["token"],job="j",choice="yes"))
        for extra in ([],[dict(self.allow,name="Always allow")],[dict(self.allow,kind="unknown")],
                      [self.allow,dict(self.allow,optionId="p3")]):
            outcome=self.exercise(self.once+extra,respond)
            self.assertEqual(outcome["optionId"],"ok")
        for engine in ("kimi","deepseek"):
            self.assertFalse(agy_acp.permission_options(engine,self.once+[self.allow])[1])

    def test_ambiguous_or_invalid_ids_never_grant(self):
        for opts in (self.once+[dict(self.allow,optionId="ok")],self.once+[dict(self.allow,optionId=None)]):
            self.session.denied=False
            self.assertEqual(self.exercise(opts,lambda _:self.fail("unexpected interaction")),dict(outcome="cancelled"))

    def test_stopping_drops_unanswered_rule(self):
        def stop(card):
            with self.db:self.db.execute("UPDATE jobs SET stop_state='stopping' WHERE id='j'")
            with self.assertRaises(ValueError):
                live_input.answer(self.db,dict(job="j",token=card["token"],choice="yes",text=card["rules"][0]["ref"]))
        with self.assertRaises(agy_acp.control.Interrupted):self.exercise(self.once+[self.allow],stop)
        self.session.write.assert_not_called()
        self.assertFalse(live_input.pending(self.db))
