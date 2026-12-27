"""独立评测检索首位命中。两组都不调用模型，也不使用答案生成阶段的精确字段核对。"""
from policy import CASES, VERSIONS, Index, lexical_rank, sample


def evaluate():
    index = Index(sample())
    scores = [0, 0]
    for day, expected in [("2026-09-30", VERSIONS[0]), ("2026-10-01", VERSIONS[1])]:
        for city, role, fee in CASES:
            query = f"{role} 去{city}出差，{fee}每天能报多少？"
            for i, rows in enumerate([index.rows, index.at(day)]):
                hits = lexical_rank(rows, query)
                if hits and hits[0].version == expected and hits[0].key == (city,role,fee):
                    scores[i] += 1
    return scores


if __name__ == "__main__":
    before, after = evaluate()
    print(f"关键词 Hit@1  全部版本 {before}/24  按出差日期选版 {after}/24")
