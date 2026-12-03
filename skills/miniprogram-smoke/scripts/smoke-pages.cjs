/**
 * 小程序全页巡检（通用版）
 *
 * 前置：
 *   1. 产物已构建，微信开发者工具已打开项目（miniprogramRoot 指向产物目录）；
 *   2. 工具「设置 → 安全设置」开启服务端口；
 *   3. 已安装 miniprogram-automator（未列入依赖时按需安装）；
 *   4. 另开终端起自动化端口：
 *        "C:\Program Files (x86)\Tencent\微信web开发者工具\cli.bat" auto \
 *          --project "<项目绝对路径>" --auto-port 9420
 *
 * ⚠️ 不要改用 automator.launch()：Windows 下它直接 spawn cli.bat 会 ENOENT。
 *
 * 用法：
 *   node smoke-pages.cjs --app-json dist/weapp/app.json --out mp-shots
 *   node smoke-pages.cjs --exclude demo/ --wait 2000
 *
 * 退出码：有白屏 / 失败 = 1，否则 0（跳转异常只标 REDIRECT）。
 */
const fs = require('fs')
const path = require('path')

const NAV_TIMEOUT_MS = 20000
const QUERY_TIMEOUT_MS = 10000

function parseArgs(argv) {
  const out = { _: [] }
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i]
    if (!arg.startsWith('--')) {
      out._.push(arg)
      continue
    }
    const body = arg.slice(2)
    const eq = body.indexOf('=')
    if (eq >= 0) {
      out[body.slice(0, eq)] = body.slice(eq + 1)
      continue
    }
    const next = argv[i + 1]
    if (next && !next.startsWith('--')) {
      out[body] = next
      i += 1
    } else {
      out[body] = true
    }
  }
  return out
}

function loadAutomator() {
  const custom = process.env.MP_AUTOMATOR
  try {
    return require(custom || 'miniprogram-automator')
  } catch (e) {
    console.error('[smoke] 找不到 miniprogram-automator。')
    console.error('        安装：pnpm add -D miniprogram-automator')
    console.error('        或用 MP_AUTOMATOR 指向已有模块。')
    process.exit(2)
  }
}

function withTimeout(promise, ms, label) {
  let timer
  const guard = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(`${label} 超时（${ms}ms）`)), ms)
  })
  return Promise.race([promise, guard]).finally(() => clearTimeout(timer))
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const errText = (e) => String((e && e.message) || e)

function readPages(appJsonPath) {
  const doc = JSON.parse(fs.readFileSync(appJsonPath, 'utf8'))
  const normalize = (p) => '/' + String(p || '').replace(/^\/+/, '')
  const tabPages = new Set(
    (((doc.tabBar && doc.tabBar.list) || []).map((x) => normalize(x.pagePath)))
  )

  const pages = []
  const seen = new Set()
  const push = (raw) => {
    const route = normalize(raw)
    if (!route || seen.has(route)) return
    seen.add(route)
    pages.push({ path: route, tab: tabPages.has(route) })
  }

  ;(doc.pages || []).forEach(push)
  ;(doc.subPackages || doc.subpackages || []).forEach((sp) => {
    const root = String(sp.root || '').replace(/\/+$/, '')
    ;(sp.pages || []).forEach((p) => push(root ? `${root}/${p}` : p))
  })
  return pages
}

function splitList(value) {
  if (!value || value === true) return []
  return String(value)
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean)
}

(async () => {
  const args = parseArgs(process.argv.slice(2))
  if (args.help) {
    console.log(
      [
        '用法：node smoke-pages.cjs [选项]',
        '  --app-json <path>  产物入口，默认 dist/weapp/app.json（或 MP_APP_JSON）',
        '  --ws <url>         自动化端口，默认 ws://127.0.0.1:9420（或 MP_WS_ENDPOINT）',
        '  --out <dir>        截图目录，默认 mp-shots（或 MP_SHOT_DIR）',
        '  --wait <ms>        每页等待，默认 1600',
        '  --exclude <list>   逗号分隔，按路径子串排除',
        '  --only <list>      逗号分隔，只跑匹配路径',
      ].join('\n')
    )
    process.exit(0)
  }

  const cwd = process.cwd()
  const appJsonPath = path.resolve(
    cwd,
    args['app-json'] || process.env.MP_APP_JSON || path.join('dist', 'weapp', 'app.json')
  )
  const wsEndpoint = args.ws || process.env.MP_WS_ENDPOINT || 'ws://127.0.0.1:9420'
  const shotDir = path.resolve(cwd, args.out || process.env.MP_SHOT_DIR || 'mp-shots')
  const waitMs = Number(args.wait || 1600)
  const exclude = splitList(args.exclude || process.env.MP_EXCLUDE)
  const only = splitList(args.only || process.env.MP_ONLY)

  if (!fs.existsSync(appJsonPath)) {
    console.error(`[smoke] 找不到产物入口：${appJsonPath}`)
    console.error('        先构建，或用 --app-json 指向正确的 app.json。')
    process.exit(2)
  }

  const allPages = readPages(appJsonPath)
  const pages = allPages.filter((p) => {
    if (only.length && !only.some((t) => p.path.includes(t))) return false
    if (exclude.length && exclude.some((t) => p.path.includes(t))) return false
    return true
  })

  if (!pages.length) {
    console.error('[smoke] 过滤后没有可跑页面。')
    process.exit(2)
  }

  if (!fs.existsSync(shotDir)) fs.mkdirSync(shotDir, { recursive: true })

  const automator = loadAutomator()
  let mp
  try {
    mp = await automator.connect({ wsEndpoint })
  } catch (e) {
    console.error(`[smoke] 连接失败：${errText(e)}`)
    console.error('        检查：cli auto 是否已起、窗口是否先打开、服务端口是否开启。')
    process.exit(2)
  }
  console.log(`[smoke] 已连接 ${wsEndpoint}`)
  console.log(`[smoke] 页面 ${pages.length} 个（产物 ${appJsonPath}）\n`)

  let current = ''
  const consoleErrors = []
  const exceptions = []

  try {
    mp.on('console', (msg) => {
      if (msg.type === 'error') {
        consoleErrors.push(`[${current}] ${(msg.args || []).join(' ')}`)
      }
    })
  } catch (e) {
    /* 该版本可能不支持 console 事件 */
  }

  try {
    mp.on('exception', (err) => {
      exceptions.push(`[${current}] ${err.message || JSON.stringify(err)}`)
    })
  } catch (e) {
    /* 同上 */
  }

  const results = []

  for (const p of pages) {
    current = p.path
    let status = 'ok'
    let detail = ''

    try {
      if (p.tab) {
        await withTimeout(mp.switchTab(p.path), NAV_TIMEOUT_MS, `switchTab ${p.path}`)
      } else {
        await withTimeout(mp.reLaunch(p.path), NAV_TIMEOUT_MS, `reLaunch ${p.path}`)
      }
      await sleep(waitMs)

      const page = await withTimeout(mp.currentPage(), QUERY_TIMEOUT_MS, 'currentPage')
      const actual = (page && page.path) || ''

      if (actual !== p.path.slice(1)) {
        status = 'redirect'
        detail = `落到 ${actual || '(无)'}`
      } else {
        // Taro / React 的业务状态在组件与 store 里，page.data() 读不到，只能元素断言
        const views = await withTimeout(page.$$('view'), QUERY_TIMEOUT_MS, '$$view')
        const texts = await withTimeout(page.$$('text'), QUERY_TIMEOUT_MS, '$$text')
        detail = `view ${views.length} / text ${texts.length}`
        if (views.length === 0) {
          status = 'blank'
          detail += '  ← 可能白屏'
        }
      }

      try {
        const name = p.path.slice(1).replace(/[\\/]/g, '_') + '.png'
        await mp.screenshot({ path: path.join(shotDir, name) })
      } catch (e) {
        detail += '（截图失败）'
      }
    } catch (e) {
      status = 'fail'
      detail = errText(e)
    }

    const mark = status === 'ok' ? 'OK  ' : status.toUpperCase()
    console.log(`[${mark}] ${p.path.padEnd(42)} ${detail}`)
    results.push({ ...p, status, detail })
  }

  console.log('\n================ 汇总 ================')
  const bad = results.filter((r) => r.status === 'fail' || r.status === 'blank')
  const redirects = results.filter((r) => r.status === 'redirect')
  console.log(
    `页面总数 ${results.length}，正常 ${results.length - bad.length - redirects.length}，` +
      `白屏/失败 ${bad.length}，跳转异常 ${redirects.length}`
  )

  console.log(consoleErrors.length ? `\n--- console.error（${consoleErrors.length} 条）---` : '\nconsole.error：无')
  consoleErrors.slice(0, 20).forEach((e) => console.log(e))

  console.log(exceptions.length ? `\n--- 页面异常（${exceptions.length} 条）---` : '页面异常：无')
  exceptions.slice(0, 20).forEach((e) => console.log(e))

  console.log(`\n截图目录：${shotDir}`)

  try {
    mp.disconnect()
  } catch (e) {
    /* ignore */
  }
  process.exit(bad.length ? 1 : 0)
})().catch((e) => {
  console.error('[smoke] 失败:', errText(e))
  process.exit(1)
})
