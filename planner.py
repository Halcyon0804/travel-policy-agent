"""跨版本预算。仅处理一人、单城市的连续行程，不代替企业审批。"""
import re
from datetime import date, timedelta
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from policy import Index

ISO = re.compile(r"\d{4}-\d{2}-\d{2}")
TRIP = re.compile(r"预算|方案|规划|行程|出差\s*\d+\s*天")
MAX_DAYS = 31


def revise_trip(text, previous, choices):
    """Only inherit a completed trip for an explicit, single-field edit."""
    if not previous.get("options"):
        return None
    edit = re.fullmatch(r"(?:那(?:改成|换成)?|改成|换成)\s*(.+?)\s*(?:呢)?[?？。]?", text)
    if not edit:
        return None
    value = edit[1].strip()
    start, city, role, days = (previous[k] for k in ("start", "city", "role", "days"))
    duration = re.fullmatch(r"(\d+)\s*天", value)
    if duration:
        days = duration[1]
    elif value in choices["city"]:
        city = value
    elif value in choices["role"]:
        role = value
    elif ISO.fullmatch(value):
        start = value
    else:
        return None
    # Reuse the normal parser, range checks and daily policy lookup.
    return f"{start} {city} {role} {days}天 预算"


class Trip(TypedDict, total=False):
    question: str
    city: str
    role: str
    start: str
    days: int
    error: str
    lines: list[dict]
    options: list[dict]


def parse_trip(text, index):
    """明确起止日，或单个日期和行程天数。缺信息不估算。"""
    def one(field):
        values = {getattr(c, field) for c in index.rows if getattr(c, field) in text}
        return values.pop() if len(values) == 1 else None

    city, role = one("city"), one("role")
    if not city or not role:
        return {"error":"请提供一个支持的城市和职级，例如北京、专员。"}
    dates = ISO.findall(text)
    durations = re.findall(r"(\d+)\s*天", text)
    try:
        start = date.fromisoformat(dates[0])
        if len(dates) == 2 and not durations:
            days = (date.fromisoformat(dates[1]) - start).days + 1
        elif len(dates) == 1 and len(durations) == 1:
            days = int(durations[0])
        else:
            raise ValueError
        if not 1 <= days <= MAX_DAYS:
            raise ValueError
        start + timedelta(days=days - 1)
    except (IndexError, ValueError, OverflowError):
        return {"error":"请提供出发日期和 1 至 31 天的行程，例如 2026-09-30 北京 专员 3天 预算。"}
    leftovers = re.sub(r"\d+\s*天", "", ISO.sub("", text)).replace(city, "").replace(role, "")
    leftovers = re.sub(r"出差|从|到|至|去|请|帮我|算一下|计算|差旅|行程|给我|出发|返程|安排|方案|规划|预算|是多少|多少|[，。？?!、~—\s]", "", leftovers)
    if leftovers:
        return {"error":"仅支持单人单城的住宿和市内交通预算。示例：2026-09-30 北京 专员 3天 预算。"}
    return {"start":start.isoformat(), "days":days, "city":city, "role":role}


def planner(index: Index):
    def parse(state):
        return parse_trip(state["question"], index)

    def lookup(state):
        start = date.fromisoformat(state["start"])
        lines = []
        for i in range(state["days"]):
            day = (start + timedelta(days=i)).isoformat()
            clauses = {c.fee:c for c in index.at(day)
                       if (c.city,c.role) == (state["city"],state["role"])}
            for fee in ("住宿","交通"):
                if fee == "住宿" and i == state["days"] - 1:
                    continue
                clause = clauses.get(fee)
                if clause is None:
                    return {"error": f"{day} 缺少{fee}标准，无法计算完整预算。", "lines":[]}
                lines.append({"day":day, "fee":fee, "amount":clause.amount,
                              "citation":clause.ref, "text":clause.text, "version":clause.version})
        return {"lines":lines}

    def recommend(state):
        lodging = sum(x["amount"] for x in state["lines"] if x["fee"] == "住宿")
        transit = sum(x["amount"] for x in state["lines"] if x["fee"] == "交通")
        # 每晚目标价按整数元向下取整。保留原始交通标准。
        economy = sum(x["amount"]*4//5 for x in state["lines"] if x["fee"] == "住宿")
        options = [{"name":"标准上限","lodging":lodging,"transit":transit,"total":lodging+transit}]
        if economy < lodging:
            options.append({"name":"节约目标","lodging":economy,"transit":transit,"total":economy+transit})
        return {"options":options}

    graph = StateGraph(Trip)
    graph.add_node("parse_trip", parse)
    graph.add_node("daily_limits", lookup)
    graph.add_node("recommend", recommend)
    graph.add_edge(START, "parse_trip")
    graph.add_conditional_edges("parse_trip", lambda s:END if s.get("error") else "daily_limits")
    graph.add_conditional_edges("daily_limits", lambda s:END if s.get("error") else "recommend")
    graph.add_edge("recommend", END)
    return graph.compile()


def summarize(trip):
    if trip.get("error"):
        return trip["error"]
    result = (f"{trip['city']} · {trip['role']}，{trip['days']} 天 {trip['days']-1} 晚。"
              f"住宿和交通合计上限 {trip['options'][0]['total']} 元。")
    if len(trip["options"]) == 2:
        result += f"若每晚按限额的八成安排，目标预算为 {trip['options'][1]['total']} 元。"
    return result
