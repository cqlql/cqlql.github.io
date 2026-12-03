/**
 * 探针：真机自动化通道到底能不能用 —— 一次问完四件事。
 *
 * <h3>为什么需要它</h3>
 * 小程序冒烟的杀伤力常来自 `mp.evaluate(...)` 注入（假麦克风、WebAudio 探针、hook `wx.request`）。
 * 这些在模拟器里能跑，但真机是另一套基础库：`evaluate` / `mockWxMethod` 是否照常、
 * `wx` 是否还可写，必须先探。猜错的代价是「脚本一路绿、断言全打在模拟器上」。
 *
 * <h3>它验的四条</h3>
 * 1. `remote()` / 手工真机调试真能把 App target 切到手机（`platform` 由 `devtools` 变 `ios`/`android`）；
 * 2. `evaluate` 能跑，且**两次调用共享全局**；
 * 3. `wx.getRecorderManager` 的 descriptor 仍 `writable`、覆盖后**调用**返回假对象；
 * 4. `mockWxMethod` 能改 `getSystemInfoSync`。
 * 附带软探针：元素查询、`screenshot()` —— 失败只告警，不判红。
 *
 * <h3>用法</h3>
 * ```bash
 * node _probe-realdevice.cjs --sim       # 只探模拟器：先确认脚本本身没问题
 * node _probe-realdevice.cjs --attached  # Windows 主路：工具里手工开真机调试，脚本轮询等接入
 * node _probe-realdevice.cjs             # 调 mp.remote()，扫终端二维码切真机（部分工具版本不可用）
 * node _probe-realdevice.cjs --no-qr     # 同上，但不打终端二维码
 * ```
 * 退出码 = 失败条数（0 = 全绿）。**不建会话、不点业务按钮、不花钱。**
 *
 * <h3>前置</h3>
 * 1. `cli.bat auto --project <repo> --auto-port 9420` 已起（不要用 `automator.launch()`）；
 * 2. 手机是项目 AppID 的开发者 / 体验者，基础库 ≥ 2.7.3；
 * 3. 手机与后端同网段，真机上开「调试」跳过域名校验，否则 `ws://` / `http://` 全被拦，
 *    表现是「脚本绿、页面白」。
 */
const fs = require('fs')
const path = require('path')

function loadAutomator() {
  const custom = process.env.MP_AUTOMATOR
  try {
    return require(custom || 'miniprogram-automator')
  } catch (e) {
    console.error('[probe] 找不到 miniprogram-automator。')
    console.error('        安装：pnpm add -D miniprogram-automator')
    console.error('        或用 MP_AUTOMATOR 指向已有模块。')
    process.exit(2)
  }
}

const automator = loadAutomator()

const ARGS = process.argv.slice(2)
const has = (flag) => ARGS.includes(flag)
const valueOf = (flag) => {
  const i = ARGS.indexOf(flag)
  return i >= 0 ? ARGS[i + 1] : null
}

const WS = valueOf('--ws') || process.env.MP_WS_ENDPOINT || 'ws://127.0.0.1:9420'
const REMOTE_TIMEOUT_MS = Number(process.env.MP_REMOTE_TIMEOUT || 300) * 1000
const SHOT_DIR = path.resolve(process.cwd(), process.env.MP_SHOT_DIR || 'mp-shots')
const SIM_ONLY = has('--sim')
const ATTACHED = has('--attached')
const NO_QR = has('--no-qr')

let pass = 0
let warn = 0
let fail = 0

const ok = (name, extra = '') => {
  pass += 1
  console.log(`  [OK]   ${name}${extra ? ' → ' + extra : ''}`)
}
const soft = (name, extra = '') => {
  warn += 1
  console.log(`  [WARN] ${name}${extra ? ' → ' + extra : ''}`)
}
const bad = (name, extra = '') => {
  fail += 1
  console.log(`  [FAIL] ${name}${extra ? ' → ' + extra : ''}`)
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const errText = (e) => String((e && e.message) || e)

/** remote() 会一直等到扫码成功，卡住时要能主动收场。 */
function withTimeout(promise, ms, label) {
  let timer
  const guard = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(`${label} 超时（${Math.round(ms / 1000)}s）`)), ms)
  })
  return Promise.race([promise, guard]).finally(() => clearTimeout(timer))
}

async function systemInfo(mp) {
  try {
    return await mp.callWxMethod('getSystemInfoSync')
  } catch (e) {
    return { __error: errText(e) }
  }
}

;(async () => {
  let mp = await automator.connect({ wsEndpoint: WS })
  console.log(`connected ${WS}`)

  // ── 0. 起点：模拟器还是真机 ────────────────────────────────────────────────
  const before = await systemInfo(mp)
  const beforePlatform = before.platform || before.__error || 'unknown'
  console.log(
    `\n起点：platform=${beforePlatform} model=${before.model || '-'} SDKVersion=${
      before.SDKVersion || '-'
    }`
  )

  if (SIM_ONLY) {
    console.log('\n（--sim：跳过 remote()，以下探针全部打在模拟器上）')
  } else if (ATTACHED) {
    // Windows 实况：部分工具版本的 `mp.remote()` 不应答
    // （`Tool.enableRemoteDebug` 10s 后 timeout）⇒ 只能手工开真机调试。
    console.log(
      `\n👉 请现在在开发者工具里手工开启真机调试：\n` +
        `   · 工具栏手机图标（或菜单「工具 → 真机调试」），手机微信扫码；\n` +
        `   · 手机需与后端同网段；若白屏 / 请求全失败，先在手机端「打开调试」；\n` +
        `   · 最多等 ${Math.round(REMOTE_TIMEOUT_MS / 1000)}s，脚本自己轮询 platform 变没变。\n`
    )
    const deadline = Date.now() + REMOTE_TIMEOUT_MS
    let seen = beforePlatform
    while (seen === 'devtools' && Date.now() < deadline) {
      await sleep(3000)
      let si
      try {
        si = await systemInfo(mp)
      } catch (e) {
        // 切真机时工具会重建 App target，ws 可能抖一下 —— 重连一次继续等
        try {
          mp.disconnect()
        } catch (e2) {
          /* ignore */
        }
        try {
          mp = await automator.connect({ wsEndpoint: WS })
          si = await systemInfo(mp)
        } catch (e3) {
          continue
        }
      }
      seen = si.platform || seen
      process.stdout.write(`\r   等待手机接入… platform=${seen}      `)
    }
    process.stdout.write('\n')
    if (seen === 'devtools') {
      console.log('\n[FAIL] 等不到手机：platform 一直是 devtools')
      console.log('       → 真机调试没连上（二维码没扫 / 手机不在同一网络 / 小程序没启动）。')
      console.log('       → 只想确认脚本本身没问题：加 --sim。')
      mp.disconnect()
      process.exit(2)
    }
    console.log(`手机已接入：platform=${seen}`)
  } else {
    console.log(
      '\n👉 现在用手机微信扫码（终端里那张，或开发者工具窗口里那张）：\n' +
        '   · 手机需与后端同网段；\n' +
        '   · 小程序打开后若白屏 / 请求全失败，先在手机端「打开调试」跳过域名校验。\n'
    )
    try {
      if (NO_QR) {
        // 仍要走 enableRemoteDebug，只是不让二维码输出到终端
        const origWrite = process.stdout.write.bind(process.stdout)
        process.stdout.write = () => true
        try {
          await withTimeout(mp.remote(), REMOTE_TIMEOUT_MS, 'remote()')
        } finally {
          process.stdout.write = origWrite
        }
      } else {
        await withTimeout(mp.remote(), REMOTE_TIMEOUT_MS, 'remote()')
      }
      console.log('remote() 已连接真机')
    } catch (e) {
      console.log(`\n[FAIL] remote() 没连上真机：${errText(e)}`)
      console.log('       → 这条 RPC（Tool.enableRemoteDebug）在部分工具版本上无应答，')
      console.log('         换手工路：工具里开真机调试，然后加 --attached 重跑。')
      mp.disconnect()
      process.exit(2)
    }
    await sleep(1500)
  }

  // ── 1. 真机判定：platform 必须离开 devtools ────────────────────────────────
  console.log('\n1) App target 是不是手机')
  const after = await systemInfo(mp)
  const platform = after.platform || 'unknown'
  if (SIM_ONLY) {
    platform === 'devtools'
      ? ok('platform=devtools（--sim 的预期）')
      : ok(`platform=${platform}（本来就在真机上）`)
  } else if (platform === 'devtools') {
    bad('切真机没成功，platform 仍是 devtools ⇒ 断言还打在模拟器上')
  } else {
    ok(`platform=${platform}`, `model=${after.model || '-'} 基础库=${after.SDKVersion || '-'}`)
  }

  // ── 2. evaluate：能跑 + 两次调用共享全局 ──────────────────────────────────
  console.log('\n2) evaluate（假 mic / WebAudio 探针的地基）')
  try {
    const sum = await mp.evaluate(new Function('return 1 + 1;'))
    sum === 2 ? ok('evaluate 返回 1+1=2') : bad('evaluate 返回值不对', JSON.stringify(sum))
  } catch (e) {
    bad('evaluate 抛错', errText(e))
  }

  try {
    await mp.evaluate(new Function('globalThis.__probeMark = "realdevice-" + Date.now();'))
    const mark = await mp.evaluate(new Function('return globalThis.__probeMark || null;'))
    typeof mark === 'string' && mark.indexOf('realdevice-') === 0
      ? ok('两次 evaluate 共享全局', mark)
      : bad('第二次 evaluate 读不到第一次写的全局 ⇒ 注入式探针不可用', JSON.stringify(mark))
  } catch (e) {
    bad('evaluate 写全局抛错', errText(e))
  }

  // ── 3. wx 可写性：假 mic 的前提 ──────────────────────────────────────────
  console.log('\n3) wx 能否被覆盖（假麦克风的前提）')
  const patch = await mp.evaluate(
    new Function(`
      var out = { caps: {}, errors: [] };
      try {
        out.caps.getRecorderManager = typeof wx.getRecorderManager;
        out.caps.createWebAudioContext = typeof wx.createWebAudioContext;
        out.caps.createInnerAudioContext = typeof wx.createInnerAudioContext;
        out.caps.request = typeof wx.request;
        out.frozen = Object.isFrozen(wx);
        out.sealed = Object.isSealed(wx);
        var d = Object.getOwnPropertyDescriptor(wx, 'getRecorderManager');
        out.descriptor = d ? { writable: !!d.writable, configurable: !!d.configurable, hasGetter: typeof d.get === 'function' } : null;
        var orig = wx.getRecorderManager;
        var fake = { __probe: true };
        wx.getRecorderManager = function () { return fake; };
        // 业务代码用的是「调用」，不是「取属性」：小程序会把赋进去的函数再包一层，
        // 所以 patchedByIdentity 通常为 false，但只要调用返回我们的对象就算注入成功。
        out.patched = wx.getRecorderManager() === fake;
        out.patchedByIdentity = wx.getRecorderManager === fake;
        wx.getRecorderManager = orig;
        out.restoredCall = wx.getRecorderManager() !== fake;
        out.restoredIdentity = wx.getRecorderManager === orig;
      } catch (e) {
        out.errors.push(String((e && e.message) || e));
      }
      return out;
    `)
  )

  if (patch && patch.descriptor && patch.descriptor.writable && patch.patched) {
    ok(
      'getRecorderManager 可覆盖且调用返回假对象',
      `writable=${patch.descriptor.writable} frozen=${patch.frozen}`
    )
    patch.patchedByIdentity === false &&
      console.log('         （读属性拿到的是包装函数、不是我们塞进去的那个 —— 正常，业务走的是调用）')
  } else {
    bad(
      'getRecorderManager 覆盖失败 ⇒ 假 mic 这条路在真机上不通',
      JSON.stringify(patch && (patch.descriptor || patch.errors))
    )
  }
  patch && patch.restoredCall
    ? ok('覆盖后能还原（不污染后续脚本）', patch.restoredIdentity ? '' : '按调用判，属性恒等不成立')
    : soft('还原失败，建议重连一次')
  if (patch && patch.caps) {
    console.log(`         能力：${JSON.stringify(patch.caps)}`)
  }

  // ── 4. mockWxMethod ──────────────────────────────────────────────────────
  console.log('\n4) mockWxMethod（授权 / 录音 / 支付分支只能靠它）')
  try {
    await mp.mockWxMethod('getSystemInfoSync', { brand: 'PROBE-MOCK', model: 'probe' })
    const mocked = await mp.callWxMethod('getSystemInfoSync')
    await mp.restoreWxMethod('getSystemInfoSync')
    mocked && mocked.brand === 'PROBE-MOCK'
      ? ok('mockWxMethod 生效', `brand=${mocked.brand}`)
      : bad('mockWxMethod 调用了但没生效', JSON.stringify(mocked && mocked.brand))
  } catch (e) {
    try {
      await mp.restoreWxMethod('getSystemInfoSync')
    } catch (e2) {
      /* 还原失败不影响结论 */
    }
    bad('mockWxMethod 抛错', errText(e))
  }

  // ── 5. 软探针：元素查询 + 截图（真机断言的实际手感） ──────────────────────
  console.log('\n5) 元素查询 / 截图（软探针，失败只告警）')
  try {
    const page = await mp.currentPage()
    if (!page) {
      soft('没有当前页面，跳过元素查询（先手动打开任意页面）')
    } else {
      const views = await page.$$('view')
      const nodes = views ? views.length : 0
      nodes > 0 ? ok('page.$$ 能查到节点', `${nodes} 个 view`) : soft('查不到节点（页面可能没渲染完）')
    }
  } catch (e) {
    soft('元素查询失败', errText(e))
  }

  try {
    if (!fs.existsSync(SHOT_DIR)) fs.mkdirSync(SHOT_DIR, { recursive: true })
    const file = path.join(SHOT_DIR, SIM_ONLY ? 'probe-sim.png' : 'probe-realdevice.png')
    await mp.screenshot({ path: file })
    fs.existsSync(file) ? ok('screenshot 落盘', file) : soft('screenshot 没报错但没落盘')
  } catch (e) {
    soft('screenshot 失败（视觉验收就得手截）', errText(e))
  }

  // ── 收尾：只断 ws，不 close（close 会连开发者工具一起关掉） ────────────────
  mp.disconnect()

  console.log(
    `\n==== ${pass} 通过 / ${warn} 告警 / ${fail} 失败 ====\n` +
      (fail === 0
        ? '结论：真机自动化通道可用' +
          (SIM_ONLY ? '（当前只验了模拟器，去掉 --sim 再跑一次才算数）' : '') +
          '。'
        : '结论：至少一条不通，别急着搬整套脚本 —— 先按上面失败项定位。')
  )
  process.exit(fail)
})().catch((e) => {
  console.error(`\n[FATAL] ${errText(e)}`)
  console.error('        最常见：自动化端口没起（cli.bat auto --auto-port 9420）、工具没开服务端口。')
  process.exit(1)
})
