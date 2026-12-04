# 坑点与证据

> 执行版附件。标 ✅ 的是在真实仓跑过的结论，⚠️ 是条件成立，❓ 是推演（不要写成「必须」）。
> 母本：`docs/工程/实现手册/小程序自动化冒烟（通用实现手册）.md`。

## 1. 构建与产物

### 1.1 ✅ 构建卡在 `◇ injected env` 后零输出

两个不同根因，用**日志里有没有 webpack 进度条**区分：

| 日志特征 | 根因 | 处置 |
| :--- | :--- | :--- |
| 只有 Taro banner + `◇ injected env` + deprecation | AI 环境注入的删除钩子空转 | `NODE_OPTIONS= pnpm exec taro build --type weapp` |
| 同样卡住，但 `dist` 完全不更新 | 开发者工具持有 `outputRoot` 句柄 | 关闭项目，或 `TARO_OUTPUT_ROOT=verify ...` 构建到独立目录 |

实测：钩子空转时单核持续满载、内存恒定约 147MB、20 分钟零产出；
`NODE_OPTIONS=` 后同一台机器约 20s 完成。

### 1.2 ✅ 混合包：connect 成功但所有 RPC 超时

成因：

- 一次性构建与 `--watch` 抢写同一个 `outputRoot`；
- **两个 `--watch` 互相覆盖**（一个写入 dev-only 页面，另一个没为它产出 `.js`）；
- 构建被中断，停在「已清理、未产出」的中间态。

判据：

```bash
node -e "const fs=require('fs'),d=require('./dist/weapp/app.json');const m=d.pages.filter(p=>!fs.existsSync('dist/weapp/'+p+'.js'));console.log(m)"
```

处置：只留一个 watcher；需要并行时用独立 `TARO_OUTPUT_ROOT`；重建后再跑冒烟。

### 1.3 ✅ 一次性构建读生产配置：冒烟打到线上

Taro 非 watch 构建会把 `process.env.NODE_ENV` 折叠成 `'production'`。
用 `NODE_ENV` 选配置的仓，`NODE_ENV=development taro build` 仍会打进生产接口。

判据：`grep` 产物里的 `apiBaseUrl`；更硬的是在模拟器里 hook `wx.request` 打印真实 URL。
处置：配置选择统一用 `process.env.APP_ENV`。

### 1.4 ✅ 包体：别用 `du` / `tar` 估

- `du` 按 4KB 块取整，小文件多时虚高；
- `tar` 打素材目录得到的是素材大小，不是整包；
- 分包上线后主包 ≠ 全量产物，要扣掉 `subPackages[].root`。

判据：按产物 `app.json` 逐文件累加，主包 / 单个分包各 2048KB。

### 1.5 ✅ `.js` 在 `"type": "module"` 仓里会被当 ESM

脚本用 `require` 时，若目标仓 `package.json` 有 `"type": "module"`，Node 会按 ESM 解析 `.js`，
报 `ReferenceError: require is not defined in ES module scope`。处置：统一用 `.cjs` 扩展名，
或在脚本目录放一个 `{"type":"commonjs"}` 的 `package.json`（前者更稳，复制单个文件也不坏）。

## 2. automator

### 2.1 ✅ Windows 不要 `automator.launch()`

报错看着像「automator 与工具版本不兼容」，实际是 `spawn('cli.bat')` 少了 `shell: true`。
手动 `cli auto` + `connect` 即可。

### 2.2 ✅ `page.data()` 读不到业务状态

Taro / React 业务状态在组件与 store，`page.data()` 只有 `root` / `__webviewId__`。
所有断言用元素查询。

### 2.3 ✅ `navigateBack()` 阻塞约 3s

会等 onShow 那一轮刷新走完才 resolve。断言「返回首帧」要用
`mp.evaluate(new Function('wx.navigateBack({delta:1})'))`。

### 2.4 ✅ 端口生命周期

`cli auto` 打印成功后就退出，端口随窗口 / 会话消失。
窗口没开时 `auto` 也打 `√`，但接下来一定「连上不响应」。

### 2.5 ✅ 缓存脏：白屏 / 元素查不到，`console.error` 却是空的

| 日志 / 现象特征 | 根因 | 处置 |
| :--- | :--- | :--- |
| 页面白屏，`view` 数量为 0，`console.error` 为空 | 编译缓存 / storage 脏 | `cli cache --clean all --project "<项目>"` |
| `page.$('.x')` 查不到，元素在源码里明明存在 | 同上（旧注册表 + 脏缓存叠加） | 清完**必须** close → open → auto，光清不重开等于没清 |
| 上次还好、这次没改代码就是不对 | 同上 | 同上 |
| 登录态突然没了、页面跳回首页 | 有人清过 `storage` / `auth` / `all` | 自动化脚本不能依赖 storage 里的旧 token，要有自己重新登录的路径 |

清缓存的 type：`storage | file | compile | auth | network | session | all`。

顺序纪律：**包（每页都有 `.js`）→ 注册表（重编译就好）→ 缓存**。缓存是第三步，不是第一步；
反过来会掩盖真正的产物问题。同一个页面每次都要清才好，说明有东西在写脏数据，要回去修那个。

实测（2026-12-04，Taro 4.2 / Windows）：`--clean all` 后工具自己重编译，跑 3 页巡检全部正常
（其中重页面回到 `view 51 / text 30`）；`--clean storage` 后自动化脚本自动重新登录，业务断言照旧通过。

## 3. 假麦克风

### 3.1 ✅ 为什么不用改业务代码

- `wx.getRecorderManager` 可覆盖（`writable` / `configurable`，`wx` 未冻结）；
- Taro 的 API 包装**调用时才读属性**；
- 假帧走 `onFrameRecorded`，音量 / 上行 / 节拍条全链路被真实驱动。

⚠️ 第 2 条依赖 Taro 的实现；大版本升级后先跑一次探针确认。

### 3.2 ✅ 注入时机与判定

- 业务通常「首次 `start()` 才取 manager」并存进 ref ⇒ **必须在进页面 / 点开始之前注入**；
  已经录过的页面要重新进入；
- 小程序会把赋进 `wx` 的函数再包一层 ⇒ `wx.getRecorderManager === fake` 恒为 false，
  但 `wx.getRecorderManager()` 返回 fake。判成功看**调用**。

### 3.3 ✅ 假帧的两个坑

- `wavSeconds` 没透传 ⇒ `new ArrayBuffer(NaN)` 长度 0 ⇒ 第一句 `setUint8` 抛
  `Offset is outside the bounds of the DataView`；现场却表现为「`onStop` 的 `tempFilePath` 是 undefined」；
- 不要依赖 `wx.arrayBufferToBase64`：新基础库不保证存在，缺失时返回 undefined，
  写文件抛错再被 catch 吞掉，症状同上。

### 3.4 边界

| 能验 | 不能验 |
| :--- | :--- |
| 帧上行、帧率、字节数 | 真实 ASR 转写 |
| 音量包络、节拍条、`audioActive` | 说话人分句 |
| stop 后残留帧丢弃 | 定稿气泡语义 |
| 声纹注册流程与失败分支 | 声纹注册质量（正弦音提不出有效声纹） |

## 4. 真机

### 4.1 ⚠️ Windows：`mp.remote()` 可能不应答

部分工具版本（实测 2.02.2608080）走 `Tool.enableRemoteDebug` 时直接超时。
改用「工具里手工开真机调试 + 脚本轮询 `platform`」。

### 4.2 ✅ 音频二进制帧会让调试桥概率性崩

表现：工具控制台刷 `收到消息损坏 / incorrect header check`，随后所有 RPC 超时，
`connect` 报 `Remote debug connection lost`，工具退回模拟器。

- 概率性，不是必挂；
- 只能重新扫码，没有自动恢复；
- 手机端业务 WS 仍显示已连接，别被它误导。

### 4.3 ✅ 改代码后真机没变

`--watch` 只写产物，工具不重编译则手机跑旧包。工具里 Ctrl+B；
不要重跑 `cli auto`（会把工具踢回模拟器）。判据可以看页面元素的 style 原文。

## 5. H5 对照通道

### 5.1 ✅ 清空 `wsBaseUrl` 会导致「点了没反应」

WebSocket 拼的是 `${wsBaseUrl}/ws/...`，空掉后变相对 URL，H5 适配层建连失败。
页面停在未开始态，控制台没有报错（请求层不记这个）。

构建期只置空 `apiBaseUrl`，保留 `wsBaseUrl`。

### 5.2 ✅ 配置回滚必须和构建同一条命令串

构建被中断（超时 / Ctrl-C / 任务被 kill）时，单独的「回滚」不会执行，
下次构建又把空文件当备份 ⇒ 生产域名被永久留空。中断过先 `git diff` 复核。

### 5.3 ✅ 触底翻页的 `isReachBottom` 闩锁

一次 `scrollTo(0, scrollHeight)` 只能加载第 2 页就停住：闩锁触发后，
只有在某次滚动事件里偏移回到 50px 以上才复位，而内容变高本身不产生滚动事件。
必须**先上滚再下滚**。

### 5.4 ✅ 安全区 `env()` 在 H5 恒 0

Chromium 没有覆盖开关，无法在 H5 验证安全区。只能：
读构建 CSS 确认声明含 `env()`，再用「两边带同一个 `env()` 项 ⇒ 差值恒定」推断；
最终以真机手点为准。

### 5.5 ✅ 原生 `scroll-view` 定高

小程序里 `scroll-view` 不吃 `flex:1` 也不吃 `height:100%`，两种都会坏。
H5 测不出，必须开发者工具 / 真机手点。

## 6. 验证等级（防止「脚本绿 = 通过」）

| 级别 | 命中什么 | 冒烟要求 |
| :--- | :--- | :--- |
| L1 | 文案 / 样式 / 注释 | 构建 + diff 自查 |
| L2 | 页面交互 / 局部状态 / 埋点 | 构建 + 对应页面脚本 |
| L3 | 资金 / 权益 / 支付相位 / 跨页状态机 / 实时建连计费 | 构建 + 假麦克风 / 慢代理 + 本地后端手点；重复提交点**两个入口各点一次** |
| L4 | 后端契约 / 协议字段 / 两份实现同时改 | 上述全部 + 两页各跑一遍 + 写明没覆盖什么 |

🔴 等级是下限：命中资金 / 权益 / 并发 / 状态机，不许因「表里写得轻」降级。
🔴 交付说明写「验到哪一级 / 跑了什么 / 没覆盖什么」，不写「已验证」。
