> 状态：**现行**（2026-11-29，已接真模型出第一批基线）。

# AGENTS.md · pass-up.agent

面向 AI 编码助手的红线。判据和数字的权威在笔记仓 `cqlql-notes.learning`
（`D:\_work\cqlql-notes-branches\cqlql-notes.learning`）的 `cards/02-agent/` 与 `实验台账.md` §4，
本文件只写「每次动代码都要遵守」的东西，不复述原理。这两个路径不在本仓，也不在 `pass-up` 树下。

| | |
| :--- | :--- |
| **这个域是什么** | PassUp 面试复盘 Agent：三工具 + ReAct 循环 + 失败处理，独立仓、独立部署 |
| **不是什么** | 不重写面试 / 题库业务；不做 pass-up 后端；不接 RAG（notes-rag 在另一个仓） |
| **最硬的一条约束** | **到上限永远降级返回部分答案，不抛异常、不给用户 500** |
| **数字落点** | `cqlql-notes.learning/实验台账.md` §4（轮次分布 / 选对率 / 死循环次数 / 描述改动前后） |
| **数据源** | `DATA_SOURCE=fake`（读 `data/fake/*.json`，离线）/ `api`（`PassUpApiStore` 走真接口，`PASS_UP_API_BASE` + `PASS_UP_TOKEN`） |
| **选对率怎么量** | `python scripts/eval_agent.py --provider doubao` 跑 `data/eval/tool-routing-v1.jsonl` 的 24 条，口径见同名 md |
| **现在能证明什么** | 循环、防护、回填、真模型选型都对得上；**真后端还没联调**，所以「真实数据上跑过」不能说 |

## 1. 依赖方向

```
features（prompt / 场景文案）
    │
capabilities（agent loop / tools / llm 契约）
    │
adapters（fake / openai_compat）
    │
config（settings + container，唯一 import adapters 的地方）
```

- `capabilities` 与 `features` **不许直接 import adapters**，也不许 import `httpx`。
- 两个入口都在最外层：`cli.py` 与 `web/server.py`，**只有它们可以 import `config.container`**。
- 新增供应商：只加 `adapters/*` + 在 `config/container.py` 里选，循环层零改动。
- 不 import `pass-up.ai` / `pass-up.backend` 的代码。跨仓只走 HTTP，地址放 `PASS_UP_API_BASE`。

## 2. 红线

1. **上限是代码硬约束，不是 prompt 建议**：`max_rounds` / `max_repeats` / `total_timeout`
   只能来自 `config.settings`，不许在循环或工具里再写死一份，也不许只写进 system prompt 指望模型自觉。
2. **到上限降级**：`_degrade()` 必须给「已查到什么 + 缺什么」，不许 `raise` 到 CLI 变红。
   新增停止原因时，`_STOP_TEXT` 和 CLI 的 `_REASON_TEXT` 两处都要补。
   聊天页的 `on_step` 回调由 `_emit()` 兜住异常（SSE 断线不许算任务失败），别把它挪进失败判定。
3. **错误回给模型的形态固定**：`{"ok": false, "error_type", "message", "suggestion"}`。
   堆栈只进日志（`logger.exception`），不许塞进 tool message。
4. **工具描述是实验变量**：改 `name` / `description` / `parameters` 前先想清楚要量什么；
   改完必须跑同一批标注任务，before/after 记台账 §4，**不要凭感觉说「变准了」**。
   schema 必须 `additionalProperties: false`，必填字段给例子（ID 长什么样、枚举有哪些）。
5. **重复调用三层防护缺一不可**：空结果在工具返回值里显式标注「已查询，无记录，不要重复查询」；
   循环里按 `(name, 参数 JSON)` 计数拦停；system prompt 里写一句就够，别指望它兜底。
6. **离线可用是回归底线**：任何改动后 `uv run pytest -q` + `uv run ruff check .` 全绿，
   且 `uv run python -m app` 能跑完 4 轮。`fake` provider 不许删、不许依赖网络。
7. **三个工具只换数据源，不换签名**：接真接口时只换 `InterviewStore` 实现（`FakeStore` / `PassUpApiStore`），
   `description` 与参数保持稳定，否则工具选对率的前后对比就失去意义。
   ⚠️ **「稳定」不等于把 fixture 的取值格式写进描述**：2026-11-29 真联调发现描述里写着
   「面试 ID，形如 `itv_20261118_01`」，而真库 id 是自增数字 —— 模型据此判定用户给的 id 不合法，
   24 条里 8 条直接零调用反问。**示例值要么与数据源无关（「来自面试列表页」），要么由适配器注入。**
8. 🔴 **真模型评测必须串行、必设超时、必须每条落盘**：火山方舟这个 key 有 QPS 限制与总量上限
   （并行会全 429、跑满会 `SetLimitExceeded`）；`openai` 默认 600s 超时会让一条卡半小时，整轮白跑。
   参考实现见 `scripts/eval_agent.py`（429 退避 + 单事件循环）与 `rag/scripts/eval_gen.py`（`--resume`）。
9. **限流不算模型错**：`stop_reason=provider_error` 的条目要么退避重试，要么标掉，
   **不许混进选对率的分母**。

## 3. 运行与验证

```bash
uv sync
uv run python -m app                 # 离线 4 轮：查记录 -> 题库 -> 建议 -> 结论
uv run python -m app --max-rounds 2  # 演示降级：部分答案 + 缺什么
uv run python -m app.web.server      # 聊天页 http://127.0.0.1:8100（--provider/--data-source/--max-rounds 可覆盖）
uv run pytest -q                     # 29 个离线用例（含真接口契约、SSE 事件顺序）
uv run ruff check .                  # E,F,I,UP,B / line-length 100

# 真模型选对率（24 条，串行跑，别和别的评测同时打）
uv run python scripts/eval_agent.py --provider deepseek                          # fixture 数据源
uv run python scripts/eval_agent.py --provider deepseek --limit 4                # 冒烟
uv run python scripts/eval_agent.py --provider deepseek \
  --tasks data/eval/tool-routing-v1-api.jsonl --suffix api                       # 真后端数据源
```

- 换真模型：`.env` 里改 `LLM_PROVIDER=doubao|deepseek|vllm`，密钥只放 `.env`（已 gitignore）。
- 新增测试优先覆盖**防护**（重复、未知工具、缺参、超时/降级），而不是再测一遍 happy path。
- 聊天页动了 `web/index.html`：起服务无头截一张图目视（空态 + 一次完整对话 + 降级态）；
  动了 SSE 协议就同步 `tests/test_web_server.py` 的事件顺序断言。

### 3.1 真后端联调（2026-11-29 跑通，`pass-up.backend`）

```bash
# 1) 起依赖（本仓库不做编排，直接在 backend 仓按 README 走）
cd D:/_work/pass-up/pass-up.backend
docker run -d --name passup-pg -e POSTGRES_DB=pass_up_dev -e POSTGRES_USER=postgres \
  -e POSTGRES_PASSWORD=<docker/.env 里的 SPRING_DATASOURCE_PASSWORD> -p 5432:5432 postgres:18
docker run -d --name passup-redis -p 6379:6379 redis:7 redis-server --appendonly yes
./mvnw -B -s docker/maven-settings.xml -DskipTests package     # Java 25，首次拉依赖约 1~2 分钟
# 2) 带环境变量启动（docker/.env 是 CRLF，必须剥 \r，见 backend/docs/local-dev.md §1.3）
bash .tmp-run.sh            # = 逐行 export docker/.env + java -jar target/app.jar
# 3) 登录拿 token（15 分钟过期，长跑前重取）
curl -s -X POST http://localhost:8005/api/web/auth/login \
  -H 'Content-Type: application/json' -d '{"username":"admin","password":"<ADMIN_DEFAULT_PASSWORD>"}'
# 4) 指向真数据源
#    .env: DATA_SOURCE=api / PASS_UP_API_BASE=http://127.0.0.1:8005/api / PASS_UP_TOKEN=<token>
```

**三条与 fixture 不同的硬事实**（代码已按此适配，别改回去）：

| 事实 | 后果 |
| :--- | :--- |
| 端口 **8005**、所有接口在 **`/api`** 下 | 早先默认写的 `8080/api` 打不通 |
| 「不存在」是 **HTTP 200 + code `40060`** | 当 `ToolError` 处理会让 `has_interview` 抛异常，模型以为后端挂了 |
| 题库 `knowledgePoint` 是**考点编码**（`DATA.AVERAGE.MIX`），`keyword` 只搜 `content/focus/explain` | 直接发「资料分析」搜不到任何东西，必须走编码前缀过滤 |

⚠️ **数据要自己种**：Flyway 只建表。`AI 面试` 三张表在空库里是空的，用 app 接口建场次
（`POST /api/ai-interview/sessions` → `POST /api/ai-interview/answers` × N → `POST .../score`）就能拿到真记录；
题库走 admin 接口。种出来的三场准确率 50% / 25% / 38%，只用于让工具拿到非空数据，不作为结论。

## 4. 阶段验收（面试要能现场演示）

- [ ] 一次完整的多轮工具调用（现在 fake 已能演，真模型待接）
- [ ] 一个「工具描述改一句话 → 选对率从 a/b 到 c/d」的真实例子（台账 §4）
- [ ] Agent 跑飞的两种表现 + 对应防护（轮次上限 / 重复拦截 / 降级）

## 5. 变更清单

动了循环、工具 schema、或降级文案：跑测试 → 跑一次真模型（有 key 的话）→ 记台账 → 回来改本文件。
顺序反了会出现「红线说 A、代码是 B」，而 AI 只信 AGENTS。

## 6. 真联调结论（2026-11-29，真后端 + 真模型）

数字全在 `cqlql-notes.learning/实验台账.md` §4.4；这里只留**结论与缺口**。

- **联调本身是值的**：契约测试（MockTransport）全绿的三处映射，一接真后端就错 ——
  `40060` 不存在码、`knowledgePoint` 单值当列表、`weakestType` 未解锁时为 null（真薄弱信息在
  `choiceStats`）。已修，并各补一条契约测试（22 个用例）。
- **换数据源后选对率从 19/19 掉到 11/19**：8 条失败里 7 条是同一个原因 ——
  用户说「第 2 场」，而**没有列表工具**，模型无法把序号映射到 id，于是反问。
  同一个指代在不同措辞下行为还不一致（「复盘第 2 场」会调，「第 2 场里哪几道题弱」不调）。
- **这是产品缺口，不是模型缺陷**：修法是加第 4 个工具 `list_interviews`
  （后端 `GET /api/ai-interview/sessions` 已返回 `sessionId / finishedAt / accuracy`），
  代价是工具集与标注集都要重标（现在 B8/C6/D3 的期望是「零调用」）。
  没做，因为「加工具」不是单变量 —— 要先改判分口径，再谈提升。
