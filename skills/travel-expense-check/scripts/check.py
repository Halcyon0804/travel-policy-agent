"""Group same-day expenses and verify against the local offline demo."""
import argparse
import json
import re
from datetime import date
from decimal import Decimal
from http.client import HTTPConnection, HTTPException


def request(path, body=None):
    conn = HTTPConnection("127.0.0.1", 8770, timeout=10)
    try:
        conn.request("POST" if body else "GET", path, json.dumps(body) if body else None,
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("行程簿服务请求失败")
        return json.load(response)
    finally:
        conn.close()


def check(day, city, role, fee, amounts, call=request):
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("日期格式应为 YYYY-MM-DD")
    if city not in ("北京", "郑州", "武汉") or role not in ("专员", "经理") or fee not in ("住宿", "交通"):
        raise ValueError("城市、职级或费用类型不在示例范围内")
    if not amounts or not all(re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,2})?", x) for x in amounts):
        raise ValueError("金额需为非负数，精确到分")
    total = sum(map(Decimal, amounts))
    # Only query the limit. Individual amounts and their sum stay in this process.
    health = call("/api/health")
    if health["sample"] is not True or any(health["configured"].values()):
        raise ValueError("仅支持未配置模型的本机示例服务")
    slots = {"day": day, "city": city, "role": role, "fee": fee}
    result = call("/api/chat", {"question": " ".join(slots.values())})
    if result["verified"] is not True or result["slots"] != slots:
        raise ValueError("未找到可核验的当日条款")
    ev = result["evidence"]
    limit = ev["amount"]
    if (type(limit) is not int or limit < 0 or type(ev["page"]) is not int or ev["page"] < 1
            or date.fromisoformat(ev["version"]) > date.fromisoformat(day)
            or not ev["citation"].startswith(f'{ev["version"]}/p{ev["page"]}@')):
        raise ValueError("条款的金额、版本或引用异常")
    return {**slots, "sample": True, "total": f"{total:.2f}", "limit": limit,
            "over": f"{max(total - limit, 0):.2f}", "version": ev["version"],
            "page": ev["page"], "citation": ev["citation"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("day", "city", "role", "fee"):
        parser.add_argument(key)
    parser.add_argument("amounts", nargs="+")
    try:
        print(json.dumps(check(**vars(parser.parse_args())), ensure_ascii=False))
    except (OSError, HTTPException, KeyError, AttributeError, TypeError, json.JSONDecodeError):
        parser.error("无法核对，请检查本机行程簿服务和响应格式")
    except ValueError as error:
        parser.error(str(error))
