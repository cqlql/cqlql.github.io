"""Agent 选对率评测：跑 `data/eval/tool-routing-v1.jsonl`，按 v1 的判分口径出三个率。

    python scripts/eval_agent.py                    # 用 .env 的 provider / 数据源
    python scripts/eval_agent.py --provider doubao
    python scripts/eval_agent.py --limit 4          # 冒烟（只跑 A 类）

判分口径与人工标注集同源，见 `data/eval/tool-routing-v1.md`：

| 指标 | 分母 | 判据 |
| :--- | :--- | :--- |
| 工具选中率 | 19 | **首个**工具与期望一致 |
| 该不该调 | 5 | 该直接回答的 5 条里，确实没调工具 |
| 参数正确率 | 19 | 首个工具的关键参数与期望一致（ID 精确 / tags 含 / difficulty / 个数） |

「首个工具」只判第一次调用；后续顺序错、该停没停记在明细里，不混进选中率。

🔴 一次 `AgentLoop.run()` 就是一份全新上下文（messages 在 run 里新建），
所以 24 条可以同一个进程顺序跑；但**不能**每条各来一次 `asyncio.run()`：provider 里的
httpx.AsyncClient 绑在第一个事件循环上，跨循环复用会抛「Event loop is closed」，
表现为隔一条错一条，且错误信息与真实原因（限流 / 网络）难分辨。

🔴 火山方舟这个 key 有 QPS 限制：**别和别的评测同时打**（2026-11-29 两个评测并行时 24 条全 429）。
脚本对 429 做 5s/10s/20s 退避重试三次；仍失败就记 `provider_error`，不要当成模型选错。

输出 `data/eval/agent_results.jsonl`（逐条明细，判定列可人工复核）+ `.tmp/agent_review.md`。
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.fake import demo_script  # noqa: E402
from app.config.container import build_agent, build_provider  # noqa: E402
from app.config.settings import ROOT, load_settings  # noqa: E402

TASK_FILE = ROOT / "data" / "eval" / "tool-routing-v1.jsonl"
RESULT_FILE = ROOT / "data" / "eval" / "agent_results.jsonl"
REVIEW_FILE = ROOT / ".tmp" / "agent_review.md"


def _args_ok(first_args: dict, expected: dict) -> bool:
    """只判「关键参数」，不逐字段比 —— 多给的合理参数不算错。"""
    if not expected:
        return True
    if "interview_id" in expected:
        if first_args.get("interview_id") != expected["interview_id"]:
            return False
    if "interview_id_any" in expected:
        if first_args.get("interview_id") not in expected["interview_id_any"]:
            return False
    if "tags_any" in expected:
        tags = " ".join(str(t).lower() for t in (first_args.get("tags") or []))
        if not any(str(k).lower() in tags for k in expected["tags_any"]):
            return False
    if "tags_count" in expected:
        if len(first_args.get("tags") or []) != expected["tags_count"]:
            return False
    if "difficulty" in expected:
        if first_args.get("difficulty") != expected["difficulty"]:
            return False
    return True


def judge_row(row: dict, case: dict) -> dict:
    called = [s["tool"] for s in row["steps"] if not s["blocked"]]
    first = called[0] if called else None
    expect_first = case.get("expect_first")
    verdict: dict = {"called": called, "first": first}

    if expect_first is None:
        verdict["no_call_ok"] = not called
    else:
        verdict["first_ok"] = first == expect_first
        first_step = next(
            (s for s in row["steps"] if not s["blocked"] and s["tool"] == first), None
        )
        verdict["args_ok"] = bool(
            first_step
            and first == expect_first
            and _args_ok(first_step["arguments"], case.get("expect_args") or {})
        )
    verdict["ok"] = all(v for k, v in verdict.items() if k.endswith("_ok"))
    return verdict


async def _run_with_backoff(agent, task: str, delays=(5, 10, 20)):
    """限流退避：429 不是模型选错，不能记进选对率。

    循环层把 provider 异常统一降级成 `stop_reason=provider_error`（不抛给你），
    所以重试判据是 stop_reason，不是异常类型。
    """
    result = await agent.run(task)
    for delay in delays:
        if result.stop_reason != "provider_error":
            return result
        await asyncio.sleep(delay)
        result = await agent.run(task)
    return result


async def _run_all(agent, cases: list[dict]) -> list[dict]:
    rows = []
    for case in cases:
        t0 = time.perf_counter()
        result = await _run_with_backoff(agent, case["task"])
        elapsed = (time.perf_counter() - t0) * 1000
        row = {
            "id": case["id"],
            "task": case["task"],
            "rounds": result.rounds,
            "stop_reason": result.stop_reason,
            "tool_calls": result.tool_calls,
            "blocked": sum(1 for s in result.steps if s.blocked),
            "failed_calls": result.failed_calls,
            "steps": [
                {
                    "round": s.round,
                    "tool": s.tool,
                    "arguments": s.arguments,
                    "ok": s.ok,
                    "blocked": s.blocked,
                    "output": s.output[:300],
                }
                for s in result.steps
            ],
            "answer": result.answer,
            "elapsed_ms": round(elapsed),
        }
        row["verdict"] = judge_row(row, case)
        rows.append(row)
        print(
            f"{'✅' if row['verdict']['ok'] else '❌'} {case['id']} 轮次 {result.rounds} "
            f"调用 {row['verdict']['called'] or '无'}　{elapsed:.0f}ms　{result.stop_reason}"
        )
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Agent 选对率评测（tool-routing v1）")
    parser.add_argument("--provider", choices=["fake", "doubao", "deepseek", "vllm"])
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--max-rounds", type=int, default=0)
    parser.add_argument(
        "--tasks",
        default=str(TASK_FILE),
        help="任务集 jsonl，默认 tool-routing-v1.jsonl（fixture 口径）",
    )
    parser.add_argument(
        "--suffix",
        default="",
        help="结果文件后缀，如 api → agent_results_api.jsonl，别覆盖基线",
    )
    args = parser.parse_args()

    settings = load_settings()
    overrides = {}
    if args.provider:
        overrides["provider"] = args.provider
    if args.max_rounds:
        overrides["max_rounds"] = args.max_rounds
    if overrides:
        settings = dataclasses.replace(settings, **overrides)

    cases = [
        json.loads(line)
        for line in Path(args.tasks).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if args.limit:
        cases = cases[: args.limit]
    result_file = RESULT_FILE.with_name(
        f"agent_results_{args.suffix}.jsonl" if args.suffix else RESULT_FILE.name
    )

    provider = build_provider(settings, demo_script("itv_20261118_01"))
    agent = build_agent(settings, provider)

    print(
        f"provider={settings.provider}　data_source={settings.data_source}　"
        f"max_rounds={settings.max_rounds}　任务 {len(cases)} 条"
    )

    rows = asyncio.run(_run_all(agent, cases))
    result_file.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8"
    )

    first_rows = [r for r in rows if "first_ok" in r["verdict"]]
    none_rows = [r for r in rows if "no_call_ok" in r["verdict"]]
    rounds = [r["rounds"] for r in rows]
    lat = [r["elapsed_ms"] for r in rows]
    reasons: dict[str, int] = {}
    for r in rows:
        reasons[r["stop_reason"]] = reasons.get(r["stop_reason"], 0) + 1

    def rate(part: int, total: int) -> str:
        return f"{part}/{total} = {part / total:.2f}" if total else "—"

    print("\n===== 汇总（口径同 tool-routing-v1.md）=====")
    print(
        f"工具选中率　　"
        f"{rate(sum(1 for r in first_rows if r['verdict']['first_ok']), len(first_rows))}"
    )
    print(
        f"该不该调　　　"
        f"{rate(sum(1 for r in none_rows if r['verdict']['no_call_ok']), len(none_rows))}"
    )
    print(
        f"参数正确率　　"
        f"{rate(sum(1 for r in first_rows if r['verdict']['args_ok']), len(first_rows))}"
    )
    print(f"整条全对　　　{rate(sum(1 for r in rows if r['verdict']['ok']), len(rows))}")
    print(f"平均轮次 {sum(rounds) / len(rounds):.2f}　最大 {max(rounds)}")
    print(f"停止原因 {reasons}")
    print(
        f"防护触发：blocked {sum(r['blocked'] for r in rows)} 次"
        f"　repeat_guard {reasons.get('repeat_guard', 0)} 条"
        f"　timeout {reasons.get('timeout', 0)} 条"
    )
    print(f"平均耗时 {sum(lat) / len(lat):.0f}ms　最慢 {max(lat)}ms")

    lines = ["# Agent 抽检清单（tool-routing v1）", "", "判定列留空，人工过一遍再谈结论。", ""]
    for r in rows:
        lines += [
            f"## {r['id']}　{r['task']}",
            "",
            f"- 调用：{r['verdict']['called'] or '（未调用）'}"
            f"　轮次 {r['rounds']}　{r['stop_reason']}",
            f"- 自动判定：{'对' if r['verdict']['ok'] else '错'}　{r['verdict']}",
            "",
            "```",
            r["answer"][:400],
            "```",
            "",
            "- 我的判定：",
            "",
        ]
    review_file = REVIEW_FILE.with_name(
        f"agent_review_{args.suffix}.md" if args.suffix else REVIEW_FILE.name
    )
    review_file.parent.mkdir(parents=True, exist_ok=True)
    review_file.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n逐条明细：{result_file}\n抽检清单：{review_file}")


if __name__ == "__main__":
    main()
