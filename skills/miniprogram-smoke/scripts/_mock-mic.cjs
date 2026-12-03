/**
 * 假麦克风（假 RecorderManager）注入器 —— 模拟器 / 真机调试下有效。
 *
 * <h3>为什么这条路成立</h3>
 * <ol>
 *   <li>`wx.getRecorderManager` 的 descriptor 是 `writable: true / configurable: true`，
 *       `wx` 没有 frozen / sealed ⇒ 可以直接覆盖；</li>
 *   <li>Taro 的 API 包装把每个 API 写成「调用时才读属性」⇒ 覆盖 `wx.getRecorderManager` 之后，
 *       业务里的 `Taro.getRecorderManager()` 同样拿到假对象，**不用改一行业务代码**；</li>
 *   <li>假帧走 `onFrameRecorded`，音量计算 / WS 上行 / 节拍条 / 断句 fallback 全链路被真实驱动。</li>
 * </ol>
 *
 * <h3>用不了的地方</h3>
 * - **页面已经把 manager 存进 ref 之后**：业务通常「首次 start 时才 getRecorderManager()」，
 *   所以必须在**进页面 / 点开始之前**注入；已经录过一次的页面要重新进入。
 * - **真实 ASR 转写**：正弦音只会让后端 ASR 返回空或乱码，需要喂真人声 PCM。
 *
 * <h3>判注入是否成功</h3>
 * 看**调用**：`wx.getRecorderManager()` 返回假对象。不要比较属性恒等 ——
 * 小程序会把赋进 `wx` 的函数再包一层，`wx.getRecorderManager === fake` 恒为 false。
 */

/** 默认参数：1.5s 说话 + 0.8s 静音循环，够触发一次 VAD 断句 */
const DEFAULTS = {
  frameMs: 40,
  speakMs: 1500,
  silenceMs: 800,
  /** 0.30 的正弦幅度 ≈ computeVolume 0.2~0.4，波形明显但不炸 */
  amplitude: 0.3,
  /** 声纹：stop 时给一个合成 wav 的临时路径 */
  wavSeconds: 8,
}

/**
 * 注入假 mic。
 *
 * @param {import('miniprogram-automator').MiniProgram} mp
 * @param {object} [options]
 * @param {number} [options.frameMs=40]   每帧时长（毫秒）
 * @param {number} [options.speakMs=1500] 一轮里「说话」的时长
 * @param {number} [options.silenceMs=800] 一轮里「静音」的时长
 * @returns {Promise<{patched: boolean, descriptor: object|null}>}
 */
function installFakeMic(mp, options = {}) {
  const opt = { ...DEFAULTS, ...options }

  return mp.evaluate(function (o) {
    // ⚠️ 本函数体会被 toString 送到小程序逻辑层执行：不能引用外部变量，用 ES5 写更稳
    var SR = 16000
    var state = {
      frameMs: o.frameMs,
      speakMs: o.speakMs,
      silenceMs: o.silenceMs,
      amplitude: o.amplitude,
      // ⚠️ 这个字段漏了就变成 `new ArrayBuffer(NaN)` → 长度 0 →
      //    第一句 setUint8 就抛 "Offset is outside the bounds of the DataView"
      wavSeconds: o.wavSeconds || 8,
      cursorMs: 0,
      timer: null,
      started: false,
      startOpts: null,
      cbFrame: null,
      cbStop: null,
      cbError: null,
      cbStart: null,
      stats: { frames: 0, bytes: 0, stops: 0, starts: 0, volumeSum: 0 },
      wavPath: null,
    }

    /** 画一帧 PCM：说话段 = 220Hz 基波 + 二次谐波；静音段 = 近乎零的底噪 */
    function makeFrame(frameMs) {
      var n = Math.round((SR * frameMs) / 1000)
      var buf = new ArrayBuffer(n * 2)
      var view = new Int16Array(buf)
      var cycle = state.speakMs + state.silenceMs
      var t0 = state.cursorMs
      for (var i = 0; i < n; i++) {
        var tMs = t0 + (i * 1000) / SR
        var phase = tMs % cycle
        var s
        if (phase < state.speakMs) {
          // 说话段：包络 0.6~1.0 缓慢起伏，听起来才像句子而不是长鸣
          var env = 0.6 + 0.4 * Math.sin((2 * Math.PI * tMs) / 900)
          var tt = tMs / 1000
          s =
            state.amplitude *
            env *
            (0.75 * Math.sin(2 * Math.PI * 220 * tt) + 0.25 * Math.sin(2 * Math.PI * 440 * tt))
        } else {
          s = 0.0004 // 静音段留极小底噪，避免后端 VAD 认为「音频断了」
        }
        view[i] = Math.max(-32768, Math.min(32767, Math.round(s * 32767)))
      }
      state.cursorMs = t0 + frameMs
      return buf
    }

    function tick() {
      if (!state.started || !state.cbFrame) return
      var buf = makeFrame(state.frameMs)
      state.stats.frames += 1
      state.stats.bytes += buf.byteLength
      try {
        state.cbFrame({ frameBuffer: buf })
      } catch (e) {
        if (state.cbError) state.cbError({ errMsg: 'fake-mic onFrameRecorded: ' + e })
      }
    }

    /** ArrayBuffer → base64（自己实现，不依赖已废弃的 wx.arrayBufferToBase64） */
    function toBase64(ab) {
      var B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'
      var bytes = new Uint8Array(ab)
      var parts = []
      var i = 0
      for (; i + 2 < bytes.length; i += 3) {
        var n = (bytes[i] << 16) | (bytes[i + 1] << 8) | bytes[i + 2]
        parts.push(
          B64.charAt((n >> 18) & 63) +
            B64.charAt((n >> 12) & 63) +
            B64.charAt((n >> 6) & 63) +
            B64.charAt(n & 63)
        )
      }
      var rest = bytes.length - i
      if (rest === 1) {
        var n1 = bytes[i] << 16
        parts.push(B64.charAt((n1 >> 18) & 63) + B64.charAt((n1 >> 12) & 63) + '==')
      } else if (rest === 2) {
        var n2 = (bytes[i] << 16) | (bytes[i + 1] << 8)
        parts.push(
          B64.charAt((n2 >> 18) & 63) +
            B64.charAt((n2 >> 12) & 63) +
            B64.charAt((n2 >> 6) & 63) +
            '='
        )
      }
      return parts.join('')
    }

    /** 合成一段 wav（16k/16bit/mono）写到 usr，给声纹那条「要一个音频文件」的链路用 */
    function writeFakeWav(seconds) {
      var secs = Number(seconds) > 0 ? Number(seconds) : 8
      if (state.wavPath) return state.wavPath
      var n = Math.round(SR * secs)
      var dataBytes = n * 2
      var ab = new ArrayBuffer(44 + dataBytes)
      var dv = new DataView(ab)
      function str(off, s) {
        for (var i = 0; i < s.length; i++) dv.setUint8(off + i, s.charCodeAt(i))
      }
      str(0, 'RIFF')
      dv.setUint32(4, 36 + dataBytes, true)
      str(8, 'WAVE')
      str(12, 'fmt ')
      dv.setUint32(16, 16, true)
      dv.setUint16(20, 1, true)
      dv.setUint16(22, 1, true)
      dv.setUint32(24, SR, true)
      dv.setUint32(28, SR * 2, true)
      dv.setUint16(32, 2, true)
      dv.setUint16(34, 16, true)
      str(36, 'data')
      dv.setUint32(40, dataBytes, true)
      for (var i2 = 0; i2 < n; i2++) {
        var tMs = (i2 * 1000) / SR
        var keep = tMs % (state.speakMs + state.silenceMs) < state.speakMs
        var v = keep
          ? state.amplitude *
            Math.sin((2 * Math.PI * 220 * tMs) / 1000) *
            (0.6 + 0.4 * Math.sin((2 * Math.PI * tMs) / 900))
          : 0.0004
        dv.setInt16(44 + i2 * 2, Math.round(v * 32767), true)
      }
      // ⚠️ 不要依赖 `wx.arrayBufferToBase64`：新基础库里已不保证存在，
      //    缺失时它返回 undefined，writeFileSync 会抛错，而上层 catch 一吞就变成
      //    「onStop 里 tempFilePath 是 undefined」这种极难定位的现场。
      var base64 = toBase64(ab)
      var path = wx.env.USER_DATA_PATH + '/fake-mic-' + secs + 's.wav'
      wx.getFileSystemManager().writeFileSync(path, base64, 'base64')
      state.wavPath = path
      return path
    }

    var fake = {
      __mockMic: true,
      onStart: function (cb) {
        state.cbStart = cb
      },
      onResume: function () {},
      onPause: function () {},
      onInterruptionBegin: function () {},
      onInterruptionEnd: function () {},
      offStart: function () {
        state.cbStart = null
      },
      offStop: function () {
        state.cbStop = null
      },
      offError: function () {
        state.cbError = null
      },
      onFrameRecorded: function (cb) {
        state.cbFrame = cb
      },
      onStop: function (cb) {
        state.cbStop = cb
      },
      onError: function (cb) {
        state.cbError = cb
      },
      start: function (opts) {
        if (state.started) {
          if (state.cbError) state.cbError({ errMsg: 'operateRecorder:fail The recorder is recording' })
          return
        }
        state.started = true
        state.startOpts = opts || {}
        state.stats.starts += 1
        state.cursorMs = 0
        if (state.cbStart) state.cbStart()
        state.timer = setInterval(tick, state.frameMs)
      },
      pause: function () {
        state.started = false
        if (state.timer) clearInterval(state.timer)
        state.timer = null
      },
      resume: function () {
        if (state.started || !state.timer) return
        state.started = true
        state.timer = setInterval(tick, state.frameMs)
      },
      stop: function () {
        if (!state.started) {
          // 真实微信对没在录的 stop 会走 onError，这里如实复刻
          if (state.cbError) state.cbError({ errMsg: 'operateRecorder:fail recorder is not recording' })
          return
        }
        state.started = false
        if (state.timer) clearInterval(state.timer)
        state.timer = null
        state.stats.stops += 1
        var fmt = (state.startOpts && state.startOpts.format) || 'PCM'
        var seconds = ((state.startOpts && state.startOpts.duration) || 1000) / 1000
        var path
        try {
          path = writeFakeWav(fmt.toUpperCase() === 'PCM' ? state.wavSeconds : seconds)
        } catch (e) {
          // 别静默吞：上层只看到 tempFilePath undefined，现场无从查起
          state.wavError = String((e && e.message) || e)
          path = undefined
        }
        var self = state
        // 真实 onStop 是异步投递的：业务里「先 stop 再置位」的时序才测得出问题
        setTimeout(function () {
          if (self.cbStop) self.cbStop({ tempFilePath: path, duration: seconds, fileSize: 0 })
        }, 30)
      },
    }

    var before = Object.getOwnPropertyDescriptor(wx, 'getRecorderManager')
    wx.getRecorderManager = function () {
      return fake
    }
    // 暴露给后续 evaluate 读统计
    wx.__mockMic = state
    wx.__mockMicReal = fake

    return {
      patched: wx.getRecorderManager() === fake,
      descriptor: before
        ? { writable: !!before.writable, configurable: !!before.configurable }
        : null,
    }
  }, opt)
}

/** 恢复真实 recorder（不恢复也能用，因为进程结束就没了） */
function uninstallFakeMic(mp) {
  return mp.evaluate(function () {
    if (wx.__mockMicReal && wx.__mockMic) {
      // 停掉在跑的定时器，避免页面卸载后还在产帧
      wx.__mockMic.started = false
    }
    return true
  })
}

/** 读累计统计（帧数 / 字节数 / start、stop 次数） */
function readFakeMicStats(mp) {
  return mp.evaluate(function () {
    if (!wx.__mockMic) return null
    return JSON.parse(JSON.stringify(wx.__mockMic.stats))
  })
}

module.exports = { installFakeMic, uninstallFakeMic, readFakeMicStats }
