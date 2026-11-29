# pass-up.agent

PassUp 的面试复盘 Agent：**Function Calling + 多工具编排 + 失败处理**。
这是 notes-rag 之后单独开的项目，不塞进笔记仓库，也不改 `pass-up.ai` 的业务代码。

> 状态：**真后端已联调**（2026-11-29）。三个工具的数据源抽成 `InterviewStore`：
> `fake` 读 `data/fake/`（离线可复现），`api` 打 `pass-up.backend`（8005，前缀 `/api`，真 PG 真数据）。
> 两套口径各有一条基线：fixture 选对率 19/19，**真后端 11/19** —— 差的 8 条全是「第 N 场」映射不了。
> 动 prompt / 描述 / 数据源之前，先看台账 §4.2 与 §4.4。

## 现在能做什么

- 一轮完整的「查记录 -> 找同类题 -> 生成建议 -> 给结论」离线跑通，不联网、不要密钥
- 四层硬约束：最大轮次、总超时、重复调用拦截、工具报错包装回填
- 到上限**降级给部分答案**，不抛异常给用户
- 22 个离线测试：正常链路、重复调用硬停、未知工具自纠、缺参数、轮次降级、空结果标注、
  序列化与坏 JSON、`.env` 读取与 shell 优先，以及真接口适配器的 429/401/404/超时/业务码、
  `40060` 不存在码、`choiceStats` 映射、考点编码前缀检索
- 真模型跑同一批 24 条任务，出「工具选中率 / 参数正确率 / 该不该调 / 平均轮次」四个数
- 本机聊天页：每一步工具调用、降级提示、多轮上下文都能在浏览器里看到（见下节）

```bash
uv sync
uv run python -m app                                    # 离线演示（默认 fake）
uv run python -m app "复盘 itv_20261118_01 这场面试"     # 同上，问题可以自己写
uv run python -m app --max-rounds 2                     # 演示「到轮次上限降级」
uv run pytest -q
uv run ruff check .
```

真实输出（`uv run python -m app`）：

```
provider=fake · max_rounds=5 · max_repeats=2 · timeout=60s

[1] get_interview_record({"interview_id": "itv_20261118_01"})  ok  0ms
    {"ok": true, "record": {"interview_id": "itv_20261118_01", "company": "某电商中台", ...
[2] search_question_bank({"tags": ["Spring 事务", "消息队列"], "difficulty": "any"})  ok  0ms
    {"ok": true, "items": [{"id": "q_001", "tags": ["spring", "事务"], ...
[3] generate_improvement({"interview_id": "itv_20261118_01", "topics": [...]})  ok  0ms
    {"ok": true, "interview_id": "itv_20261118_01", "suggestions": [...]

回答 · 4 轮 · 3 次工具调用 · 失败 0 · 正常结束
```

## 聊天页（本机演示）

```bash
uv run python -m app.web.server                        # http://127.0.0.1:8100，跟 .env 走
uv run python -m app.web.server --provider fake --data-source fake   # 纯离线
uv run python -m app.web.server --max-rounds 1         # 现场演示「到上限降级」
```

- 页面里能看到**每一步**：第几轮、调了哪个工具、参数、ok / error / 已拦截、耗时、返回全文（折叠）。
- 降级不是红屏：轮次上限 / 重复拦截 / 超时都会给「部分答案 + 缺什么」，页面用黄条标出来。
- 后端只有三个 SSE 事件：`step` → `answer` → `done`；出错走 `error`，**HTTP 状态码仍是 200**。
- 只用标准库，没加依赖；`ThreadingHTTPServer` 每请求一个线程，`asyncio.run` 跑一轮循环。
- 多轮上下文由浏览器带上来（最近 8 条，每条截 2000 字），服务端不存会话，刷新即清空。
- `?ask=...` 打开就跑一个问题，演示时直接甩链接：
  `http://127.0.0.1:8100/?ask=帮我复盘 itv_20261118_01 这场面试`

> fake 模式下回答是脚本化的（固定四轮），换不同问题也只是重放同一段链路；
> 要演示「该不该调工具」的差别，`--provider` 得换真模型。

## 接真接口

数据源与模型是两件事，分开配：

| 变量 | 值 | 说明 |
|---|---|---|
| `DATA_SOURCE` | `fake`（默认）/ `api` | 只换 `InterviewStore` 实现，**工具描述一行不动** |
| `PASS_UP_API_BASE` | `http://127.0.0.1:8005/api` | 真后端地址（`docker/.env` 的 `SERVER_PORT=8005`，接口都在 `/api` 下）；`PASS_UP_TOKEN` 要 `operation:ai-interview-bank:query` 权限才能查题库，且 **15 分钟过期** |

真接口的坑（都已适配，启动步骤见 `AGENTS.md` §3.1）：

> 🔴 **演示前先刷 token**：15 分钟就过期，过期后工具返回 `未登录或token已过期`（业务码不是 401），
> Agent 会把这句话原样告诉你而不是崩掉。登录命令见 `AGENTS.md` §3.1 第 3 步。

1. 题库只有 admin 接口，app 侧没有
2. 题库没有「难度」字段，`difficulty` 只能客户端过滤，过滤不到会显式告知
3. 逐题质量要解锁报告才有；**未解锁时 `weakestType` 是 null**，真薄弱信息在 `choiceStats`（按题型对错）
4. 后端「不存在」是 **HTTP 200 + code 40060**，不是 404 —— 当错误处理会让「查不到就反问」变成「接口炸了」
5. 题库考点是编码（`DATA.AVERAGE.MIX`），而 `keyword` 只搜 `content/focus/explain`
   → 中文大类（资料分析 / 数量关系）走「全量拉一次 + 编码前缀过滤」，否则一条都搜不到

契约测试用 `httpx.MockTransport` 回放响应形状，CI 里守住字段改名。但它**保不住真联调**：
2026-11-29 第一次接真后端，上面 3 / 4 / 5 三处映射当场全错。

## 量选对率

```bash
python scripts/eval_agent.py --provider deepseek            # fixture 数据源，24 条约 2 分钟
python scripts/eval_agent.py --provider deepseek --limit 4  # 冒烟
python scripts/eval_agent.py --provider deepseek \
  --tasks data/eval/tool-routing-v1-api.jsonl --suffix api  # 真后端口径，结果另存不覆盖基线
```

判分口径与人工标注集同源（`data/eval/tool-routing-v1.md`）：**首个**工具是否选中（分母 19）、
5 条「该直接回答」的有没有乱调、关键参数对不对。

两套任务集别混着比：`tool-routing-v1.jsonl` 用 fixture id（`itv_20261118_01`），
`tool-routing-v1-api.jsonl` 是真 id + 自然问法（「复盘第 2 场面试」）。

🔴 别和别的评测同时跑：这个 key 有 QPS 限制（并行全 429）和总量上限（跑满 `SetLimitExceeded`）。
脚本对 429 做 5/10/20 秒退避，仍然失败就记 `provider_error` —— **限流不进选对率的分母**。

## 换真模型

`cp .env.example .env`，改一行 `LLM_PROVIDER`：

| 值 | 要什么 | 说明 |
|---|---|---|
| `fake`（默认） | 无 | 脚本化，离线可复现 |
| `deepseek` | `DEEPSEEK_API_KEY` | 官方 API；**评测与聊天页现在用它**（豆包那个 key 常撞 429） |
| `doubao` | `DOUBAO_API_KEY` | 火山方舟 OpenAI 兼容接口 |
| `vllm` | 本地服务已起 | 和 `pass-up.ai` 共用同一台 vLLM 也行 |

四个供应商共用一个 `OpenAICompatProvider`，只差 base_url / 模型名 / 思考开关键名（vLLM 是
`chat_template_kwargs`，豆包是 `thinking.type`），翻译收在 adapter 里，循环层不感知。

> 换真模型后第一件事不是调 prompt，是**量工具选对率**：人工标 20~30 次调用，
> 再把某条 description 改一句话、重跑同一批任务。数字记 `cqlql-notes.learning/实验台账.md` §4（
> `D:\_work\cqlql-notes-branches\cqlql-notes.learning`），本仓不存数字。

## 目录

```
app/
├── cli.py                    # python -m app 入口
├── config/settings.py        # 只从环境变量读
├── config/container.py       # 唯一 import adapters 的地方（装配 DI）
├── capabilities/
│   ├── llm/contracts.py      # ChatMessage / ToolCall / LLMProvider 协议
│   ├── tools/registry.py     # 工具定义 + 顶层参数校验 + 错误包装
│   ├── tools/interview_tools.py   # 三个工具（只认 InterviewStore，不认数据源）
│   ├── tools/store.py        # InterviewStore 协议 + FakeStore
│   └── agent/loop.py         # ReAct 循环 + 四层硬约束 + 降级
├── adapters/
│   ├── fake.py               # 脚本化 provider + demo_script
│   ├── openai_compat.py      # 豆包 / vLLM 共用，OpenAI 兼容
│   └── passup_api.py         # 真接口数据源（detail + report + admin 题库）
├── web/server.py             # 聊天页后端：SSE + 静态页，只用标准库
├── web/index.html            # 单页聊天界面（无 CDN，双击/起服务都能开）
└── features/review/prompt.py # 复盘助手的 system prompt
data/fake/                    # interviews.json + question_bank.json
data/eval/tool-routing-v1.md  # 标注集说明书（判分口径）
data/eval/tool-routing-v1.jsonl  # 同一批 24 条，机器可读
scripts/eval_agent.py         # 真模型选对率评测
tests/                        # 19 个离线测试（含真接口契约）
```

## 下一步

1. **加第 4 个工具 `list_interviews`**（最高优先）：真后端下 8 条失败里 7 条是「第 2 场」这种序号
   映射不到 id —— 后端 `GET /api/ai-interview/sessions` 已经给出 `sessionId / finishedAt / accuracy`。
   动手前先重标：现在 B8/C6/D3 的期望是「零调用」，有了列表工具就该调。
2. **扩样本**：24 条只跑了一次，prompt 的 A/B 是 +3 条（12.5pp），要更稳就开 v2 标注集或重复三次取一致率。
3. **回填 `AGENT_MAX_ROUNDS`**：deepseek 上一条都没撞上限（doubao mini 撞 6 条）——
   这个值该按目标模型定，不能拍一个数当通用值。
4. 模型对比：同一批任务，豆包 vs deepseek vs 本地 Qwen3.5-4B，记准确率 / 延迟 / 成本（台账 §4 / §6）。
5. 加可观测：每轮的 token 用量、单工具重试次数、单任务成本上限。
6. 真后端的 token 15 分钟过期，长跑要加刷新：现在是「跑前登录一次」，任务集再大就得在适配器里加重登。
