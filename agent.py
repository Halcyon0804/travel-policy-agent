"""LangGraph 差旅标准查询。默认离线，显式指定模型名后才使用本机 Ollama。"""
import argparse
import hashlib
import json
import re
from datetime import date
from decimal import Decimal
from typing import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from policy import Index, ollama, parse_pdf, sample
from planner import planner, revise_trip, summarize, TRIP, ISO
from router import select_tool, deepseek


class State(TypedDict, total=False):
    question: str
    slots: dict[str, str]
    route: str
    answer: str
    evidence: dict
    mode: str
    verified: bool
    workflow: str
    routing: str
    trip: dict
    plan_input: str


LABELS = {"day":"出差日期（YYYY-MM-DD）", "city":"城市", "role":"职级", "fee":"费用类型"}
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
CN_DATE = re.compile(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})[日号]")
EXPENSE = re.compile(r"(?<![\d.\-])(\d{1,8}(?:\.\d{1,2})?)\s*元")


def validate(payload, evidence):
    if not evidence or not isinstance(payload, dict):
        return False
    return (set(payload) == {"citation", "amount"}
            and payload["citation"] == evidence["citation"]
            and type(payload["amount"]) is int
            and payload["amount"] == evidence["amount"])


def build(index, saver, model=None, router_model=None):
    choices = {key: sorted({getattr(c,key) for c in index.rows}) for key in ("city","role","fee")}
    plan_graph = planner(index)

    def dispatch(state):
        q = state["question"].strip()
        revision = revise_trip(q, state.get("trip", {}), choices)
        workflow = "plan_trip" if revision or TRIP.search(q) or len(ISO.findall(q)) == 2 else "lookup_limit"
        routing = "rules"
        if router_model and not revision and q not in ("/reset", "/help", "帮助", "你好"):
            try:
                selected = select_tool(q, router_model)
                # 明确的多日查询不能退化成单日限额；工具没有写操作。
                if selected == "lookup_limit" and workflow == "plan_trip":
                    raise ValueError("工具与多日请求不符")
                # 单日期且无天数时，预算子图无法执行，保留原本的单日查询或追问。
                if selected == "plan_trip" and workflow == "lookup_limit" and not re.search(r"\d+\s*天", q):
                    raise ValueError("缺少行程范围")
                workflow = selected
                routing = "deepseek" if router_model.startswith("deepseek/") else "ollama"
            except (ValueError, OSError, KeyError, TypeError, IndexError):
                routing = "rule-fallback"
        return {"workflow":workflow,"routing":routing,"trip":{},"plan_input":revision or q,"verified":False,
                "evidence":{}, "answer":"", "mode":""}

    def plan(state):
        trip = plan_graph.invoke({"question":state["plan_input"]})
        trip.pop("question", None)
        ok = not trip.get("error")
        slots = {"city":trip["city"], "role":trip["role"], "day":trip["start"]} if ok else {}
        return {"trip":trip if ok else {}, "answer":summarize(trip), "route":"plan",
                "mode":"daily-rules", "verified":ok, "slots":slots}

    def route(state):
        q = state["question"].strip()
        result = {"route":"stop", "answer":"请查询单个城市、职级和费用类型的日限额。",
                  "evidence":{}, "mode":"", "slots":{}, "verified":False}
        if q == "/reset":
            return {**result, "answer":"已清空当前查询条件。"}
        if q in ("你好", "帮助", "/help"):
            return {**result, "answer":"示例：2026-10-01 专员去北京，住宿每天能报多少？"}
        # 仅在明确的追问、或上轮要求补充条件时复用槽位，避免新问题沿用旧条件。
        follow = q.startswith(("那", "改成", "换成", "如果", "同样")) or q.endswith(("呢", "呢？", "呢?"))
        slots = dict(state.get("slots", {})) if follow or state.get("route") == "clarify" else {}
        if state.get("route") != "clarify":
            slots.pop("expense", None)
        def normalize_day(match):
            year = match[1] or slots.get("day","0000")[:4]
            return f"{year}-{int(match[2]):02}-{int(match[3]):02}"
        q = CN_DATE.sub(normalize_day, q)
        dates = DATE.findall(q)
        if len(dates) > 1:
            return {**result, "answer":"请一次只提供一个出差日期。"}
        if dates:
            try:
                slots["day"] = date.fromisoformat(dates[0]).isoformat()
            except ValueError:
                return {**result, "answer":"日期无效，请使用 YYYY-MM-DD。"}
        # 受控词表。拒绝未知的地名或费用，避免追问上海时套用上轮的北京标准。
        rest = DATE.sub("", q)
        expenses = EXPENSE.findall(rest)
        if len(expenses) > 1:
            return {**result, "answer":"一次只能核对一笔单日费用。"}
        if expenses:
            slots["expense"] = expenses[0]
            rest = EXPENSE.sub("", rest)
        recognized = bool(dates or expenses)
        for key, values in choices.items():
            matches = [value for value in values if value in rest]
            if len(matches) > 1:
                return {**result, "answer":f"请一次只查询一个{LABELS[key]}。"}
            if matches:
                recognized = True
                slots[key] = matches[0]
                rest = rest.replace(matches[0], "")
        rest = re.sub(r"每天|每日|一天|费用|标准|限额|上限|请问|出差|报销|多少钱|多少|可以|改成|换成|如果|同样|的话|能报|花了|超标|实付|吗|费|能|去|到|在|那|呢|的|是|元|[，？。！、,.?!\s]", "", rest)
        if not recognized or rest:
            return {**result, "answer":"问题超出当前制度词表。可查" +
                    "，".join("、".join(v) for v in choices.values()) + "。"}
        missing = [label for k,label in LABELS.items() if k not in slots]
        if missing:
            return {**result, "slots":slots, "route":"clarify", "answer":"请补充" + "、".join(missing) + "。"}
        return {**result, "slots":slots, "route":"search", "answer":""}

    def retrieve(state):
        s = state["slots"]
        rows = index.at(s["day"])
        if not rows:
            return {"answer":"出差当日没有已生效的制度。", "evidence":{}}
        key = s["city"], s["role"], s["fee"]
        hits, mode = index.rank(rows, " ".join(key) + " 每日限额")
        hit = next((c for c in hits if c.key == key), None)
        if not hit:
            return {"answer":"当前版本没有匹配条款，无法给出限额。","mode":mode, "evidence":{}}
        return {"mode":mode, "evidence":{"citation":hit.ref, "amount":hit.amount,
                "text":hit.text, "page":hit.page, "version":hit.version}}

    def answer(state):
        ev = state["evidence"]
        payload = {"citation":ev["citation"],"amount":ev["amount"]}
        if model:
            prompt = ("提取下方条款的日限额和引用编号，仅输出 JSON 对象，字段为整数 amount 和字符串 citation。"
                      + json.dumps({"text":ev["text"],"citation":ev["citation"]},ensure_ascii=False))
            try:
                if model.startswith("deepseek/"):
                    raw = deepseek(model, [{"role":"user","content":prompt}],
                                   response_format={"type":"json_object"})["content"]
                else:
                    raw = ollama("generate",{"model":model,"stream":False,"format":"json","prompt":prompt})["response"]
                payload = json.loads(raw)
            except (ValueError, TypeError, OSError, KeyError, IndexError):
                return {"answer":"模型未返回有效结果，请核对原文。"}
        if not validate(payload, ev):
            return {"answer":"模型返回的金额或引用与条款不符，请人工核对。"}
        s = state["slots"]
        return {"verified":True, "answer":f"{s['city']} · {s['role']} · {s['fee']}，每日限额 {ev['amount']} 元。"
                         f"依据：{ev['version']} 生效版，第 {ev['page']} 页 [{ev['citation']}]。"}

    def compare(state):
        difference = Decimal(state["slots"]["expense"]) - state["evidence"]["amount"]
        verdict = f"超出日限额 {difference:.2f} 元。" if difference > 0 else "未超出日限额。"
        return {"answer": state["answer"] + verdict}

    graph = StateGraph(State)
    graph.add_node("dispatch", dispatch)
    graph.add_node("plan_trip", plan)
    graph.add_node("route", route)
    graph.add_node("retrieve", retrieve)
    graph.add_node("answer", answer)
    graph.add_node("compare", compare)
    graph.add_edge(START, "dispatch")
    graph.add_conditional_edges("dispatch", lambda s:s["workflow"],
                                {"lookup_limit":"route","plan_trip":"plan_trip"})
    graph.add_edge("plan_trip", END)
    graph.add_conditional_edges("route", lambda s:s["route"],
                                {"search":"retrieve","clarify":END,"stop":END})
    graph.add_conditional_edges("retrieve", lambda s:bool(s["evidence"]), {True:"answer",False:END})
    graph.add_conditional_edges("answer", lambda s:s["verified"] and "expense" in s["slots"],
                                {True:"compare", False:END})
    graph.add_edge("compare", END)
    return graph.compile(checkpointer=saver)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("questions", nargs="*")
    parser.add_argument("--thread", help="同一制度集和会话名可跨进程追问")
    parser.add_argument("--pdf", nargs=2, action="append", metavar=("EFFECTIVE", "PATH"))
    parser.add_argument("--embed", help="本地 Ollama 嵌入模型名")
    parser.add_argument("--model", help="本地 Ollama 生成模型名")
    parser.add_argument("--router", help="使用支持工具调用的 Ollama 模型做意图路由")
    args = parser.parse_args()
    rows = ([c for v,path in args.pdf for c in parse_pdf(path, v)] if args.pdf else sample())
    index = Index(rows,args.embed,"vectors.sqlite")
    corpus = hashlib.sha256(repr(rows).encode()).hexdigest()[:16]
    config = {"configurable":{"thread_id":corpus + "/" + (args.thread or "example")}}
    if not args.pdf:
        print("当前使用虚构的差旅制度样例。")
    with SqliteSaver.from_conn_string("sessions.sqlite" if args.thread else ":memory:") as saver:
        app = build(index,saver,args.model,args.router)
        for q in args.questions or ["2026-09-30 专员去北京，住宿每天能报多少？","那2026-10-01呢？","那交通呢？"]:
            result = app.invoke({"question":q},config)
            print("问", q)
            print("答", result["answer"], "(" + (result["mode"] or result["route"]) + ")")
            for item in result["trip"].get("lines", []):
                print(item["day"], item["fee"], item["amount"], "元", item["citation"])


if __name__ == "__main__":
    main()
