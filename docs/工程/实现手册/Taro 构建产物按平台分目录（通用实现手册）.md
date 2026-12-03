---
title: Taro 构建产物按平台分目录（通用实现手册）
icon: mdi:folder-multiple-outline
sort: 6
---

# Taro 构建产物按平台分目录（通用实现手册）

> 状态：**母本 · 现行**（2026-12-03，从 `pass-up.frontend-mp` 实战提炼；Taro 4.2.0 / webpack5 实测通过）
>
> 用途：整份复制给目标仓的 AI / 开发者，照着改 `config/index.ts` 的 `outputRoot`，让每个平台产物落到
> 自己的目录。本文**自包含**，不依赖任何项目仓文档。
>
> 目标仓落地后**只留一句指针**（`AGENTS.md` 或构建文档里），⛔ 不要复制本文件过去
> —— 同一件事不得有两处可写。

## 0. 一页速用

目标形态：**一个平台一个目录，各自清理、互不覆盖。**

```text
dist/
├── weapp/            # 微信（= project.config.json 的 miniprogramRoot）
├── h5/               # H5
├── alipay/           # 支付宝
├── tt/               # 抖音
├── weapp-release/    # 发布包（TARO_OUTPUT_ROOT 显式指定）
└── verify/           # 验证包 / 绕开 watcher 时的临时目录
```

五步落地：

1. `config/index.ts` 加 `resolveOutputRoot()`，`outputRoot` 只指向它；
2. `.gitignore` 只留一条 `dist/`；
3. 各端 IDE 的产物根目录改到 `dist/<平台>/`；
4. `copy` / CI 脚本里硬编码的产物路径改成用 `outputRoot`；
5. 按「§6 验证」连跑两个平台，确认互不影响。

## 1. 适用判据

满足以下全部条件时适用：

- 项目是 Taro（`@tarojs/cli`），配置走 `config/index.ts`；
- 同时构建 **≥2 个平台**（典型：微信小程序 + H5，或微信 + 支付宝 / 抖音）；
- 当前所有平台共用同一个 `outputRoot`（Taro 默认就是所有平台都写 `dist/`）。

只构建单平台、且从不跑 H5 的项目不需要这套改造。

## 2. 为什么必须分目录

Taro 的每个平台插件在编译前都会**清空自己的 `outputRoot`**，不是「覆盖写」而是先删目录：

- 位置：`@tarojs/service/dist/platform-plugin-base/web.js`（h5 等 web 端）与 `mini.js`（小程序端）的
  `setup()` → `emptyOutputDir()`；
- 判据：只要 `output.clean` 不是 `false` 就清，目标是 `ctx.paths.outputPath = appPath/outputRoot`
  （由 `Kernel.js` 从 `outputRoot` 推导）。

共用 `dist/weapp` 的后果（参考实现实测）：

- 跑 `dev:h5` 会先把小程序产物清空 —— watch 走 webpack-dev-server，产物只在内存，
  `dist/weapp` 就真的空了；
- 跑 `build:h5` 会把 H5 产物**直接写进** `dist/weapp`；
- 两个平台来回构建 = 每次都在删对方，开发者工具 / 自动化随时看到空目录或混合包。

分目录后每个平台只清自己那份，也因此**不再需要** `mini.output.clean.keep` 这类排除配置。

## 3. 前提（先确认这三点）

1. `process.env.TARO_ENV` 在读取 `config/index.ts` **之前**已由 CLI 写入
   （`@tarojs/cli` 的 `cli.js`：`process.env.TARO_ENV = args.type`），所以 config 求值时能直接拿到本次平台。
2. 已在 **Taro 4.2.0 / webpack5** 实测；其它版本只要 `@tarojs/service` 的平台插件基类里仍有
   `emptyOutputDir()` 这套逻辑就适用，落地后必须按 §6 自测。
3. 只影响 Taro 自己的 `outputRoot`；RN 端不走这套产物目录，不需要改。

## 4. 落地步骤

### 4.1 改 `config/index.ts`

把下面这段完整加进去（常量名可换，语义别改），然后把 `outputRoot` 指向它：

```ts
import path from 'node:path';

/** 所有构建产物的父目录。`.gitignore` 里一条 `dist/` 就覆盖全部产物。 */
const DIST_ROOT = 'dist';

/**
 * 兜底输出目录（读不到平台名时用）。
 *
 * ⚠️ 它同时也是微信开发者工具 `project.config.json` 里的 `miniprogramRoot`（`dist/weapp/`）
 * —— 改这里必须同步改那边，否则工具打开的是空目录。
 */
const FALLBACK_OUTPUT_ROOT = `${DIST_ROOT}/weapp`;

/**
 * 解析打包输出目录：
 *
 * （不设置）                  → dist/<平台>（weapp → dist/weapp，与 miniprogramRoot 一致）
 * TARO_OUTPUT_ROOT=h5        → dist/h5
 * TARO_OUTPUT_ROOT=h5-qcnt   → dist/h5-qcnt
 * TARO_OUTPUT_ROOT=/abs/path → 原样使用（CI 往工作区外临时目录输出）
 *
 * ⚠️ 只写 `dist` 会得到 `dist/dist`（`dist` 不以 `dist/` 开头）。要放 dist 下就直接写子目录名。
 */
function resolveOutputRoot(): string {
  const envRoot = process.env.TARO_OUTPUT_ROOT?.trim();
  if (!envRoot) {
    // TARO_ENV 由 @tarojs/cli 在读取本文件之前写入，这里读到的就是本次构建的平台
    const platform = process.env.TARO_ENV?.trim();
    // weapp 走兜底值，保持与 project.config.json 的 miniprogramRoot 一致
    if (platform && platform !== 'weapp') {
      return `${DIST_ROOT}/${platform}`;
    }
    return FALLBACK_OUTPUT_ROOT;
  }
  // 绝对路径原样用：CI 里往工作区外的临时目录输出是合法场景
  if (path.isAbsolute(envRoot)) {
    return envRoot;
  }

  const normalized = envRoot
    .replace(/\\/g, '/')
    .replace(/^\.\//, '')
    .replace(/\/+$/, '');
  // 已经带 dist/ 前缀的按原样用，其余一律挂到 dist/ 下
  return normalized.startsWith(`${DIST_ROOT}/`)
    ? normalized
    : `${DIST_ROOT}/${normalized}`;
}
```

在 `baseConfig` 里只写一处：

```ts
const baseConfig: UserConfigExport<'webpack5'> = {
  // ...
  outputRoot: resolveOutputRoot(),
  // ...
};
```

🔴 **`outputRoot` 只写这一处。** `defineConfig` 里的 `merge` 是后者覆盖前者：若 `config/dev.ts` /
`config/prod.ts` 里也写了 `outputRoot`，它会盖掉这里算出来的值。

### 4.2 `.gitignore`

一条就够，覆盖全部平台产物：

```gitignore
dist/
```

### 4.3 各端 IDE 的项目配置跟着指

| 端 | 配置文件 | 应指向 |
| :--- | :--- | :--- |
| 微信小程序 | `project.config.json` 的 `miniprogramRoot` | `dist/weapp/` |
| 其它小程序 / H5 | 以该端 IDE 生成的配置文件为准 | `dist/<TARO_ENV>/` |

- 不用某端 IDE 就不用建它的配置；一旦写死路径，**必须与 `resolveOutputRoot()` 的默认值一致**，
  否则 IDE 打开空目录且通常不报错。
- 🔴 改 `weapp` 目录名 = 三处同改：`FALLBACK_OUTPUT_ROOT`、IDE 的 `miniprogramRoot`、
  CI / 脚本里写死的产物路径。

### 4.4 `copy` / 脚本里凡是硬编码输出目录的，改成用计算值

参考实现把 `project.private.config.json` 拷进产物时就依赖 `outputRoot`：

```ts
// sourcePath 在函数外算好：path.resolve(__dirname, '../project.private.config.json')
copy: {
  patterns: fs.existsSync(sourcePath)
    ? [{ from: sourcePath, to: path.resolve(__dirname, `../${outputRoot}/project.private.config.json`) }]
    : [],
  options: {},
},
```

### 4.5 CI / 发布包用 `TARO_OUTPUT_ROOT` 输出到独立目录

```bash
TARO_OUTPUT_ROOT=weapp-release NODE_ENV=production pnpm exec taro build --type weapp
# → dist/weapp-release，与本地 watch 的 dist/weapp 互不干扰
```

## 5. 覆盖规则（`resolveOutputRoot()` 语义）

| 输入 | 结果 |
| :--- | :--- |
| 不设置，`TARO_ENV=weapp` | `dist/weapp` |
| 不设置，`TARO_ENV=h5` / `alipay` / `tt` / `swan` / `qq` / `jd` / `quickapp` | `dist/<平台>` |
| 不设置，读不到 `TARO_ENV` | `dist/weapp`（兜底） |
| `TARO_OUTPUT_ROOT=h5` | `dist/h5` |
| `TARO_OUTPUT_ROOT=h5-qcnt` | `dist/h5-qcnt` |
| `TARO_OUTPUT_ROOT=dist/h5` | `dist/h5`（已带前缀，原样用） |
| `TARO_OUTPUT_ROOT=/tmp/out`（绝对路径） | `/tmp/out`（原样用） |
| `TARO_OUTPUT_ROOT=dist` | ⚠️ `dist/dist`（见 §7） |

## 6. 验证（判据是 mtime）

按顺序连续构建两个平台，**后一次不能动前一次的产物**：

```bash
pnpm build:weapp
ls dist/weapp/app.json            # 存在
pnpm build:h5
ls dist/h5/index.html             # 存在
ls dist/weapp/app.json            # 仍然存在，且 mtime 未变
```

再验 watch（这是共用目录时最容易踩到的场景）：

```bash
pnpm dev:h5                       # 起 watch 后
ls dist/weapp/app.json            # 不该被清空
```

可选的目录断言（任一端构建后跑，输出应只有平台目录）：

```bash
node -e "console.log(require('fs').readdirSync('dist'))"   # 期望 ['h5','weapp', ...]，没有 'dist'
```

## 7. 坑（都是实测踩过的）

- 🔴 **别写 `TARO_OUTPUT_ROOT=dist`**：`dist` 不以 `dist/` 开头，会被当成子目录，得到 `dist/dist`。
  要放 dist 下就直接写子目录名（`h5`、`verify`）。
- 🔴 **不要靠 `mini.output.clean.keep` 让多平台共存**：它只是把某些条目排除在清理之外，
  各平台仍然写同一个目录（`build:h5` 照样把 H5 产物写进 `dist/weapp`），冲突一个都没解决；
  分目录之后这方案没有存在必要。
- **Windows 路径要归一化**：`TARO_OUTPUT_ROOT` 可能带反斜杠，先 `replace(/\\/g, '/')` 再判断前缀。
- **一次性构建与 watch 共用同一目录仍会互相覆盖**（两个 watch 之间同样会）：这是另一类问题，
  `TARO_OUTPUT_ROOT` 只是绕开手段（发布包 / 验证包各用独立目录）；根治是同一时间只留一个 watch。
- **输出目录被 IDE 或静态服务占用时，构建可能卡在 `◇ injected env` 之后再无输出**（清空目录失败 /
  删除空转），看着像「配置没生效」。先关掉占用方，或换一个 `TARO_OUTPUT_ROOT` 再构建。
- **AI agent 环境构建**若卡住，先加 `NODE_OPTIONS=`（沙箱注入的删除钩子会让 `emptyOutputDir` 空转），
  与本方案无关，但症状会伪装成「分目录没起作用」。
- **`TARO_OUTPUT_ROOT` 只在构建期 Node 侧可读**：不要在小程序运行时代码里读它，小程序端没有 `process`。

## 8. 换项目时要改的常量

| 项 | 参考实现取值 | 换项目时 |
| :--- | :--- | :--- |
| `DIST_ROOT` | `dist` | 一般不改；改了要连 `.gitignore` 一起改 |
| weapp 兜底目录 | `dist/weapp` | 必须与该项目 `project.config.json` 的 `miniprogramRoot` 一致 |
| 其它平台目录 | `dist/<TARO_ENV>` | 不用改，平台名由 CLI 注入 |
| `TARO_OUTPUT_ROOT` 约定 | 相对路径挂 `dist/` 下 | 不想挂 `dist/` 可改，但别留下两种约定 |
| IDE 配置 | `project.config.json` | 各端 IDE 的产物根目录跟着指 |
| 发布包目录 | `dist/weapp-release` | 按发布流程命名，写进 CI |

## 9. 验收清单

- [ ] 默认：`weapp` → `dist/weapp`，`h5` → `dist/h5`，其它小程序 → `dist/<平台>`
- [ ] 覆盖：`TARO_OUTPUT_ROOT=h5-qcnt` → `dist/h5-qcnt`；绝对路径原样
- [ ] 连续构建两个平台，另一平台产物 mtime 不变
- [ ] `dev:h5` 起来后 `dist/weapp` 未被清空
- [ ] IDE 打开的是产物目录（不是空目录）
- [ ] 发布包输出到 `dist/weapp-release`，本地 watch 不受影响
- [ ] `.gitignore` 仅一条 `dist/`
- [ ] 全仓 grep 不到硬编码的 `dist/weapp` 写入路径（IDE 配置与三处同改点除外）
