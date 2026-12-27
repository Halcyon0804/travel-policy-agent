"""Function Calling 与条款提取。只有显式使用 deepseek/ 前缀才请求外部接口。"""
import json
import os
from urllib.request import Request, urlopen

from policy import ollama

TOOLS = {
    "lookup_limit": "查询差旅标准、核对单笔花费、补充遗漏字段或追问上一轮条件",
    "plan_trip": "按天数或起止日期测算多日差旅预算",
}
SCHEMAS = [{"type":"function", "function":{
    "name": name, "description": desc, "parameters":{
        "type":"object","properties":{},"required":[],"additionalProperties":False}
}} for name,desc in TOOLS.items()]


def deepseek(model, messages, **options):
    key = os.getenv("DEEPSEEK_API_KEY")
    if not key:
        raise ValueError("未设置 DEEPSEEK_API_KEY")
    payload = {"model":model.removeprefix("deepseek/"), "messages":messages,
               "stream":False, "max_tokens":512, **options}
    request = Request("https://api.deepseek.com/chat/completions",
                      data=json.dumps(payload).encode(),
                      headers={"Authorization":"Bearer " + key,"Content-Type":"application/json"})
    with urlopen(request, timeout=25) as raw:
        return json.load(raw)["choices"][0]["message"]


def select_tool(question, model):
    messages = [
        {"role":"system","content":"根据用户的查询目的选择一个工具。服务端会注入原始问题。只调用一次，不生成金额。"},
        {"role":"user","content":question}
    ]
    if model.startswith("deepseek/"):
        message = deepseek(model, messages, tools=SCHEMAS)
    else:
        message = ollama("chat", {"model": model, "stream": False, "tools": SCHEMAS,
                                   "options":{"temperature":0}, "messages":messages})["message"]
    calls = message["tool_calls"]
    if not isinstance(calls, list) or len(calls) != 1:
        raise ValueError("期望一次工具调用")
    tool = calls[0]["function"]
    if tool["name"] not in TOOLS or tool.get("arguments") not in ({}, "{}"):
        raise ValueError("无效的差旅工具或参数")
    return tool["name"]
