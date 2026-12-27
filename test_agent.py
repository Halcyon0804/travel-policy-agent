import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf
from langgraph.checkpoint.sqlite import SqliteSaver

from agent import build
from evaluate import evaluate
from policy import Index, VERSIONS, parse_pdf, sample

QUESTION = "2026-09-30 专员去北京，住宿每天能报多少？"


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.index = Index(sample())
        self.ctx = SqliteSaver.from_conn_string(":memory:")
        self.saver = self.ctx.__enter__()
        self.addCleanup(self.ctx.__exit__,None,None,None)
        self.graph = build(self.index, self.saver)

    def ask(self, q, thread="a"):
        return self.graph.invoke({"question":q},{"configurable":{"thread_id":thread}})

    def test_switch_version(self):
        first = self.ask(QUESTION)
        self.assertEqual(first["evidence"]["amount"],350)
        self.assertIn("2026-01-01/p1@0",first["answer"])
        self.assertEqual(self.ask("那2026-10-01呢？")["evidence"]["amount"],370)
        self.assertEqual(self.ask("那交通呢？")["evidence"]["amount"],125)

    def test_clarification(self):
        self.assertEqual(self.ask("郑州 经理 交通")["route"],"clarify")
        self.assertEqual(self.ask("2026-10-10")["evidence"]["amount"],155)

    def test_compare_and_clear_expense(self):
        self.ask(QUESTION)
        result = self.ask("那10月1日住宿费花了395.80元，超标吗？")
        self.assertIn("超出日限额 25.80 元", result["answer"])
        self.assertNotIn("超出", self.ask("那交通呢？")["answer"])
        self.assertIn("未超出", self.ask("那125元呢？")["answer"])

    def test_no_comparison_after_invalid_model_output(self):
        self.graph = build(self.index,self.saver,"fake")
        with patch("agent.ollama",return_value={"response":"{}"}):
            result = self.ask("2026年10月1日 北京 专员 住宿 450元")
            self.assertFalse(result["verified"])
            self.assertIn("人工核对",result["answer"])

    def test_threads_and_reset(self):
        self.ask(QUESTION)
        self.assertFalse(self.ask("那交通呢？","b")["evidence"])
        self.ask("/reset")
        self.assertFalse(self.ask("那交通呢？")["evidence"])

    def test_sqlite_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder)/"test.sqlite")
            with SqliteSaver.from_conn_string(path) as saver:
                self.graph = build(self.index,saver)
                self.ask(QUESTION)
            with SqliteSaver.from_conn_string(path) as saver:
                self.graph = build(self.index,saver)
                self.assertEqual(self.ask("那交通呢？")["evidence"]["amount"],105)

    def test_missing_clause_never_uses_old_version(self):
        rows = [c for c in sample() if c.ref != "2026-10-01/p1@0"]
        self.graph = build(Index(rows), self.saver)
        self.assertFalse(self.ask(QUESTION.replace("09-30","10-01"))["evidence"])

    def test_unsupported_input_never_reuses_old_citation(self):
        for q in ["那上海呢？","北京和郑州交通","2026-02-30","2025-01-01 北京 专员 住宿","能报餐费吗？"]:
            self.ask(QUESTION)
            self.assertFalse(self.ask(q)["evidence"])

    def test_model_must_match_reference_and_amount(self):
        self.graph = build(self.index,self.saver,"fake")
        for response in ['{"citation":"wrong","amount":350}',
                         '{"citation":"2026-01-01/p1@0","amount":1}',"not json"]:
            with patch("agent.ollama",return_value={"response":response}):
                self.assertNotIn("每日限额",self.ask(QUESTION)["answer"])
        with patch("agent.ollama",return_value={"response":'{"citation":"2026-01-01/p1@0","amount":350}'}):
            self.assertIn("350 元",self.ask(QUESTION)["answer"])

    def test_vector_and_fallback(self):
        self.index.embedding = "fake"
        with patch("policy.ollama",side_effect=OSError):
            self.assertEqual(self.ask(QUESTION)["mode"],"keyword-fallback")
        def embed(_,data):
            return {"embeddings":[[1.,0.] if "北京" in t else [0.,1.] for t in data["input"]]}
        with patch("policy.ollama",side_effect=embed):
            self.assertEqual(self.ask(QUESTION)["mode"],"vector")

    def test_repeated_version_rejected(self):
        with self.assertRaises(ValueError):
            Index(sample()*2)

    def test_pdf(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"test.pdf"
            with pymupdf.open() as pdf:
                page = pdf.new_page()
                page.insert_text((50,60),"北京 专员 住宿 每日限额 372 元",fontname="china-s")
                pdf.save(path)
            rows = parse_pdf(path,VERSIONS[0])
            self.graph = build(Index(rows),self.saver)
            self.assertIn("372 元",self.ask(QUESTION)["answer"])

    def test_retrieval_baseline(self):
        self.assertEqual(evaluate(),[12,24])


if __name__ == "__main__":
    unittest.main()
