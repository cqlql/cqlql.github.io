> 状态：**现行**（2026-11-09）

# 评测口径与实验纪律

> 只写「怎么量、量什么、数字记哪」。🔴 **本仓不存实测数字**，权威在 `learning/实验台账.md`。
> 总体方案与技术决策见 [`rag-solution.md`](rag-solution.md)；链路实现判据见 [`rag-pipeline.md`](rag-pipeline.md)；
> JD 覆盖矩阵与排期见 [`roadmap.md`](roadmap.md)。

---

## 1. 评估集（契约）

生产方是代码，**唯一权威在 `scripts/evaluate.py` 的模块 docstring**，活样例是
`data/eval/queries.example.jsonl`。本文不复制 schema（`query` / `expected` 字段定义、命中判定公式）。

- 真实评估集是 `data/eval/queries.jsonl`：**从 example 复制而来、要提交**；当前 50 条为 AI 代标，待人工复核。
  `evaluate.py` 找不到它会直接 `SystemExit`。
- 🔴 example 里两条是**占位示例**，标之前先删掉，否则跑出来的数字是假的。
- 🔴 query 按「**你会怎么问**」写，不按文档标题写；后者会让 recall 虚高。
- `expected` 是相对 `CORPUS_DIR` 的路径，一个问题在多个文件里有答案就写多个。
- 命中判定依赖 `Chunk.source` 的格式（相对语料根的 posix 路径）；改切分时别动它，理由见 `rag-pipeline.md` §4。
- 标 50 条大概 1 小时，这 1 小时是后面所有优化对比的前提。
- 🔴 **评估集先于优化，且换集等于换标准**：12 条试水集曾让 fixed 侧全满分、误判 heading 掉点；
  补到 50 条（新增题字面 bigram 重合度 0.023）后结论反转（见 `learning/实验台账.md` §0.5）。
  标 query 要按「你会怎么问」写、故意避开标题术语，并保留跨文件、答案分散的难题；
  换评估集后两种策略必须用新集各量一次，**旧数字作废**。

---

## 2. 指标口径

| 指标 | 从哪来 | 口径与边界 |
| :--- | :--- | :--- |
| `recall@k` | `scripts/evaluate.py` | 命中条数 / 总条数；命中 = 返回的 k 条里任意一条 `source` 落在 `expected` |
| `MRR` | 同上 | 首个命中名次取倒数后求平均，衡量「排得靠不靠前」 |
| 检索 P95 | 同上 | 逐条 query 的检索耗时排序取分位；**50 条样本的分位分辨率有限**，别拿它当生产 SLA |
| 端到端响应 | `cli.py` 打印 | 分「加载 / 检索 / 生成」三段；加载含模型初始化，🔴 别把冷启动混进检索 P95 |
| 建索引 / 写入耗时 | `scripts/ingest.py` 打印 | 只在 pg 后端有；numpy 版不建索引，耗时记 0 |

🔴 **`recall@5` 是检索层指标，不是端到端指标**。`evaluate.py` 直接复用 `retriever`，不经过生成层。
「回答对不对 / 有没有编 / 该拒答时拒答了吗」由 `scripts/eval_gen.py` 量，口径见 §2.1；
两者**不许互相替代**，也不许把 recall 写成「答案正确率」。

### 2.1 生成层指标（`scripts/eval_gen.py`）

评估集 `data/eval/gen_queries.jsonl`：**该答 50 条**（复用 `queries.jsonl` 的 query 与 expected）
+**该拒答 10 条**（语料里确实没有的主题，逐条 grep 过没命中）。

| 指标 | 怎么算 | 边界 |
| :--- | :--- | :--- |
| 引用越界 | 答案里 `[n]` 的 n 超出送进 prompt 的资料条数 | 说明模型自己编了编号；分母是该答条数 |
| 引用命中 | 答案的 `[n]` 解析回命中块，任一块 `source` 落在 `expected` | 只证明「引到了对的文件」，不证明「引的是对的那段」 |
| 误拒答 | 该答的题里回答了「笔记里没找到」 | 与下面的拒答率是一对，别只看一边 |
| 拒答率 | 该拒答的题里明确拒答的占比 | 没拒答的那几条要人工看是不是编了 |
| judge 分 | 同一模型按「是否由资料支撑」打 0/1/2，temperature=0 | **主观分，只作参考**；一致率要人工抽检（脚本输出 `.tmp/gen_review.md`），没抽检前不许写进结论 |
| 端到端耗时 | 检索 + 生成，逐条计 | 含模型首字延迟；不含模型加载 |

🔴 **judge 与被评的是同一个模型**，这是已知局限：它对自己风格的答案更宽松。所以 judge 分只能
用来看趋势，最终结论以人工抽检的一致率为准。

---

## 3. 目标与简历口径

| 指标 | baseline | 目标 | 状态 |
| :--- | :--- | :--- | :--- |
| recall@5 | 50 条集已测，见 `learning/实验台账.md` §1 | ≥ 0.80 | ✅ 检索层目标已达 |
| chunk size 对照 | 三组已测（§1） | 能回答「为什么是这个数」 | ✅ 已测；结论是「差异在噪声内、不改默认」 |
| rerank 增益 | 见 `learning/实验台账.md` §2.2 | ≥ +10 个百分点 | ☐ 未证明净收益，默认关 |
| 端到端响应 | 见 `learning/实验台账.md` §5 | < 5s | ⚠️ 平均 3.0s 达标、P95 6.4s 超 |
| 生成层引用 / 拒答 | 同上 §5 | 引用命中 ≥0.8、该拒必拒 | ✅ 引用 0.86、越界 0、该拒 10/10 |
| 评估集 | 检索 50 条 + 生成 60 条（AI 代标） | 人工标注 | ⚠️ 结构全有效、标注未复核 |

**简历上要能写出这一行**：

> 为个人笔记站（613 篇）构建 RAG 问答：标题感知切分 + bge-m3 向量召回 +
> bge-reranker 精排，recall@5 由 x 提升至 y，端到端 P95 z s

🔴 上面是**待填模板，不是成果**：`x` 是占位符，不是实测值。
每个数字都必须能在 `learning/实验台账.md` 里找到「怎么来的」，否则不许填进简历。

---

## 4. 实验命令与对照纪律

```bash
# 0. 评估集：复制 → 删占位 → 人工标 50 条
cp data/eval/queries.example.jsonl data/eval/queries.jsonl
# 0b. 重标 / 替换 query 后必须重跑一次 baseline：分母变了，旧数字作废（见纪律 5）

# 1. numpy 基准（先量 baseline，再动代码）
uv run python scripts/ingest.py
uv run python scripts/evaluate.py

# 1b. 切分策略对比：.env 改 CHUNK_STRATEGY=heading → 重跑 1 的两条，评估集不动
#     唯一变量是策略；确认 evaluate.py 打印的 strategy 已变，否则量的是旧索引

# 1c. rerank 对比：不重建索引，.env 改 RERANK_ENABLED=false 量一次 → 改 true 再量一次
#     唯一变量是这一行；evaluate.py 会打印「rerank 开/关 + 粗召回 top-N」

# 1d. 短 section 合并对比：.env 改 MERGE_MIN_CHARS=0 → 重建索引 + 量一次 → 改 120 再重建再量
#     合并动了切分，所以两侧都要 ingest.py；只改这一行，代码与评估集不动

# 2. pgvector 对比（仅做对比实验时起容器，端口 5433）
docker compose up -d
uv run python scripts/ingest.py --backend pg --index hnsw
uv run python scripts/evaluate.py --backend pg
uv run python scripts/ingest.py --backend pg --index ivfflat --lists 100
uv run python scripts/evaluate.py --backend pg

# 3. 最短冒烟：肉眼确认命中的是真笔记、不是 front matter 碎片
uv run python -m notes_rag.cli "rerank 为什么要对 top-20 做" --show-chunks
```

> ⚠️ 本机按 `../AGENTS.md` §4 装了本地 CUDA torch 时，上面所有 `uv run` 都要写成 `uv run --no-sync`，
> 否则 `uv sync` 会把 torch 还原成 CPU 版。判据与重装命令只写在 AGENTS，这里不复制。

五条对照纪律：

1. 🔴 **同一份 `queries.jsonl`**：numpy 与 pg、改前与改后都用它，否则比的是两套标准，数字没意义。
2. 🔴 **每次只改一处**，前后各量一次；用到的参数（`.env` 或命令行 flag）要能复现，别只记结果数字。
3. 🔴 **改切分 / 换模型先重建索引**，两个后端都要重建；详见 `rag-pipeline.md` §4、§5。
   rerank 是例外：它只改排序、不动索引，所以两边都不重建。
4. `ingest.py --backend pg` 与 `evaluate.py --backend pg` **成对跑**，只跑其中一个没有可比数字。
5. 🔴 **语料变了就不是同一套标准**：`expected` 失效的 query 会让上限低于 1（`evaluate.py` 会打印），
   这时先重建索引 + 重标那几条，再谈「涨了还是跌了」。**替换 query 也算换标准**：
   换完先重跑一遍 baseline 并记台账，替换前的数字作废，不许拿来和替换后比。

**再进一步（面试加分项）**：把 `hnsw.ef_search` 调到 40 / 100 / 200 三档，各量一次 recall 与延迟，
用来回答「ef_search 调大有什么代价」。调用入口是 `PgVectorStore.set_ef_search()`，
🔴 目前没有 CLI flag，写一次性脚本（放 `.tmp/`，已 gitignore）调它即可，**别改 `store_pg.py` 的默认值**。
它是 session 级 `SET`，换连接要重设。

对比维度固定为：**建索引耗时 / 查询 P95 / recall@5**。这三项数字填进 `learning/实验台账.md`，本仓不放表格副本。

---

## 5. 数字落在哪

- 唯一落点：`learning/实验台账.md`（`cqlql-notes` 仓库 `learning` 分支）。
  切分参数、rerank 前后、召回失败案例都在那边；本仓文档只放指针，不复述数字。
- 召回失败案例的逐条分析也记在台账：`evaluate.py --max-miss` 会打印期望与实际返回的 source，
  按「切分切断 / 表述差异 / 关键词漏召」归类。面试问「遇到过什么问题」，答案在那边。

> ✅ **旧指针已统一**：源码 / 脚本注释里写「`llm-learning/实验台账.md` 第 N 节」的地方
> 已全部改成 `learning/实验台账.md`（不带节号），台账在 `learning` 分支新增「RAG 检索层」一节承接这些数字。
> 以台账实际章节为准，**本仓不复制节号、不复制数字**。
