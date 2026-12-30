import json
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from langgraph.checkpoint.sqlite import SqliteSaver

from agent import build
from policy import Index, sample
from server import create_app

PLAN = "2026-09-30 北京 专员 3天 预算"
SINGLE = "2026-09-30 北京 专员 住宿"

spec = importlib.util.spec_from_file_location(
    "expense_check", Path(__file__).parent / "skills/travel-expense-check/scripts/check.py")
expense_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(expense_check)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        context = TestClient(create_app(self.tmp.name, {}))
        self.client = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def ask(self, text, **more):
        res = self.client.post("/api/chat", json={"question":text, **more})
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def test_sample_and_home(self):
        self.assertTrue(self.client.get("/api/health").json()["sample"])
        self.assertIn("行程簿",self.client.get("/").text)

    def test_skill_combines_receipts_before_applying_daily_limit(self):
        def call(path, body=None):
            if body is None:
                return self.client.get(path).json()
            self.assertEqual(body, {"question": "2026-10-01 北京 专员 住宿"})
            return self.client.post(path, json=body).json()

        out = expense_check.check("2026-10-01", "北京", "专员", "住宿", ["195.80", "200"], call)
        self.assertEqual((out["total"], out["limit"], out["over"]), ("395.80", 370, "25.80"))
        self.assertEqual(out["citation"], "2026-10-01/p1@0")

    def test_skill_rejects_bad_amounts_and_model_mode(self):
        def call(path):
            self.assertEqual(path, "/api/health")
            return {"sample": True, "configured": {"router": True}}

        for amounts in [[], ["-2"], ["NaN"], ["1.001"], ["100"]]:
            with self.subTest(amounts=amounts), self.assertRaises(ValueError):
                expense_check.check("2026-10-01", "北京", "专员", "住宿", amounts, call)

    def test_across_versions(self):
        trip = self.ask(PLAN)["trip"]
        self.assertEqual([r["amount"] for r in trip["lines"]],[350,105,370,125,125])
        self.assertEqual([o["total"] for o in trip["options"]],[1075,931])
        self.assertEqual(trip, self.ask("2026-09-30 至 2026-10-02 北京 专员 预算")["trip"])

    def test_single_day(self):
        trip = self.ask("2026-09-30 北京 专员 1天 预算")["trip"]
        self.assertEqual(len(trip["options"]), 1)
        self.assertEqual(trip["options"][0]["total"], 105)

    def test_bad_ranges(self):
        for q in [PLAN.replace("3天",x) for x in ["0天","32天","-1天","1.5天","3天2天"]] + [
                PLAN.replace("2026","2025"), PLAN.replace("北京","北京上海"),"2026-02-30 北京 专员 预算"]:
            res = self.ask(q)
            self.assertFalse(res["verified"], q)
            self.assertEqual(res["trip"],{})

    def test_fail_closed_on_missing_day(self):
        index = Index([c for c in sample() if c.ref!="2026-10-01/p2@0"])
        with SqliteSaver.from_conn_string(":memory:") as saver:
            res = build(index,saver).invoke({"question":PLAN},{"configurable":{"thread_id":"test"}})
        self.assertFalse(res["verified"])
        self.assertIn("缺少交通标准",res["answer"])

    def test_threads(self):
        a = self.ask(SINGLE)
        self.assertFalse(self.ask("那交通呢？")["verified"])
        b = self.ask("那交通呢？",thread_id=a["thread_id"])
        self.assertEqual(b["evidence"]["amount"],105)
        p = self.ask(PLAN,thread_id=b["thread_id"])
        self.assertFalse(p["evidence"])
        self.assertEqual(self.ask("那交通呢？",thread_id=p["thread_id"])["evidence"]["amount"],105)
        self.assertFalse(self.ask("/reset",thread_id=p["thread_id"])["trip"])

    def test_revise_trip_across_versions(self):
        first = self.ask(PLAN)
        thread = first["thread_id"]
        # One night at the old rate, two travel days on different policies.
        second = self.ask("那改成 2 天呢？", thread_id=thread)
        self.assertEqual(second["trip"]["options"][0]["total"], 350 + 105 + 125)
        self.assertEqual([x["citation"] for x in second["trip"]["lines"]],
                         ["2026-01-01/p1@0", "2026-01-01/p2@0", "2026-10-01/p2@0"])
        for question, expected in [
            ("那郑州呢？", 370 + 125 + 145),
            ("换成经理", 380 + 135 + 155),
            ("改成 2026-10-01", 400 + 155 + 155),
        ]:
            with self.subTest(question=question):
                updated = self.ask(question, thread_id=thread)
                self.assertEqual(updated["trip"]["options"][0]["total"], expected)
                self.assertIn(f"合计上限 {expected} 元", updated["answer"])
        daily = self.ask("那交通呢？", thread_id=thread)
        self.assertEqual(daily["trip"], {})
        self.assertEqual(daily["evidence"]["amount"], 155)
        self.assertFalse(self.ask("改成 3 天", thread_id=thread)["verified"])

    def test_trip_edit_does_not_cross_sessions_or_reset(self):
        thread = self.ask(PLAN)["thread_id"]
        self.assertFalse(self.ask("那改成 2 天呢？")["verified"])
        self.ask("/reset", thread_id=thread)
        self.assertFalse(self.ask("那改成 2 天呢？", thread_id=thread)["verified"])

    def test_invalid_edits_do_not_show_old_budget(self):
        for question in ("改成 0 天", "换成32天", "那上海呢？", "改成2026-02-30", "改成郑州 2 天"):
            with self.subTest(question=question):
                thread = self.ask(PLAN)["thread_id"]
                result = self.ask(question, thread_id=thread)
                self.assertFalse(result["verified"])
                self.assertEqual(result["trip"], {})
                self.assertNotIn("1075", result["answer"])

    def test_explicit_edit_uses_local_rules(self):
        with SqliteSaver.from_conn_string(":memory:") as saver:
            flow = build(Index(sample()), saver, router_model="mock")
            settings = {"configurable": {"thread_id": "edit"}}
            with patch("agent.select_tool", return_value="plan_trip") as select:
                flow.invoke({"question": PLAN}, settings)
                result = flow.invoke({"question": "改成1天"}, settings)
            select.assert_called_once_with(PLAN, "mock")
            self.assertEqual(result["trip"]["options"][0]["total"], 105)

    def test_stream(self):
        response = self.client.post("/api/chat/stream",json={"question":SINGLE})
        self.assertIn("text/event-stream",response.headers["content-type"])
        frames = [f.splitlines() for f in response.text.strip().split("\n\n")]
        self.assertEqual(frames[0][0],"event: start")
        self.assertEqual(frames[-1][0],"event: result")
        nodes = [json.loads(f[1][6:])["node"] for f in frames[1:-1]]
        self.assertEqual(nodes,["dispatch","route","retrieve","answer"])
        self.assertTrue(json.loads(frames[-1][1][6:])["verified"])

    def test_validation(self):
        for data in [{"question":" "},{"question":"x"*401},{"question":SINGLE,"thread_id":"oops"},
                     {"question":SINGLE,"user_id":"admin"}]:
            self.assertEqual(self.client.post("/api/chat",json=data).status_code,422)

    def test_deepseek_protocol_offline(self):
        import io
        tool = {"function":{"name":"lookup_limit","arguments":"{}"}}
        reply = {"content":json.dumps({"amount":350,"citation":"2026-01-01/p1@0"})}
        responses = [io.BytesIO(json.dumps({"choices":[{"message":m}]}).encode())
                     for m in [{"tool_calls":[tool]}, reply]]
        with SqliteSaver.from_conn_string(":memory:") as saver:
            flow = build(Index(sample()),saver,"deepseek/test","deepseek/test")
            with (
                patch.dict("os.environ", {"DEEPSEEK_API_KEY":"unit-test-only"}),
                patch("router.urlopen", side_effect=responses) as http,
            ):
                out = flow.invoke({"question":SINGLE},{"configurable":{"thread_id":"test"}})
            self.assertTrue(out["verified"])
            self.assertEqual(out["routing"],"deepseek")
            self.assertEqual(http.call_count,2)
            self.assertIn("tools", json.loads(http.call_args_list[0].args[0].data))

    def test_wrong_planner_does_not_break_follow_up(self):
        tool = {"function": {"name": "plan_trip", "arguments": {}}}
        with SqliteSaver.from_conn_string(":memory:") as saver:
            flow = build(Index(sample()), saver, router_model="mock")
            settings = {"configurable": {"thread_id": "wrong-route"}}
            with patch("router.ollama", return_value={"message": {"tool_calls": [tool]}}):
                for question, expected in [(SINGLE, 350), ("那交通呢？", 105)]:
                    result = flow.invoke({"question": question}, settings)
                    self.assertEqual(result["routing"], "rule-fallback")
                    self.assertEqual(result["evidence"]["amount"], expected)
                    self.assertTrue(result["verified"])

    def test_native_tool_selection_and_fallback(self):
        with SqliteSaver.from_conn_string(":memory:") as saver:
            flow = build(Index(sample()),saver,router_model="mock")
            for name, params, expected in [("plan_trip",{},"ollama"),("delete",{},"rule-fallback"),
                                           ("plan_trip",{"amount":0},"rule-fallback")]:
                tool = {"function":{"name":name,"arguments":params}}
                with patch("router.ollama",return_value={"message":{"tool_calls":[tool]}}):
                    out = flow.invoke({"question":PLAN},{"configurable":{"thread_id":"a"}})
                self.assertTrue(out["verified"])
                self.assertEqual(out["routing"],expected)


if __name__ == "__main__":
    unittest.main()
