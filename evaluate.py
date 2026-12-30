"""独立评测检索首位命中。两组都不调用模型，也不使用答案生成阶段的精确字段核对。"""
import argparse
from policy import CASES, VERSIONS, Index, lexical_rank, sample


def cases():
    index = Index(sample())
    for day, expected in [("2026-09-30", VERSIONS[0]), ("2026-10-01", VERSIONS[1])]:
        for city, role, fee in CASES:
            query = f"{role} 去{city}出差，{fee}每天能报多少？"
            target = next(c for c in index.rows if c.version == expected and c.key == (city, role, fee))
            results = []
            for rows in (index.rows, index.at(day)):
                hits = lexical_rank(rows, query)
                results.append(hits[0] if hits else None)
            yield day, query, target, results


def evaluate(show_misses=False):
    scores = [0, 0]
    for day, query, target, results in cases():
        for i, top in enumerate(results):
            if top == target:
                scores[i] += 1
            elif show_misses:
                mode = ("全部版本", "按日期选版")[i]
                actual = f"{top.ref} ({top.amount} 元)" if top else "无结果"
                print(f"{mode} | {day} {query} | 期望 {target.ref} ({target.amount} 元) | 首条 {actual}")
    return scores


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--misses", action="store_true", help="列出未命中的问题、预期条款和实际首条结果")
    before, after = evaluate(parser.parse_args().misses)
    total = len(CASES) * 2
    print(f"关键词 Hit@1  全部版本 {before}/{total}  按出差日期选版 {after}/{total}")
