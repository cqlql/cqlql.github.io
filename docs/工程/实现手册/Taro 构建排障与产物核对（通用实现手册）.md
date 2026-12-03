---
title: Taro 构建排障与产物核对（通用实现手册）
icon: mdi:hammer-cog
sort: 8
---

# Taro 构建排障与产物核对（通用实现手册）

> 状态：**母本 · 现行**（2026-12-03，从 `pass-up.frontend-mp` 的 `docs/build-and-verify.md` 提炼；Taro 4.2 / Windows / 微信开发者工具 2.02 实测）
>
> 用途：Taro 构建「忽然不动了」时，能在 3 分钟内分清是**慢**、是**卡住**、还是**产物坏了**，以及怎么判断这份产物能不能拿去跑自动化。
> 本文**自包含**，不依赖任何项目仓文档。
>
> **本文管三段**：构建为什么停 / 产物能不能用 / 包体够不够。
> **不管三段**（各有专文，别在这里重复）：
> - 产物目录怎么按平台分 → [Taro 构建产物按平台分目录](<./Taro 构建产物按平台分目录（通用实现手册）.md>)
> - 产物跑起来之后怎么断言（automator / 假麦克风 / 真机 / H5）→ [小程序自动化冒烟](./小程序自动化冒烟（通用实现手册）.md)
> - 改完代码验到什么深度算完成 → [代码验证规范](../代码验证规范.md)
>
> 目标仓落地后**只留一句指针**（`AGENTS.md` 的「构建、冒烟与验证」节），⛔ 不要复制本文件过去 —— 同一件事不得有两处可写。

## 0. 一页速用

**先定基线，再谈快慢。** 正常一次构建：weapp 约 20~30s、h5 约 35~50s（本机 SSD / 千级文件）。
**超过 3 分钟没有任何新输出 = 卡住，不是慢**，别继续等。

按顺序问三个问题：

| 问 | 判据 | 跳到 |
| :--- | :--- | :--- |
| 日志还在往前走吗 | 有没有 `● Webpack ███ sealing` 这类进度行 | §2.4 |
| 卡住的三种原因，是哪一种 | CPU / 内存 / 有没有报 `busy` | §2.1 ~ §2.3 |
| 产物能编译吗 | `app.json` 每个 page 都有 `.js` | §3.1 |

**四步确认产物可用**（缺一步都可能在后面伪装成「自动化坏了」）：

```bash
# 1. 构建（AI agent 环境必须清空 NODE_OPTIONS）
NODE_OPTIONS= pnpm build:weapp

# 2. 每个 page 都有 .js（缺 = 混合包 / 中断过的包）
node -e "const fs=require('fs'),d=require('./dist/weapp/app.json');const m=d.pages.filter(p=>!fs.existsSync('dist/weapp/'+p+'.js'));console.log('缺失',m.length,m.slice(0,5))"

# 3. 产物连的是哪个后端（不是看配置文件，是看产物）
grep -o ".\{60\}apiBaseUrl.\{80\}" dist/weapp/common.js

# 4. 包体真实字节（别用 du / tar）
node scripts/measure-pkg.mjs dist/weapp
```

## 1. 适用判据

满足全部条件才用本文：

- 项目是 **Taro**（`@tarojs/cli`），构建走 `config/index.ts`；
- 出现了「构建很慢 / 卡在某一行为止 / 产物打不开 / 自动化全超时 / 上传超包体」中至少一种；
- 环境是 **Windows + 微信开发者工具**（Linux / macOS 下大部分结论仍成立，路径与进程命令要换）。

不适用：

- 原生小程序（无 Taro 构建期）——`NODE_OPTIONS` / `APP_ENV` 那两节不适用，其余判据仍可用；
- 纯 H5 / Web 项目——本文只用到 §5 的包体口径；
- 构建本身没问题、只是断言写不出来——那是冒烟手册的事。

## 2. 「很慢」先分类：三种卡住 + 一种真在跑

四种表现长得一样（终端没有新输出），处置完全不同。**先看 CPU 与内存，再看日志**。

| 表现 | CPU / 内存 | 日志特征 | 原因 |
| :--- | :--- | :--- | :--- |
| 单核持续满载、内存恒定（约 150MB）、20 分钟零产出 | 单核 ~100% | 只有 banner + `◇ injected env` + `punycode` 警告 | §2.2 删除钩子空转 |
| 立刻失败或秒退，报 `Device or resource busy` | 低 | 明确的 `rm` 失败 | §2.1 句柄被占用 |
| CPU 为 0、无任何产物，停在 `◇ injected env … // tip:` 之后 | 0 | 没有 webpack 行 | §2.3 dotenvx 等网络 |
| 有几十行 `● Webpack ███ sealing …` | 满载 | 进度条在动 | 真在编译，等着 |

### 2.1 输出目录被占用：开发者工具 / 静态服务 / 文件管理器

Taro 每个平台插件编译**前**会**清空** `outputRoot`（不是覆盖写），而 Windows 下目录被别的进程持有句柄时删不掉。

- 典型占用方：**微信开发者工具正打开着该项目**、`node scripts/h5-serve.mjs dist/h5` 之类的静态服务、资源管理器停在产物目录；
- 它是**间歇性**的 —— 取决于工具当时是否持有句柄，所以「昨天好好的」不代表今天不会卡；
- 自查：单独跑一次 `rm -rf dist/weapp`，报 `Device or resource busy` 就是它。

处置（按优先级）：

1. **首选**：构建前在开发者工具里关闭该项目（或切到别的项目）；
2. 必须让工具开着时，构建到独立目录，再把产物**复制**回去（复制不删目录，不会撞句柄）：

   ```bash
   TARO_OUTPUT_ROOT=verify NODE_OPTIONS= pnpm exec taro build --type weapp
   cp -r dist/verify/. dist/weapp/
   ```

   ⚠️ 这里写 `verify` 而不是 `dist-verify`：`TARO_OUTPUT_ROOT` 的相对路径会被挂到 `dist/` 下
   （见 [分目录手册](<./Taro 构建产物按平台分目录（通用实现手册）.md>) §5），写错会得到 `dist/dist-verify`。

### 2.2 AI agent 环境的删除钩子：`NODE_OPTIONS` 必须清空

**只影响 AI agent / 沙箱环境**，人类在自己终端里跑不会遇到（他们的 `NODE_OPTIONS` 没被注入）。

沙箱注入 `--require=…/node-language-shim.cjs`（「安全删除」钩子），Taro 的递归删除走进它会**空转**：

- 单核持续满载（实测 0.78 CPU秒 / 0.8 秒），内存恒定约 147MB，**20 分钟零产出**；
- 产物目录**长期保持原样**：22 分钟内没有任何文件被更新（正常构建 20 秒就全部重写）——
  注意这与「删不掉」不同：句柄占用那条会**直接报错**，这条是**极慢且不完整**；
- 卡住的调用栈：`emptyOutputDir → emptyDirectory → shouldBypassSafeDelete → isPnpmVirtualStorePath`。

```bash
NODE_OPTIONS= pnpm exec taro build --type weapp     # 仍在沙箱内，实测 ~20s 完成
```

**判据不要靠猜，看日志里有没有 webpack 进度条**：卡在钩子时日志只有 5 行（banner + `◇ injected env`
+ `punycode` deprecation）；正常编译会有几十行 `● Webpack ███ sealing …`（webpack 本身 ~12s）。

> 实测依据：开发者工具**全程开着**时，只加 `NODE_OPTIONS=` 就能 19s 构建成功 ⇒ 这一次与句柄占用无关。
> 反过来，清掉 `NODE_OPTIONS` 仍然卡住，才轮到 §2.1 去查。

### 2.3 dotenvx 提示拉取挂住（用了 dotenvx 的仓）

停在 `◇ injected env … // tip:` 之后不动，CPU 为 0、无产物 —— 是 dotenvx 在等网络拉取提示。

```bash
DOTENV_CONFIG_QUIET=true NO_PROXY="*" HTTP_PROXY="" HTTPS_PROXY="" \
  NODE_OPTIONS= pnpm exec taro build --type weapp    # 实测 16~18s 出包
```

三个变量缺一个都可能继续等：`QUIET` 关掉提示、`NO_PROXY="*"` 与清空代理让它不去连外网。

### 2.4 怎么观察才看得见

🔴 **重定向到文件，不要用管道**：`pnpm build:weapp > build.log 2>&1` 然后 `tail -f build.log`。
`pnpm build:weapp | tail` 会全程缓冲，一个字都看不到，很容易把一个正在跑的构建误判成卡死。

- 想判断「到底在不在动」，看的是**产物文件的 mtime**，不是终端有没有刷字；
- 只看最后一行 `✔ Compiled` 也不算判据 —— 它可能来自上一条被缓存的输出。

### 2.5 中断之后的中间态

**中断构建会让输出目录停在「已清理、未产出」的中间态**（`app.js` / `app.json` 缺失，或只剩半截页面）。
源码不受影响，**重新构建即可恢复**；但如果不重新构建就直接开开发者工具，会看到 §3.2 那串「像自动化坏了」的症状。

## 3. 产物能不能用：三个判据

### 3.1 每个 page 都要有 `.js`

`app.json` 里列出的页面，产物目录里必须有对应的 `.js`。缺了的表现是开发者工具红字：

```text
app.json: 未找到 ["pages"][0] 对应的 pages/demo/main/index.js 文件
```

模拟器直接起不来，而 [`automator`](./小程序自动化冒烟（通用实现手册）.md) 那边表现为「**能 connect、
但所有 RPC 都 `timeout waiting for automator response`**」。**一次构建 ~28s，重建即好**。

```bash
# 30 秒自查
node -e "const fs=require('fs'),d=require('./dist/weapp/app.json');const m=d.pages.filter(p=>!fs.existsSync('dist/weapp/'+p+'.js'));console.log('缺失',m.length,m.slice(0,5))"
```

### 3.2 混合包：两个进程抢写同一个 `outputRoot`

常见认知是「一次性构建与 `--watch` 会互相覆盖」，但**两个 watch 之间同样会覆盖** —— 后者更容易被漏掉。实测成因：

- 同时跑着 `dev:weapp` 与 `build:weapp -- --watch`（两个 `taro build --type weapp --watch` 进程）；
- 两个进程用不同的 `NODE_ENV` 各自求值 `app.config.ts` ⇒ 一个把 dev-only 页面写进 `app.json`，
  另一个没为它们产出 JS，目录里只剩 `index.ts` / `index.wxml` / `index.json`。

**30 秒判据**：

```bash
head -c 200 dist/weapp/app.json          # 首项是不是 dev-only 页面（生产包不该有）
ls dist/weapp/pages/demo/main/           # 只有 ts / json / wxml、没有 js = 混合包
```

```powershell
# Windows：列出所有在跑的构建进程
Get-CimInstance Win32_Process -Filter "Name='node.exe'" |
  Where-Object { $_.CommandLine -match 'taro|dev:|build:' } |
  Select-Object ProcessId, CommandLine
```

处置：**根治是同一时间只留一个 watch**（`dev` 与 `build --watch` 二选一）。
急着验就别等，构建到独立目录绕开被占的 `outputRoot`，再**临时**把 `project.config.json` 的
`miniprogramRoot` 指过去，验完立刻改回（判据：`git status --short` 里不该留下 `project.config.json`）。

### 3.3 「App 全超时、Tool 正常」= 产物残缺，不是工具坏了

开发者工具里如果出现 **`App.*` 全部超时、而 `Tool.getInfo` 一类元信息接口正常返回**，基本可以断定
**产物残缺**（页面 JS 缺失、`app.json` 与目录不一致），不是 automator 与 IDE 版本不兼容。
此时折腾端口号与版本号是白费，按 §3.1 重建即可。

同样的信号还有：`cli auto` 照常打印 `√ auto`、`netstat` 也看得到端口在听，
但脚本连上去一句都不回 —— **没有运行中的小程序实例**，端口再好也没用。

### 3.4 出发布包别碰被 watch 的目录

```bash
TARO_OUTPUT_ROOT=weapp-release NODE_ENV=production NODE_OPTIONS= pnpm exec taro build --type weapp
# → dist/weapp-release（无 dev-only 页 / 已压缩），本地 watch 的 dist/weapp 完全不受影响
```

发布包与验证包各用独立目录，是绕开「互相覆盖」最省事的做法，但它**不解决**「两个 watch 同时写一份」——
那个只能靠只留一个 watch。

## 4. 产物连的是哪个后端：只认 `APP_ENV`，别看 `NODE_ENV`

Taro 在**非 watch** 构建里会把 webpack `mode` 强制设成 `production`
（`@tarojs/webpack5-runner/.../Combination.js`：`!isWatch || NODE_ENV === 'production' ? 'production' : …`），
webpack 随即把代码里的 `process.env.NODE_ENV` **折叠成字面量 `'production'`**。

后果（实测踩过一小时）：用 `NODE_ENV === 'production'` 选配置的仓，
`NODE_ENV=development taro build` **照样打进生产配置** ——

- 模拟器里请求的是线上域名，改 dev 库完全对不上，会照着**假象**改代码；
- 更糟的是冒烟脚本会**打到线上接口**，涉及计费的接口会真实扣费。

- 判据统一用 `process.env.APP_ENV`，由 `config/index.ts` 在 **Node 侧**按真实 `NODE_ENV` 注入
  （与 `app.config.ts` 同源，两边不会打架）；
- 自查产物连哪个后端，**别猜，直接 grep 产物**：`grep -o ".\{60\}apiBaseUrl.\{80\}" dist/<输出目录>/common.js`
  （dev 构建能看到 dev 地址；线上那份配置仍在包里但没被引用，所以「包里搜到线上域名」不等于打线上）；
- 最硬的自查：在模拟器里 hook `wx.request` 打印真实 URL，绕过所有缓存与「窗口其实没换项目」的误判。

## 5. 包体：真实字节，主包 / 分包分开量

上传报的是 `source size 2826KB exceed max limit 2MB` 这种数。**三种量法全是错的**：

| 量法 | 为什么不能用 |
| :--- | :--- |
| `du -sk dist/weapp` | 按 4KB 块取整。68 张 20KB 的图虚高约 270KB（3570KB vs 真实 2919KB） |
| `tar -czf` 打**素材目录** | 得到的是素材大小，不是整包。曾把 1,807,794 字节当「整包 1.73MB」，真实整包 2826KB |
| 只看产物根目录 | 分包上线后主包 ≠ 全量，主包要扣掉 `subPackages[].root` 下的文件 |

用脚本按产物 `app.json` 逐文件累加，并按 `subPackages[].root` 拆主包 / 分包：

```bash
node scripts/measure-pkg.mjs dist/weapp-subpkg
# 主包         1365KB / 2048KB  (67%)
# 分包 pages/ai-interview        1554KB / 2048KB  (76%)
# 主包最大的 10 个文件：…（超限时直接看谁是元凶）
```

- 退出码 `1` = 主包超限，可以直接串进 CI；
- 上限：**主包 / 单个分包各 2048KB**，总计 20MB。

**分包三条约定**（漏了都只表现为「白屏 / 页面不存在」）：

- `subPackages[].root` 用**页面原目录** ⇒ `navigateTo` 的 URL 一个字不用改，页面也不用挪；
- 🔴 **静态素材必须放在 root 内**：Taro 的 image loader 用「源码路径去掉 `src/`」当产物路径，
  所以 `src/assets/avatar/` 永远落在主包，`src/pages/xxx/assets/avatar/` 才落在分包 —— 放错位置，包体一点没省；
- 加页面到分包要同步 `subPackages.pages`；预下载用 `app.config.ts` 的 `preloadRule`，别在页面里手写 `Taro.preloadSubpackage`。

## 6. 构建期的临时改动要可回滚

为了让一次性构建连本地后端，常要临时改配置（把 `apiBaseUrl` 置空或指向本地）。这类改动的风险不是「改错」，
而是**构建被中断时回滚没执行，空值被永久留在仓库里**。

🔴 **改 → 构建 → 回滚必须写成一条命令串**，不要分三次调用：

```bash
# 备份 → 置空（换成你仓的置空手段）→ 构建 → 无论成败都回滚
cp src/config/prod.ts prod.ts.bak \
  && { <置空 apiBaseUrl 的那一步> ; \
       NODE_OPTIONS= TARO_OUTPUT_ROOT=h5-$(date +%H%M%S) pnpm exec taro build --type h5 ; \
       cp prod.ts.bak src/config/prod.ts ; }
```

- 用 `{ … ; … ; }` 而不是 `&&` 串构建与回滚：构建**失败**也要把配置还原（`&&` 在失败那一步就断了）；
- ⚠️ 但 `Ctrl-C` / 超时 / kill 仍会跳过回滚 —— 一条命令串减少的是「分批调用之间的空档」，不是硬中断；
- 一次中断后的续跑就把 `apiBaseUrl` 永久留成过 `''`（生产域名丢失），是靠 `git diff --numstat src/config/prod.ts` 复核抓到的；
- **中断过构建，继续之前先跑一次这个复核**；
- 只置空你要改的那一项：顺手清掉 `wsBaseUrl` 之类会让建连变相对 URL，页面停在未开始态、**控制台一条报错都没有**
  （细节见[冒烟手册](./小程序自动化冒烟（通用实现手册）.md) §7.1）。

🔴 **每轮换一个全新的输出目录**（`TARO_OUTPUT_ROOT=h5-$(date +%H%M%S)`）：
复用同一个目录会卡在 `◇ injected env` 之后**再无任何输出**（清理残留文件时 `emptyDirectory` 空转），
这一条对 H5 与小程序端同样成立。
🔴 **不要把产物输出到正在被托管的目录**：实测会让构建吃 CPU 不出产物（§2.1 的同族问题）。

## 7. 症状 → 根因速查

| 症状 | 先查什么 | 处置 |
| :--- | :--- | :--- |
| 卡在 `◇ injected env` 之后再无输出 | 日志有没有 webpack 进度条 | 没有且单核满载 = §2.2 钩子空转 → `NODE_OPTIONS=`；有但不动 = §2.1 句柄 / §2.3 dotenvx |
| 构建秒失败，报 `Device or resource busy` | 谁占着产物目录 | 关开发者工具 / 关静态服务；或构建到独立目录再复制 |
| 模拟器红字「未找到 ["pages"][0] 对应的 .js」 | `app.json` 每页有没有 `.js` | 混合包 / 中断包；只留一个 watch 后重建 |
| `automator.connect` 成功但 RPC 全超时 | 同上，**先怀疑包** | 同上；`cli auto` 打 `√` 不代表有实例 |
| 开发时接口打到了线上 | 产物里 `apiBaseUrl` 是什么 | 用 `APP_ENV` 选配置，不要用 `NODE_ENV`；确认冒烟没打线上 |
| 上传报 `source size … exceed 2MB` | 主包 / 分包真实字节 | `measure-pkg` 量；静态素材挪进分包 root（§5） |
| 改了配置构建完，仓库里 `prod.ts` 变空 | 上次构建是否被中断 | `git diff` 复核 + 恢复；以后写成一条命令串（§6） |
| 构建「有时候 20 秒、有时候 20 分钟」 | 是否 AI agent 环境 / 是否有别的 watch | 先按 §0 表定位，不要凭感觉重试 |

## 8. 换项目常量表

新仓落地只改这些，不改判据：

| 常量 | 参考取值 | 说明 |
| :--- | :--- | :--- |
| 构建命令 | `pnpm build:weapp` / `build:h5` | 实际命令以 `package.json` 为准 |
| 产物入口 | `dist/weapp/app.json` | 由 `miniprogramRoot` / `TARO_OUTPUT_ROOT` 决定 |
| 期望耗时 | weapp 20~30s、h5 35~50s | 首次 / 换依赖后会更久，别用冷启动当基线 |
| 包体上限 | 主包 / 分包各 2048KB，总 20MB | 平台规则，改不了 |
| 量包脚本 | `scripts/measure-pkg.mjs <产物目录>` | 没有就按 §5 口径自己写一个 |
| 环境判据 | `process.env.APP_ENV` | 由 `config/index.ts` 在 Node 侧注入 |
| 发布包目录 | `dist/weapp-release` | 与 `dist/weapp` 分开，别互相踩 |
| 构建日志 | `build.log` | 必须重定向出来；用管道（`tail`）看会全程缓冲、一个字都不出 |

## 9. 验收清单

- [ ] 正常构建耗时落在基线段内，且日志有 webpack 进度条；
- [ ] `app.json` 每个 page 都有 `.js`（含分包页面）；
- [ ] 同一时间只有一个 watcher，或发布 / 验证包各用独立 `TARO_OUTPUT_ROOT`；
- [ ] 产物里的 `apiBaseUrl` 是**预期的那个后端**，冒烟不会打到线上；
- [ ] `measure-pkg` 的主包与每个分包都 < 2048KB，退出码 0；
- [ ] 临时改过的配置已回滚（`git diff` 干净）；
- [ ] 交付说明写清「构建耗时 / 包体 / 连的哪个后端」，不写「构建正常」四个字。

## 10. 与相邻文档的分工

| 文件 | 回答什么 |
| :--- | :--- |
| **本文** | 构建为什么停 / 产物能不能用 / 包体够不够 |
| [Taro 构建产物按平台分目录](<./Taro 构建产物按平台分目录（通用实现手册）.md>) | 产物落哪个目录、`resolveOutputRoot()` 怎么写 |
| [小程序自动化冒烟](./小程序自动化冒烟（通用实现手册）.md) | 产物起来之后：automator 连接、元素断言、假麦克风、真机、H5 断言 |
| [代码验证规范](../代码验证规范.md) | 改完代码要验到什么深度、交什么证据 |
| 项目仓 `docs/build-and-verify.md` | 本文在该仓的**实例**：本仓路径、脚本名、专项场景 |
