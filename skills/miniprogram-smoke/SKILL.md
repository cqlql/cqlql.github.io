---
name: miniprogram-smoke
description: 给微信 / Taro 小程序建立可重复的自动化冒烟：构建前置判据、automator 连接、元素断言、假麦克风、真机探针与 H5 对照通道。当用户要跑或补小程序冒烟、automator 报「连上但不响应」、要验录音 / 授权 / 白屏、要判断某个问题 H5 测不测得出、或冒烟结果可疑（打到线上、混合包、假麦克风没生效）时使用。不用于日常业务功能开发；纯 H5 / Web 项目也不适用。
---

# 小程序自动化冒烟

> 母本：`docs/工程/实现手册/小程序自动化冒烟（通用实现手册）.md`（判据、实测数据、决策理由）。
> 本文件是**执行版**：只放顺序、判据和脚本用法；目标仓读不到母本时，以本文件为准。
> 改通用条款：先改母本，再同步本文件与 `references/`，⛔ 不要只改某一个仓的副本。

## 0. 先做三件事

冒烟失败时，**先排除包和环境，再怀疑脚本**：

1. 这个包**能不能编译**（`app.json` 里每个 page 都有 `.js`）；
2. 自动化端口**是不是活的**（`cli auto` 打印 `√ auto`）；
3. 页面**是不是真的在跑**（`connect` 后 `systemInfo()` 有没有返回）。

三条里任何一条不成立，后面的元素断言都没有意义。

三条都成立但**页面白屏 / 元素查不到 / `console.error` 是空的** → 先清缓存再重开：
`cli cache --clean all --project "<项目>"` → `close` → `open` → `auto`（见 §1 与 `references/pitfalls.md` 2.5）。
这是**第三步**，不是第一步 —— 反过来会掩盖真正的产物问题。

## 1. 前置检查

| 检查 | 命令 / 判据 | 不成立时 |
| :--- | :--- | :--- |
| 只跑一个 watcher | 有没有两个 `taro build --watch` | 关掉多余的；或构建到独立 `TARO_OUTPUT_ROOT` |
| AI 环境构建 | `NODE_OPTIONS= pnpm build:weapp` | 卡 `◇ injected env` 且无 webpack 进度条 = 删除钩子空转 |
| 产物完整 | `app.json` 的 page 是否都有 `.js` | 中断构建 / 混合包 → 重建 |
| 环境正确 | 看产物里的 `apiBaseUrl` | 用 `APP_ENV` 选配置，不要用 `NODE_ENV` |
| 服务端口 | 工具「设置 → 安全设置」开启 | 开完重连 |
| 自动化端口 | `cli.bat auto --project <绝对路径> --auto-port 9420` | 见 §2.2 的启动顺序 |
| 缓存干净 | 白屏但上面都正常 → `cli cache --clean all` | 清完必须 close → open → auto；会掉登录态 |

## 2. 连接

### 2.1 🔴 不要用 `automator.launch()`

Windows 下它 spawn `cli.bat` 必 ENOENT。统一走：

```bash
# 1) 另开终端
"C:\Program Files (x86)\Tencent\微信web开发者工具\cli.bat" auto \
  --project "<项目绝对路径>" --auto-port 9420
# 2) 脚本里
```

```js
const automator = require('miniprogram-automator')
const mp = await automator.connect({ wsEndpoint: process.env.MP_WS_ENDPOINT || 'ws://127.0.0.1:9420' })
```

### 2.2 端口有生命周期

`cli auto` 打完 `√ auto` 就退出，端口随会话 / 窗口关闭而消失。重启顺序：

```bash
cli.bat close --project "<项目>" && cli.bat open --project "<项目>" && \
cli.bat auto --project "<项目>" --auto-port 9420 --trust-project
```

窗口没开就 `auto` 也会打 `√`，但连上一定不响应。

## 3. 断言

| 需求 | 正确写法 | 为什么 |
| :--- | :--- | :--- |
| 判白屏 / 渲染 | `page.$$('view')` 数量、`page.$('.x')` 文本 / 类名 | `page.data()` 只有 `root` / `__webviewId__`，业务状态在 React / store 里 |
| 跳 tabBar 页 | `mp.switchTab(path)` | `navigateTo` / `redirectTo` 不报错也不跳 |
| 断言「返回首帧」 | `mp.evaluate(new Function('wx.navigateBack({delta:1})'))` | `mp.navigateBack()` 会阻塞到 onShow 刷新走完（实测约 3s） |
| 骨架 / 旧数据一闪而过 | 先用 `_slow-proxy.cjs` 延迟接口 | 本地后端太快，automator 抓不到窗口 |
| 全页巡检 | `scripts/smoke-pages.cjs` | 页面清单从 `app.json` 读，不手写第二份 |

全页巡检：

```bash
node scripts/smoke-pages.cjs \
  --app-json dist/weapp/app.json \
  --ws ws://127.0.0.1:9420 \
  --out mp-shots \
  --exclude demo/
```

退出码：有白屏 / 失败 = 1；仅跳转异常 = 0（在输出里标 `REDIRECT`）。

## 4. 假麦克风

🔴 **录音类冒烟不许因为「没麦克风」跳过。** 模拟器与真机调试里都能把
`wx.getRecorderManager` 整个换掉，`onFrameRecorded` 照样出帧，业务链路被真实驱动。

```js
const { installFakeMic, readFakeMicStats } = require('./scripts/_mock-mic.cjs')
await installFakeMic(mp, { frameMs: 40, speakMs: 1500, silenceMs: 800 })
// 然后进页面、点「开始」；再读统计
const stats = await readFakeMicStats(mp) // { frames, bytes, starts, stops }
```

三条硬约束：

1. **注入必须在进页面 / 点开始之前**：业务首次 `start()` 才取 manager 并存进 ref；
   已经录过的页面要重新进入；
2. **判注入成功看调用**：`wx.getRecorderManager() === fake`，不要比较属性恒等（小程序会再包一层）；
3. **stop 空闲要复刻真实错误**：`operateRecorder:fail recorder is not recording`；
   业务的 busy 错误应强停 + 重试，不能直接判「麦克风异常」。

能验：帧上行、帧率、音量包络、节拍条、`audioActive`、stop 后残留帧、声纹失败分支。
不能验：真实 ASR 转写、说话人分句、定稿气泡语义——需要真人声 PCM。

## 5. 真机

Windows 主路是「手工开真机调试 + `--attached`」：

```bash
node scripts/_probe-realdevice.cjs --sim       # 先自检脚本本身
node scripts/_probe-realdevice.cjs --attached  # 工具里扫码后，脚本轮询 platform 离开 devtools
```

| 坑 | 处置 |
| :--- | :--- |
| `mp.remote()` 报 `timeout waiting for automator response` | 部分工具版本不应答 `Tool.enableRemoteDebug`；走手工 + `--attached` |
| 收到音频二进制帧后所有 RPC 失联 | 调试桥概率性崩；重新扫码，没有自动恢复 |
| 改了代码手机没变 | `--watch` 只写产物；工具里 Ctrl+B 编译，**别重跑 `cli auto`** |
| 脚本绿、页面白 | 手机端开「调试」跳过域名校验；手机与后端同网段 |

真机前置：基础库 ≥ 2.7.3、手机是项目 AppID 的开发者 / 体验者、与后端同网段。

## 6. H5 对照通道

H5 更快，但**只能当对照**。构建期把 `apiBaseUrl` 临时置空，
🔴 **不要清 `wsBaseUrl`**（空掉后 WebSocket 变相对 URL，页面停在未开始态且无报错）。
置空 / 构建 / 回滚写成一条命令串，中断后先 `git diff` 复核配置。

H5 测不出来的四类（全绿 ≠ 通过）：

1. 安全区 `env()`（Chromium 恒 0）；
2. 触底翻页（`isReachBottom` 闩锁，一步滚到底只加载第 2 页；必须上滚再下滚）；
3. 原生录音 / 授权（用假麦克风验录音中态）；
4. 原生滚动容器定高（`scroll-view` 不吃 `flex:1` / `height:100%`）。

## 7. 症状 → 根因

| 症状 | 先查 | 根因 |
| :--- | :--- | :--- |
| connect 成功但所有 RPC 超时 | page 是否都有 `.js` | 混合包 / 中断构建，先重建 |
| 构建卡 `◇ injected env` 后无输出 | 日志有没有 webpack 进度条 | 无 = 删除钩子空转（`NODE_OPTIONS=`）；有 = 工具占用句柄 |
| `automator.launch()` 报 cli 路径错 | 是否用了 launch | Windows spawn `.bat` 必 ENOENT |
| `cli auto` 打 `√` 但不响应 | 窗口是否先打开 | 端口生命周期 |
| 白屏 / 元素查不到，`console.error` 为空 | 包完整吗？重编译会好吗？ | 缓存脏 → `cache --clean all` + close → open → auto |
| 登录态突然失效 | 谁清过 storage | 清 `storage`/`all` 会掉登录；脚本要能自己重新登录 |
| 假麦克风没生效 | 是否已进页面 / 存过 ref | 重新进页面再注入 |
| 真机跑一会儿失联 | 是否刚收音频帧 | 调试桥概率性崩，重新扫码 |
| 冒烟打到线上 | 产物 `apiBaseUrl` | 用 `APP_ENV` 而非 `NODE_ENV` |
| 上传超 2MB | 主包 / 分包真实字节 | 用 `measure-pkg`，素材放分包 root |

完整证据与边界见 `references/pitfalls.md`；连接、断言、真机细节见 `references/automator.md`。

## 8. 落地到新仓

1. 安装 `miniprogram-automator`（未列入依赖时按需安装）；
2. 把 `scripts/` 四个脚本复制到该仓可执行目录（如 `scripts/mp-smoke/`）；
   🔴 统一保留 `.cjs` 扩展名：目标仓 `package.json` 若有 `"type": "module"`，
   `.js` 会被当成 ESM，`require` 直接报 `require is not defined in ES module scope`。
3. 按「换项目常量」改环境变量或参数，不改脚本逻辑：

   | 环境变量 | 默认 | 用途 |
   | :--- | :--- | :--- |
   | `MP_WS_ENDPOINT` | `ws://127.0.0.1:9420` | 自动化端口 |
   | `MP_APP_JSON` | `dist/weapp/app.json` | 产物入口 |
   | `MP_SHOT_DIR` | `mp-shots` | 截图目录 |
   | `MP_AUTOMATOR` | 本地 `node_modules` | automator 模块路径 |
   | `MP_REMOTE_TIMEOUT` | `300`（秒） | 等真机接入 |

4. 在该仓 `AGENTS.md` 留**一句指针**（构建 / 验证那节），不要复制本 skill 或母本；
5. 冒烟截图目录加进 `.gitignore`。

## 9. 附件

- `references/automator.md` —— 连接生命周期、断言写法、真机与页内采样；
- `references/pitfalls.md` —— 症状、根因、实测证据与边界；
- `scripts/smoke-pages.cjs` —— 按 `app.json` 全页巡检；
- `scripts/_mock-mic.cjs` —— 假麦克风注入器（`installFakeMic` / `readFakeMicStats`）；
- `scripts/_probe-realdevice.cjs` —— 真机通道四问探针；
- `scripts/_slow-proxy.cjs` —— 慢代理，抓骨架 / 返回首帧。

## 10. 写回协议

| 遇到的情况 | 写回哪里 | 怎么做 |
| :--- | :--- | :--- |
| 判据在真实仓行不通 | 先改母本，再同步本文件与 `references/` | 只改某个仓的脚本副本 = 制造第四份副本 |
| 发现新坑 | `references/pitfalls.md` | 写清「哪个仓、什么改动、什么现象」，标明是否实测 |
| 某条被真实改动验证 | 母本 + `pitfalls.md` 补证据 | 证据要能复核：仓、改动、数字 |

🔴 **没在真实仓跑过的规则，不写「必须」。** 写成「默认如此，理由待验证」。
