# automator：连接、断言与真机

> 执行版附件。判据与完整实测见母本
> `docs/工程/实现手册/小程序自动化冒烟（通用实现手册）.md`。

## 1. 连接链路

```text
微信开发者工具（打开项目、产物已构建、服务端口已开）
        │  cli.bat auto --project <项目> --auto-port 9420
        ▼
ws://127.0.0.1:9420
        │  automator.connect({ wsEndpoint })
        ▼
MiniProgram 实例 ──► currentPage() / callWxMethod() / evaluate() / mockWxMethod()
```

### 1.1 Windows 不要用 `automator.launch()`

`launch()` 内部 `spawn('cli.bat', ...)` 没有 `shell: true`，Windows 必 ENOENT。
统一改成「手动起 cli + `connect`」。macOS 虽然能 launch，也建议统一成同一条路，
避免两套启动方式行为不一致。

### 1.2 端口生命周期

- `cli auto` 打印 `√ auto` 后**进程退出**，端口随开发者工具会话 / 窗口关闭而消失；
- 窗口未打开时 `auto` 也会打印成功，但后续 RPC 全部超时；
- 每轮固定顺序：`close` → `open` → `auto --trust-project`。

### 1.3 错误字符串对照

| 报错 | 常见根因 |
| :--- | :--- |
| `timeout waiting for automator response` | 没有运行中的小程序实例（产物编译不过 / 混合包）、端口已死、工具在真机切换中重建 target |
| `Failed to launch wechat web devTools...` | 用了 `automator.launch()`，Windows spawn `.bat` 失败 |
| `Failed connecting to ws://127.0.0.1:9420` | `cli auto` 没起，或工具重启把它带走了 |
| `Remote debug connection lost` | 真机调试桥断开（常见于音频二进制帧） |

## 2. 断言

### 2.1 能读什么

| API | 能读到 | 读不到 |
| :--- | :--- | :--- |
| `page.data()` | 小程序页面 `data`（Taro / React 下通常只有 `root` / `__webviewId__`） | 组件 state、store、业务数据 |
| `page.$$(selector)` | 真实渲染出的节点 | 未挂载 / 白屏内容 |
| `page.$('.x').text()` | 文本 | 原生组件内部状态（如 `textarea` 滚动位置） |
| `mp.callWxMethod()` | `wx` API 返回值 | 业务层封装后的结果 |
| `mp.evaluate()` | 页面逻辑层任意 JS | 视图层 DOM 几何之外的东西（几何用 `createSelectorQuery`） |

### 2.2 导航

- tabBar 页只能 `mp.switchTab('/pages/x/index')`；
- 非 tabBar 页用 `mp.reLaunch`（全页巡检）或 `mp.navigateTo`（保留栈）；
- `mp.navigateBack()` 会等 onShow 刷新走完才 resolve（实测约 3s）；
  抓返回首帧要 `mp.evaluate(new Function('wx.navigateBack({delta:1})'))`。

### 2.3 慢代理

本地后端太快时，骨架 / 旧数据的窗口只有几十毫秒，automator 的 RPC 往返比它更慢。
用 `_slow-proxy.cjs` 把接口延迟拉长：

```bash
node scripts/_slow-proxy.cjs 7106 7005 1500
# 再把产物里的接口地址临时指到 127.0.0.1:7106
```

### 2.4 页内采样：量几百毫秒内变化的几何

不要用 automator 逐帧 RPC 量闪动（一次 `$()` + `size()` 往返几百毫秒，必然漏采）。
在 `mp.evaluate` 里装一个 30ms 的 `wx.createSelectorQuery` 循环，把每帧几何塞进
`globalThis.__probe`，跑满 N 秒后一次性取回：

```js
await mp.evaluate(new Function(`
  globalThis.__probe = [];
  var timer = setInterval(function () {
    wx.createSelectorQuery().select('.target').boundingClientRect(function (r) {
      if (r) globalThis.__probe.push({ t: Date.now(), h: r.height, top: r.top });
    }).exec();
  }, 30);
  setTimeout(function () { clearInterval(timer); }, 12000);
`))
```

采样器要在点业务按钮**之前**装好，挂载前后的每一帧才会在里面。

## 3. 真机

### 3.1 进入方式

| 方式 | 适用 | 说明 |
| :--- | :--- | :--- |
| `--attached` | **Windows 主路** | 工具里手工开真机调试，脚本轮询 `systemInfo.platform` 离开 `devtools` |
| `mp.remote()` | macOS / 部分工具版本 | 走 `Tool.enableRemoteDebug`，部分 Windows 工具版本不应答 |
| `--sim` | 自检脚本 | 只探模拟器，不扫码、不切真机 |

### 3.2 真机判定与探针

`_probe-realdevice.cjs` 一次问完四件事：

1. `systemInfo.platform` 真的是 `ios` / `android`，不是 `devtools`；
2. `evaluate` 能跑，且两次调用共享全局；
3. `wx.getRecorderManager` 可覆盖，且**调用**返回假对象；
4. `mockWxMethod` 能改 `getSystemInfoSync`。

附带软探针：`page.$$`、`screenshot`。退出码 = 失败条数。

### 3.3 二进制帧与调试桥

AI 语音类页面收到 PCM 二进制帧后，工具控制台可能报 zlib / `incorrect header check`，
随后 App target 不再应答 RPC。这是概率性的，**掉了只能重新扫码**。
手机端业务 WS 仍显示已连接，别被它误导。

### 3.4 改代码后的重编译

`--watch` 只写产物，工具不重编译则手机跑旧包。在工具里按 Ctrl+B / 点「编译」。
不要重跑 `cli auto`：会把工具踢回模拟器态、真机连接消失，必须重新扫码。

## 4. 截图与清理

- 截图目录建议 `mp-shots/`，加入 `.gitignore`；
- 收尾只 `mp.disconnect()`，不要 `mp.close()`（会连开发者工具一起关掉）；
- 脚本失败时先 `disconnect` 再 `process.exit`，避免端口被占。

## 5. 脚本参数

### smoke-pages.cjs

| 参数 / 环境变量 | 默认 | 说明 |
| :--- | :--- | :--- |
| `--app-json` / `MP_APP_JSON` | `dist/weapp/app.json` | 产物入口 |
| `--ws` / `MP_WS_ENDPOINT` | `ws://127.0.0.1:9420` | 自动化端口 |
| `--out` / `MP_SHOT_DIR` | `mp-shots` | 截图目录 |
| `--wait` | `1600` | 每页等待毫秒 |
| `--exclude` | 空 | 逗号分隔，按路径子串排除 |
| `--only` | 空 | 逗号分隔，只跑匹配路径 |
| `MP_AUTOMATOR` | 本地 `node_modules` | automator 模块路径 |

### _probe-realdevice.cjs

| 参数 / 环境变量 | 默认 | 说明 |
| :--- | :--- | :--- |
| `--sim` | - | 只探模拟器 |
| `--attached` | - | 等手工真机调试接入 |
| `--no-qr` | - | 调 `remote()` 但不打终端二维码 |
| `MP_REMOTE_TIMEOUT` | `300` | 等真机接入的秒数 |
| `MP_SHOT_DIR` | `mp-shots` | 截图目录 |

### _slow-proxy.cjs

```bash
node scripts/_slow-proxy.cjs [listenPort=7106] [targetPort=7005] [delayMs=1500]
```
