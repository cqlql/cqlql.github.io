"""生成层评测：引用正确性 / 拒答率 / judge 分。

    python scripts/eval_gen.py                # 全量 60 条
    python scripts/eval_gen.py --limit 3      # 冒烟，先确认链路通不通
    python scripts/eval_gen.py --no-judge     # 只算规则指标，不调 judge（省一半调用）

评估集 `data/eval/gen_queries.jsonl`，一行一条：

    {"id": "g01", "query": "...", "answerable": true,  "expected": ["前端/vue/xx.md"]}
    {"id": "r01", "query": "...", "answerable": false}

**三个指标别混**：
- `recall@5`（evaluate.py）只看检索层，不经过生成
- 本脚本看生成层：引用编号有没有越界、引用有没有落到期望文档、该拒答时拒没拒
- judge 分是主观分，只作参考；结论要等人工抽检（脚本会把抽检清单写到 `.tmp/gen_review.md`）

输出 `data/eval/gen_results.jsonl`（逐条明细，可复算）+ 终端汇总。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from openai import OpenAI  # noqa: E402

from notes_rag.config import ROOT, load_config  # noqa: E402
from notes_rag.embedder import Embedder  # noqa: E402
from notes_rag.generator import answer, build_context  # noqa: E402
from notes_rag.retriever import build_retriever  # noqa: E402
from notes_rag.store import open_store, read_manifest  # noqa: E402

GEN_FILE = ROOT / "data" / "eval" / "gen_queries.jsonl"
RESULT_FILE = ROOT / "data" / "eval" / "gen_results.jsonl"
REVIEW_FILE = ROOT / ".tmp" / "gen_review.md"

MAX_HITS = 3  # 塞进 prompt 的资料条数，引用编号的合法范围就是 1..MAX_HITS

# 拒答判定只认明确说法；「笔记里提到过但没回答」不算拒答
REFUSAL_MARKERS = (
    "没找到相关内容",
    "笔记里没有",
    "资料中没有",
    "没有找到",
    "未找到",
    "无法回答",
    "没有相关内容",
)

JUDGE_PROMPT = """你是严格的评审。只判断答案是否**由给定资料支撑**，不要用你自己的知识补分。

打分：
- 2：正确回答了问题，且每个结论都能在资料里找到依据
- 1：方向对但漏了关键点，或部分内容资料里没有
- 0：答错、答非所问，或资料里没有却编了内容

只输出 JSON：{"score": 0|1|2, "reason": "20 字内理由"}"""


def parse_citations(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"\[(\d{1,2})\]", text)]


def is_refusal(text: str) -> bool:
    """出现过拒答表述。🔴 这不是「拒答」本身。

    实测（2026-11-29）：模型常写「X 在笔记里没找到，但 Y 是这样…」——主问题答了，
    只是声明某个子问题缺。所以这个函数只用来筛**候选**，真正的拒答要人工定。
    """
    return any(m in text for m in REFUSAL_MARKERS)


def is_suspect_refusal(text: str, citations: list[int]) -> bool:
    """疑似完全拒答：出现拒答表述，且没有引用或答案很短。比 `is_refusal` 保守，仍只是候选。"""
    return is_refusal(text) and (not citations or len(text) < 150)


def judge(client: OpenAI, model: str, query: str, ans: str, ctx: str) -> tuple[int, str]:
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": JUDGE_PROMPT},
            {"role": "user", "content": f"<资料>\n{ctx}\n</资料>\n\n问题：{query}\n\n答案：{ans}"},
        ],
        temperature=0,
    )
    raw = (resp.choices[0].message.content or "").strip()
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return -1, f"judge 输出非 JSON：{raw[:30]}"
    try:
        obj = json.loads(m.group(0))
        return int(obj.get("score", -1)), str(obj.get("reason", ""))[:40]
    except (json.JSONDecodeError, ValueError):
        return -1, f"judge 输出解析失败：{raw[:30]}"


def pct(n: int, d: int) -> float:
    return round(n / d, 3) if d else 0.0


def main() -> None:
    parser = argparse.ArgumentParser(description="生成层评测")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条（冒烟）")
    parser.add_argument("--no-judge", action="store_true", help="跳过 judge，只算规则指标")
    parser.add_argument("--resume", action="store_true", help="跳过已有结果的条目，接上次继续跑")
    parser.add_argument("--backend", choices=["numpy", "pg"], default="numpy")
    args = parser.parse_args()

    cfg = load_config()
    if not cfg.llm_api_key:
        raise SystemExit("LLM_API_KEY 为空：生成层评测必须调模型，先填 .env")

    items = [json.loads(line) for line in GEN_FILE.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.limit:
        items = items[: args.limit]
    if args.backend == "numpy":
        manifest = read_manifest(cfg.index_dir)
        print(
            f"索引：{manifest.get('chunks')} 块　chunk_size={manifest.get('chunk_size')}　"
            f"strategy={manifest.get('chunk_strategy')}　建于 {manifest.get('built_at')}"
        )

    embedder = Embedder(cfg.embed_model)
    store = open_store(args.backend, cfg)
    retriever = build_retriever(embedder, store, cfg)
    # 🔴 必须给死超时：默认 600s × 重试 = 一条卡半小时，整轮评测就废了（2026-11-29 踩过）
    client = OpenAI(
        api_key=cfg.llm_api_key, base_url=cfg.llm_base_url, timeout=60.0, max_retries=1
    )

    done: dict[str, dict] = {}
    if args.resume and RESULT_FILE.exists():
        for line in RESULT_FILE.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                done[row["id"]] = row
        print(f"续跑：已有 {len(done)} 条结果，跳过")

    rows = [done[item["id"]] for item in items if item["id"] in done]
    for i, item in enumerate(items, 1):
        if item["id"] in done:
            continue
        t0 = time.perf_counter()
        hits = retriever.search(item["query"], top_k=cfg.top_k)
        ctx_hits = hits[:MAX_HITS]
        ctx = build_context(ctx_hits) if ctx_hits else ""
        ans = answer(item["query"], hits, cfg, max_hits=MAX_HITS)
        elapsed_ms = (time.perf_counter() - t0) * 1000

        cites = parse_citations(ans)
        oob = [n for n in cites if n < 1 or n > len(ctx_hits)]
        cited_sources = [ctx_hits[n - 1]["source"] for n in cites if 1 <= n <= len(ctx_hits)]
        expected = item.get("expected") or []
        grounded = bool(set(cited_sources) & set(expected)) if expected else None
        refused = is_refusal(ans)
        score, reason = (-1, "skipped")
        if not args.no_judge:
            score, reason = judge(client, cfg.llm_model, item["query"], ans, ctx)

        rows.append(
            {
                **item,
                "answer": ans,
                "hits": [h["source"] for h in ctx_hits],
                "citations": cites,
                "citation_out_of_range": oob,
                "cited_sources": cited_sources,
                "citation_grounded": grounded,
                "refused": refused,
                "refusal_suspect": is_suspect_refusal(ans, cites),
                "judge_score": score,
                "judge_reason": reason,
                "latency_ms": round(elapsed_ms),
            }
        )
        # 每跑完一条就落盘：卡住/中断都能 --resume 接上
        RESULT_FILE.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8"
        )
        flag = "拒答" if refused else ("越界" if oob else "")
        print(
            f"[{i}/{len(items)}] {item['id']} {flag:<4} judge={score} {elapsed_ms:.0f}ms  "
            f"{item['query'][:34]}",
            flush=True,
        )

    RESULT_FILE.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8"
    )

    ans_rows = [r for r in rows if r["answerable"]]
    ref_rows = [r for r in rows if not r["answerable"]]
    lat = sorted(r["latency_ms"] for r in rows)
    p95 = lat[max(0, int(len(lat) * 0.95) - 1)] if lat else 0

    print("\n===== 生成层汇总 =====")
    print(f"样本：该答 {len(ans_rows)} 条 / 该拒答 {len(ref_rows)} 条")
    if ans_rows:
        grounded = sum(1 for r in ans_rows if r["citation_grounded"])
        oob = sum(1 for r in ans_rows if r["citation_out_of_range"])
        nocite = sum(1 for r in ans_rows if not r["citations"])
        said_no = sum(1 for r in ans_rows if r["refused"])
        suspect = sum(1 for r in ans_rows if "refusal_suspect" in r and r["refusal_suspect"])
        with_ctx = sum(
            1
            for r in ans_rows
            if r.get("refusal_suspect") and set(r["hits"]) & set(r.get("expected") or [])
        )
        print(f"引用落到期望文档   {grounded}/{len(ans_rows)} = {pct(grounded, len(ans_rows))}")
        print(f"引用编号越界（编编号） {oob}/{len(ans_rows)} = {pct(oob, len(ans_rows))}")
        print(f"完全没标引用       {nocite}/{len(ans_rows)} = {pct(nocite, len(ans_rows))}")
        print(
            f"出现「没找到」表述   {said_no}/{len(ans_rows)} = {pct(said_no, len(ans_rows))}"
            f"　其中疑似完全拒答 {suspect}（上下文里其实有答案的 {with_ctx} 条 = 真误拒）"
        )
        print("  ⚠️ 前两列是字符串层面的候选，逐条要看：主问题答了只是抱怨某个子问题缺，不算拒答")
    if ref_rows:
        refuse = sum(1 for r in ref_rows if r["refused"])
        print(f"该拒答时出现拒答表述 {refuse}/{len(ref_rows)} = {pct(refuse, len(ref_rows))}")
        for r in ref_rows:
            if not r["refused"]:
                print(f"  ⚠️ 没拒答：{r['id']} {r['query'][:36]}")
    scored = [r["judge_score"] for r in rows if r["judge_score"] >= 0]
    if scored:
        print(
            f"judge：均分 {sum(scored) / len(scored):.2f}　"
            f"2 分 {scored.count(2)}　1 分 {scored.count(1)}　0 分 {scored.count(0)}　"
            f"解析失败 {len(rows) - len(scored)}"
        )
    print(f"端到端耗时：平均 {sum(lat) / len(lat):.0f}ms　P95 {p95}ms")

    # 人工抽检清单：20% 该答 + 全部该拒答，判断列留空
    sample = ans_rows[: max(1, len(ans_rows) // 5)] + ref_rows
    lines = ["# 生成层抽检清单", "", "判定列填：对 / 部分 / 错（编造）。judge 判错时记下它错在哪。", ""]
    for r in sample:
        lines += [
            f"## {r['id']}　{r['query']}",
            "",
            f"- 期望来源：{', '.join(r.get('expected') or ['（该拒答）'])}",
            f"- 实际命中：{', '.join(r['hits'])}",
            f"- judge：{r['judge_score']}　{r['judge_reason']}",
            f"- 拒答：{'是' if r['refused'] else '否'}　引用越界：{r['citation_out_of_range'] or '无'}",
            "",
            "```",
            r["answer"][:600],
            "```",
            "",
            "- 我的判定：",
            "",
        ]
    REVIEW_FILE.parent.mkdir(parents=True, exist_ok=True)
    REVIEW_FILE.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n逐条明细：{RESULT_FILE}\n抽检清单：{REVIEW_FILE}")


if __name__ == "__main__":
    main()
