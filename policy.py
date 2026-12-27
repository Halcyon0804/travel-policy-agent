"""差旅政策语料、PDF 导入与检索。每个版本内，一个维度组合对应一条日限额。"""
import json
import math
import re
import sqlite3
from dataclasses import dataclass
from datetime import date
from itertools import product
from urllib.request import Request, urlopen
from urllib.error import URLError

CITIES = ("北京", "郑州", "武汉")
ROLES = ("专员", "经理")
FEES = ("住宿", "交通")
VERSIONS = ("2026-01-01", "2026-10-01")
CASES = list(product(CITIES, ROLES, FEES))
LINE = re.compile(r"(\S+)\s+(\S+)\s+(\S+)\s+每日限额\s*(\d+)\s*元")


@dataclass(frozen=True)
class Clause:
    version: str
    page: int
    city: str
    role: str
    fee: str
    amount: int
    text: str
    start: int = 0

    @property
    def key(self):
        return self.city, self.role, self.fee

    @property
    def ref(self):
        return f"{self.version}/p{self.page}@{self.start}"


def sample():
    return [
        Clause(v, i+1, city, role, fee, amount, f"{city} {role} {fee} 每日限额 {amount} 元")
        for n, v in enumerate(VERSIONS)
        for i, (city, role, fee) in enumerate(CASES)
        for amount in [(350 if fee == "住宿" else 100) + i*5 + n*20]
    ]


def parse_pdf(path, effective):
    """解析固定模板的文字版 PDF。缺失或重复条款在导入阶段报错。"""
    import pymupdf
    version = date.fromisoformat(effective).isoformat()
    result = []
    with pymupdf.open(path) as doc:
        for page in doc:
            text = page.get_text()
            for m in LINE.finditer(text):
                city, role, fee, amount = m.groups()
                result.append(Clause(version, page.number + 1, city, role, fee,
                                     int(amount), m.group(), m.start()))
    if not result:
        raise ValueError("PDF 中未找到符合模板的条款")
    return result


def terms(text):
    chars = "".join(re.findall(r"\w", text.lower()))
    return set(chars) | {chars[i:i+2] for i in range(len(chars)-1)}


def lexical_rank(rows, question):
    # 与旧版评测相同，按中文单字和相邻双字计算逆文档频率，按长度归一化。
    indexes = [terms(row.text) for row in rows]
    weights = {t: math.log((len(rows)+1)/(0.5+sum(t in idx for idx in indexes)))
               for t in sorted(terms(question))}
    scores = [sum(w for t, w in weights.items() if t in idx)/math.sqrt(len(row.text))
              for row, idx in zip(rows, indexes)]
    order = sorted(range(len(rows)), key=lambda i: -scores[i])
    return [rows[i] for i in order if scores[i] > 0]


def ollama(endpoint, data):
    req = Request("http://127.0.0.1:11434/api/" + endpoint,
                  json.dumps(data).encode(), {"Content-Type":"application/json"})
    with urlopen(req, timeout=25) as response:
        return json.load(response)


def cosine(a, b):
    if not a or len(a) != len(b) or not all(math.isfinite(x) for x in a+b):
        raise ValueError("向量维度或数值无效")
    norm = math.hypot(*a)*math.hypot(*b)
    if not norm:
        raise ValueError("不能使用零向量")
    return sum(x*y for x,y in zip(a,b))/norm


class Index:
    def __init__(self, rows, embedding=None, cache=":memory:"):
        self.rows = sorted(rows, key=lambda c: (c.version, c.page, c.start))
        if not rows or len({(c.version,c.key) for c in rows}) != len(rows):
            raise ValueError("条款为空或同版本存在重复标准")
        if len({c.ref for c in rows}) != len(rows):
            raise ValueError("引用位置冲突")
        self.embedding = embedding
        self.cache = cache

    def at(self, day):
        active = max((c.version for c in self.rows if c.version <= day), default=None)
        return [c for c in self.rows if c.version == active]

    def vectors(self, texts):
        con = sqlite3.connect(self.cache)
        try:
            with con:
                con.execute("CREATE TABLE IF NOT EXISTS vec(model TEXT, content TEXT, data TEXT, PRIMARY KEY(model,content))")
                found = {}
                for text in texts:
                    hit = con.execute("SELECT data FROM vec WHERE model=? AND content=?",
                                      (self.embedding,text)).fetchone()
                    if hit:
                        found[text] = json.loads(hit[0])
                missing = [text for text in dict.fromkeys(texts) if text not in found]
                if missing:
                    data = ollama("embed", {"model":self.embedding, "input":missing})
                    for text, vec in zip(missing, data["embeddings"], strict=True):
                        cosine(vec,vec)
                        found[text] = vec
                        con.execute("INSERT OR REPLACE INTO vec VALUES (?,?,?)",
                                    (self.embedding,text,json.dumps(vec)))
                return [found[t] for t in texts]
        finally:
            con.close()

    def rank(self, rows, question):
        mode = "keyword"
        if self.embedding and rows:
            try:
                q, *vectors = self.vectors([question] + [c.text for c in rows])
                scores = [cosine(q, v) for v in vectors]
                return [rows[i] for i in sorted(range(len(rows)), key=lambda i:-scores[i])], "vector"
            except (URLError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                mode = "keyword-fallback"
        return lexical_rank(rows, question), mode
