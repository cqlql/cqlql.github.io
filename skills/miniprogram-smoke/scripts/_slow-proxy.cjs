/**
 * 慢代理：转发到本地后端，每个请求延迟 N ms 再回。
 *
 * 用途：本地后端太快（~50ms），骨架 / 旧数据的窗口一闪而过，automator 的 RPC 往返
 * 比它还慢，抓不到。把产物里的接口地址临时指到本代理，就能判断「返回瞬间到底是什么」。
 *
 * 用法：
 *   node _slow-proxy.cjs [listenPort=7106] [targetPort=7005] [delayMs=1500]
 *   环境变量：MP_PROXY_TARGET_HOST（默认 127.0.0.1）、MP_PROXY_LISTEN_HOST（默认 127.0.0.1）
 */
const http = require('http')

const PORT = Number(process.argv[2] || 7106)
const TARGET = Number(process.argv[3] || 7005)
const DELAY = Number(process.argv[4] || 1500)
const TARGET_HOST = process.env.MP_PROXY_TARGET_HOST || '127.0.0.1'
const LISTEN_HOST = process.env.MP_PROXY_LISTEN_HOST || '127.0.0.1'

http
  .createServer((req, res) => {
    const chunks = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', () => {
      const body = Buffer.concat(chunks)
      const headers = { ...req.headers, host: `${TARGET_HOST}:${TARGET}` }
      delete headers['content-length']
      if (body.length) headers['content-length'] = String(body.length)

      const upstream = http.request(
        { host: TARGET_HOST, port: TARGET, path: req.url, method: req.method, headers },
        (up) => {
          const bufs = []
          up.on('data', (d) => bufs.push(d))
          up.on('end', () => {
            const payload = Buffer.concat(bufs)
            setTimeout(() => {
              res.writeHead(up.statusCode || 502, up.headers)
              res.end(payload)
            }, DELAY)
          })
        }
      )
      upstream.on('error', (e) => {
        setTimeout(() => {
          res.writeHead(502, { 'content-type': 'application/json' })
          res.end(JSON.stringify({ code: 502, message: 'proxy: ' + e.message, data: null }))
        }, DELAY)
      })
      if (body.length) upstream.write(body)
      upstream.end()
    })
  })
  .listen(PORT, LISTEN_HOST, () =>
    console.log(`slow proxy ${LISTEN_HOST}:${PORT} -> ${TARGET_HOST}:${TARGET} (+${DELAY}ms)`)
  )
