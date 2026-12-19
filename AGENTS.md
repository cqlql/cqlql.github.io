# AGENTS.md

面向 AI 编码助手的项目指引。本项目是一个基于 VuePress 2（`vuepress-theme-hope` + Vite）构建的**个人开发笔记 / 知识库**静态站点。

## 项目概览

- **类型**：文档站点（VuePress 2 + vuepress-theme-hope），无后端业务代码。
- **包管理器**：`pnpm`（锁定版本 `pnpm@10.30.3`，见 `packageManager` 字段，勿用 npm/yarn）。
- **用途**：开发笔记、速查、学习积累，内容全部为 Markdown。

## 任务路由（先查这张表，别通读全文）

> 改什么 → 读哪几节 → 验到什么程度 → 交什么证据。表里没有的类型，按「改的是内容还是站点」自己判断。

| 改动类型 | 必读（只读这几节） | 验证 | 报告 |
| :--- | :--- | :--- | :--- |
| 加 / 改笔记（`docs/**/*.md`） | 「内容编写约定」 | L1 `pnpm run docs:dev` 目视该页 | 一行 |
| 改导航 / 主题 / 插件（`docs/.vuepress/`） | 「配置与自定义逻辑」+「内容编写约定」 | L1 `pnpm run docs:build` 通过 | 一行 |
| 加 / 换图标 | 「图标使用规范」 | L1 端点 200：`api.iconify.design/{prefix}/{name}.svg` | 一行 |
| 改规范母本（`docs/工程/`） | `工程/文档约定.md`（四问 + §七 执行清单） | L1 同步 `skills/` 副本，两边一致 | 一行 |
| 改 skill（`skills/*/SKILL.md`） | 对应母本 + `repo-bootstrap/SKILL.md` §6 写回协议 | L1 `references/evidence.md` 台账状态同步 | 一行 |
| 改本文件 / 目录结构 | 「笔记目录」+「注意事项」 | L1 `bash skills/repo-bootstrap/scripts/check-agents.sh .` | 一行 |

**三条使用规则**：①「必读」是下限，不确定就往上读一档；②「报告」写一行就真的一行；③ 命中两行以上取并集。

## 常用命令

```sh
pnpm i                 # 安装依赖
pnpm run docs:dev      # 本地开发（端口 3008）：vuepress-vite dev docs
pnpm run docs:build    # 构建产物到 docs/.vuepress/dist
pnpm run docs:clean-dev# 清缓存后启动开发服务
pnpm run docker        # 完整发布：确保容器在跑 + 构建 docs + 写入命名卷
pnpm run docker:sync   # 构建 docs 并把 dist 写入命名卷（不碰 nginx 容器）
pnpm run docs:update-package  # 升级 vuepress 相关依赖（vp-update）
```

> `pnpm run docker:sync` 依次执行：`pnpm run docs:build` → 用一个一次性容器把 `docs/.vuepress/dist` 拷进命名卷 `cqlql-notes-dist`（先清后拷），不重建、不重启 nginx 容器，内容进卷后即时生效。
> `pnpm run docker` = `docker-compose -f docker/docker-compose.yml up -d` + `pnpm run docker:sync`，仅在容器没跑或容器配置有变时才需要。对外暴露 `10010:80`。
> nginx 的 `/usr/share/nginx/html` 挂的是**命名卷** `cqlql-notes-dist`（数据位于 WSL2 的 ext4），不经过 Windows 绑定挂载，避免逐请求跨系统读文件的 IO 损耗。
> 因为内容直接写进卷，**不需要重建 nginx 容器**，拷贝完成后即时生效；同步耗时（约 30s，取决于文件数）期间不中断服务。

## 目录结构

```
docs/                      # 主内容目录（被 config.ts 加载）
  README.md                # 首页（使用 <HomeView> 组件）
  .vuepress/               # 站点配置与自定义逻辑
  # ===== 笔记分类目录（共 611 篇） =====
  前端/                     # 前端技术栈笔记（约 290 篇）
  后端/                     # 后端技术栈笔记（约 225 篇）
  linux/                    # Linux 运维笔记
  ai/                       # AI 相关笔记
  工程/                     # 跨项目工程约定（规范 / 模板）+ 实现手册/（通用施工图）
  其他/                     # 杂项（终端、vscode、数学、调试、git 等）
docs-other/                # 另一内容源（theme.ts 中 docsDir 指向此处）
skills/                    # 可移植的 AI skill（每目录一个 SKILL.md；不进站点构建）
docker-compose.yml
```

> `skills/` 是给 AI 会话用的执行版，与 `docs/工程/` 的母本一一对应：母本保留判据、
> 机制选型与决策理由，skill 保留施工步骤与验收。改通用条款时两边同步。

## 笔记目录结构（docs/）

所有笔记按技术域分目录存放，目录即导航结构。新增笔记时优先放入对应分类目录。

### `后端/`（约 225 篇）

`java/`、`dotnet/`、`数据库/`（mysql / postgresql / redis）、`云原生 (Cloud Native)/`（docker / k3s / SpringCloud）、
`devops/`（ci-cd、observability）、`python/`、`go/`、`存储/`、`架构设计/`、`权限系统/`、`认证与授权/`。

### `前端/`（约 290 篇）

`js/`、`ts/`、`css/`、`html/`、`svg/`、`web-api/`；`vue/`、`react/`、`nodejs/`；
`构建工具/`（webpack / vite / rollup / gulp / babel / eslint / prettier）、`electron/`、`taro/`、`wechat/`、`测试/`。
分层规范见 `前端目录结构规划.md`，坑点见 `踩坑记录.md`。

### `linux/`
`网络/`（SSH/scp、静态 IP、代理、诊断）、磁盘测速、解压缩、进程管理、`apt` 包管理与换源、`find` 查找、shell 快捷键、`systemctl`、`journalctl`、LVM 磁盘分区、WSL 安装等。

### `ai/`
`框架与协议.md`、`AI方案与平台.md`、`AI工具.md`、`AI实时语音.md`。

### 项目方案文档（不在本站）

具体项目的方案 / 实施文档放**项目仓自己的 `docs/`**（如 `pass-up.backend/docs/`、`pass-up.frontend-mp/docs/`），
本站只保留通用规范，不再放项目副本（原因见 `工程/文档约定.md`）。原 `项目/面试助手/` 已于 2026-11-18 迁回各业务仓。

### `工程/`（母本所在；改这里必须连带 `skills/`）

| 母本 | 讲什么 | 各仓实例 / 执行版 |
| :--- | :--- | :--- |
| `文档约定.md` | 四问、命名、状态行、索引、**§七 执行清单** | `docs/doc-conventions.md` |
| `AGENTS模板.md` | 骨架 + 三问过滤 + 220 行 / 13KB 硬指标 | `assets/AGENTS-template.md` |
| `目录结构规范.md` | 按能力切、依赖方向、feature 职责 | `references/directory.md` |
| `代码设计规范.md` | 职责边界、状态机、事务幂等、抽象时机 | `docs/code-design.md` |
| `代码验证规范.md` | L1~L4 定级、单测/集成/并发、报告五态 | `docs/code-validation.md` |
| `SQL与ORM规范.md` | 查询、索引、分页、并发、验证闭环 | `docs/sql-orm.md` |
| `单文件原型分区锚点约定.md` | 长原型 `@section` 锚点 | `skills/single-file-prototype/` |
| `系统走查与评估维度.md` | 系统级评审的 5 个核心 + 6 个扩展维度、选维套餐、5 分制与取证规则 | 各仓走查报告引用；无强制 skill |

`实现手册/` 是**通用施工图**（不是规范）：桌面启动器与本地网页面板、网页面板重启自己、Taro 产物按平台分目录、
小程序自动化冒烟、小程序流式逐字输出、内建运维与可观测性。冒烟与流式的执行版在 `skills/miniprogram-smoke/`。

### `其他/`
`终端/`（cmd、powershell、ps7、curl）、`vscode/`、`数学/`、`调试/`、`git.md`、`树莓派.md`、`algolia 搜索部署.md`、`浏览器 url 打开桌面应用 win系统.md` 等。

### `docs-other/`
独立内容源（theme `docsDir` 指向此处），含 `翻墙/`、`工作/`、`学习/`、`临时/` 等，与主 `docs/` 并列构建。

> 注：早期的 `__old__/` 历史归档已于 2026-08 全量梳理并合入 `docs/` 对应分类，该目录已移除。

## 内容编写约定（核心）

站点采用**目录即结构**的约定，自动生成导航与侧边栏，新增内容时请遵循：

1. **目录元数据**：在任意**目录**下放置 `.config` 文件（JSON），控制该目录在导航中的展示：
   ```json
   {
     "title": ".NET",
     "icon": "devicon:dotnetcore",
     "sort": 99
   }
   ```
   > 注意：`.config` 仅作用于**目录**，由 `docs/.vuepress/scripts/build-nav-tree.ts` 的 `readDirConfig()` 读取目录内的 `.config` 文件。
   > `sort` 也可通过文件名前缀实现，如 `01_开始`，构建时 `01_` 前缀会被自动去掉。
2. **Markdown 文件 front matter**：每篇文档建议带：
   ```yaml
   ---
   title: 文档标题
   icon: mdi:home
   sort: 99
   ---
   ```
   > 注意：单篇 `.md` 文件的排序 / 标题 / 图标**只能通过自身 front matter 控制**，由 `buildFileNode()` 读取。
   > **不要**为单个 `.md` 文件创建同名 `.config`（如 `foo.md` 配 `foo.config`）——当前脚本不会读取它，对排序无效。
   > 若某 `.md` 原本没有 front matter，需要排序时请直接在其顶部补 `--- ... ---` 块，而非新增 `.config`。
3. **排序**：
   - 可用 `sort` 字段，或
   - 通过文件名前缀排序，如 `01_开始`，构建时 `01_` 前缀会被自动去掉（见 `utils/nav-generate.ts` 中 `removeBasenameFirstNo`）。
4. **新增分类**：在 `docs/` 下新建分类目录并加 `.config`；若需在顶栏出现，需在 `docs/.vuepress/navbar.ts` 的 `navbarConfig` 中登记对应 key（否则仅作为侧边栏子项，构建时会警告未匹配的菜单）。

## 配置与自定义逻辑

- **别名**：`config.ts` 中 `@` 指向 `docs/.vuepress` 目录，组件中按 `@/components/xxx.vue` 引用。
- **插件**：`slimsearchPlugin`（全文搜索）、以及一个自定义 `modifyTitle` 插件（用 `removeBasenameFirstNo` 修正路由标题）。
- **导航自动生成**：`navbar.ts` 调用 `utils/nav-generate.js` 读取目录结构，将 `navbarConfig` 中的字符串 key 解析为真实链接；若 key 无对应菜单会 `console.warn`。
- **主题**：`theme.ts` 配置了 `repo: cqlql/cqlql-notes`、`hostname`、`pageInfo`（Author/Original/Date/Category/Tag）等。
- **代码高亮（Shiki）**：由 `@vuepress/plugin-shiki` 提供，版本 `@shikijs/core@4.4.2`。`theme.ts` 中 `markdown.highlighter.langs` 当前仅登记 `['bash', 'nginx', 'ini', 'jsx', 'tsx']`。
  - Shiki 4.x **未内置** `caddy`、`logql`、`promql` 等社区扩展语言。若把它们写进 `langs` 数组，会导致 `ShikiError: Language xxx is not included in this bundle`，`docs:dev` / `docs:build` 直接启动失败。
  - 未登记且 Shiki 不认识的语言，会报 `⚠ Missing xxx highlighter, skip highlighting`（警告，服务可跑，但代码块不高亮）。
  - **约定**：Markdown 代码块使用 Shiki 内置语言。PromQL / LogQL 这类查询语言统一用 `sql` 作为代码块语言（已应用于 `后端/devops/observability/` 下笔记）。如需新语言，先确认它存在于 Shiki 内置 bundle，再决定是否加入 `langs` 数组——切勿把 Shiki 不支持的语言名写入 `langs`。

## 图标使用规范

Iconify 图标系统（`theme.ts` 的 `plugins.icon.assets: "iconify"`）。**格式必须是 `前缀:图标名`**，无前缀短名（`home`）无法解析。

- **图标集不限于 mdi**：生态内上千套都可用（`devicon:` 语言/框架、`logos:` / `simple-icons:` 品牌、`tabler:` 描边、`carbon:` 线性）。
  挑选以「语义贴切」优先，同级目录保持风格统一。搜索入口 <https://icon-sets.iconify.design/>。
- 🔴 **写错图标名不报构建错误，只渲染空白**。核实方式：请求 `https://api.iconify.design/{prefix}/{name}.svg`，**200 才存在**。
  搜索端点只返回建议，不能证明某个具体名字存在。
- 🔴 **技术栈 / 品牌别用 `mdi:` 同名占位**：语言框架用 `devicon:`（`devicon:docker`、`devicon:mysql`），
  品牌用 `logos:` / `simple-icons:`（`simple-icons:minio`）。`thesvg-color:` / `custom:` 这类前缀不存在，会渲染空白。
- 已踩过的错名：`mdi:array`→`mdi:code-array`、`mdi:transform`→`mdi:axis-arrow`、`mdi:float`→`mdi:decimal`、
  `mdi:index`→`mdi:sort`、`mdi:crud`→`mdi:database`、`mdi:modules`→`mdi:view-module`。
- 新增图标后回来更新这份记录。

## 注意事项

- 🔴 仅编辑 Markdown 与 `.vuepress` 配置即可扩展站点；勿改动 `node_modules`、`.vuepress/dist`（构建产物）。
- 依赖版本多为 `2.0.0-rc.*`（VuePress 2 RC），升级需谨慎，优先用 `pnpm run docs:update-package`。
- 本地调试产生的临时文件放 `docs/临时/`，或加进 `.gitignore`，别混进提交。
- 🔴 提交按改动范围 `git add <具体文件>`，**不要 `git add .`**（会把 `.workbuddy-ai/`、`outputs/` 这类本地产物一起带进去）。
- 文档语言为简体中文，`lang: zh-CN`。
- 🔴 代码块语言务必使用 Shiki 内置语言（见上方「代码高亮（Shiki）」约定）。不要为了「看起来对」而写 `caddy`/`logql`/`promql` 等 Shiki 不支持的语言名，否则会触发构建失败。
