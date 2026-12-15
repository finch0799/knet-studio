#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统计 cn-math-taxonomy 的数据结构，生成 analysis/schema_report.txt。

默认读取仓库内 ref/cn-math-taxonomy/data，可用 --base / --out 覆盖。
报告只保留结构、字段覆盖与规模统计，不复制课标原文。
"""
import argparse
import collections
import io
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASE = ROOT / "ref" / "cn-math-taxonomy" / "data"
DEFAULT_OUT = ROOT / "analysis" / "schema_report.txt"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="统计 cn-math-taxonomy 数据结构并生成结构报告（不复制课标原文）")
    parser.add_argument("--base", type=Path, default=DEFAULT_BASE,
                        help=f"源仓库 data 目录（默认：{DEFAULT_BASE}）")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help=f"输出报告路径（默认：{DEFAULT_OUT}）")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    base = args.base.resolve()
    out = args.out
    buf = io.StringIO()

    def P(*a):
        print(*a, file=buf)

    def load(name):
        with open(base / name, "r", encoding="utf-8") as f:
            return json.load(f)

    topics = load("topics.json")
    P("=== topics.json ===  count:", len(topics))
    P("--- sample record (first) ---")
    P(json.dumps(topics[0], ensure_ascii=False, indent=1))

    keyset = collections.Counter()
    for t in topics:
        for k in t.keys():
            keyset[k] += 1
    P("\n--- field coverage (field: count / %d) ---" % len(topics))
    for k, c in keyset.most_common():
        P(f"  {k}: {c}")

    P("\n--- id prefixes ---")
    pref = collections.Counter()
    for t in topics:
        i = t["id"]
        p = i.split("_")[0] if "_" in i else i.rstrip("0123456789")
        pref[p] += 1
    P(json.dumps(pref.most_common(), ensure_ascii=False))

    P("\n--- type distribution ---")
    P(json.dumps(collections.Counter(t.get("type") for t in topics).most_common(), ensure_ascii=False))
    P("\n--- subject distribution ---")
    P(json.dumps(collections.Counter(t.get("subject") for t in topics).most_common(), ensure_ascii=False))
    P("\n--- grade distribution ---")
    P(json.dumps(sorted(collections.Counter(t.get("grade") for t in topics).items(), key=lambda x: str(x[0])), ensure_ascii=False))
    P("\n--- domain top 25 ---")
    P(json.dumps(collections.Counter(t.get("domain") for t in topics).most_common(25), ensure_ascii=False))
    P("\n--- external distribution ---")
    P(json.dumps(collections.Counter(t.get("external") for t in topics).most_common(), ensure_ascii=False))
    P("\n--- catalog_status ---")
    P(json.dumps(collections.Counter(t.get("catalog_status") for t in topics).most_common(), ensure_ascii=False))
    P("\n--- mastery_criteria length dist ---")
    P(json.dumps(sorted(collections.Counter(len(t.get("mastery_criteria") or []) for t in topics).items()), ensure_ascii=False))
    P("\n--- chapter samples ---")
    for t in topics[:3] + topics[1000:1003] + topics[3000:3003]:
        P(f"  {t['id']} | {t.get('subject')} | g{t.get('grade')}{t.get('semester')} | {t.get('domain')} | {t.get('chapter')} | {t.get('name')}")
    P("\n--- records with extra fields ---")
    for k in ["lesson", "frames", "mathLinks", "catalog_note", "root_reason", "subject"]:
        ex = [t for t in topics if k in t][:2]
        for e in ex:
            P(f"  [{k}] {json.dumps({kk: e[kk] for kk in (kk for kk in e if kk in ('id', k, 'name'))}, ensure_ascii=False)[:400]}")

    deps = load("dependencies.json")
    P("\n\n=== dependencies.json ===  count:", len(deps))
    P("--- samples ---")
    for d in deps[:3]:
        P(json.dumps(d, ensure_ascii=False, indent=1))
    dk = collections.Counter()
    for d in deps:
        for k in d.keys():
            dk[k] += 1
    P("--- field coverage ---", json.dumps(dk.most_common(), ensure_ascii=False))
    P("--- strength ---", json.dumps(collections.Counter(d.get("strength") for d in deps).most_common(), ensure_ascii=False))
    P("--- extra keys ---", json.dumps(collections.Counter(k for d in deps for k in d if k not in ("topicId","prerequisiteId","strength","reason")).most_common(), ensure_ascii=False))
    P("--- reason length ---", json.dumps(sorted(collections.Counter(len(d.get("reason",""))//10*10 for d in deps).items()), ensure_ascii=False))

    ids = {t["id"] for t in topics}
    bad = [d for d in deps if d["topicId"] not in ids or d["prerequisiteId"] not in ids]
    P("--- dangling edges:", len(bad), [b for b in bad[:5]])

    std = load("cn-curriculum-standards.json")
    P("\n\n=== cn-curriculum-standards.json ===")
    P("type:", type(std).__name__, "keys:", list(std.keys())[:20] if isinstance(std, dict) else len(std))
    if isinstance(std, dict):
        source = std.get("source")
        if isinstance(source, dict):
            P(f"source: dict ({len(source)} fields) ->", ", ".join(source.keys()))
        for key, value in std.items():
            if key == "source":
                continue
            if isinstance(value, list):
                fields = collections.Counter(
                    field for item in value if isinstance(item, dict) for field in item.keys()
                )
                P(f"{key}: list len={len(value)} fields={json.dumps(fields.most_common(), ensure_ascii=False)}")
            elif isinstance(value, dict):
                P(f"{key}: dict keys={list(value.keys())}")
            else:
                P(f"{key}: {type(value).__name__}")
        P("注：仅保留结构/字段统计摘要，不复制课标原文。")

    maps = load("mappings/hujiao-math.json")
    P("\n\n=== mappings/hujiao-math.json ===")
    P("type:", type(maps).__name__, "len:", len(maps) if hasattr(maps, "__len__") else "")
    P(json.dumps(maps, ensure_ascii=False)[:1500])

    aliases = load("id-aliases.json")
    P("\n\n=== id-aliases.json ===")
    P(json.dumps(aliases, ensure_ascii=False)[:1200])

    ver = load("verification_report.json")
    P("\n\n=== verification_report.json ===")
    P(json.dumps(ver, ensure_ascii=False, indent=1)[:2500])

    qs = load("questions.json")
    P("\n\n=== questions.json === len:", len(qs))
    P(json.dumps(qs[0], ensure_ascii=False, indent=1)[:1200])
    P("--- q keys ---", json.dumps(collections.Counter(k for q in qs[:5000] for k in q).most_common(), ensure_ascii=False))

    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(buf.getvalue())
    print("written", out, len(buf.getvalue()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
