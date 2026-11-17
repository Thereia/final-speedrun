import { shot } from './review-user-lib.mjs'

/**
 * 提问并观察，直到出现「完整回答」或「错误横幅」，或超时。
 * 返回时间线、耗时、以及界面上最终留下的回答文本。
 */
export async function ask(page, question, { prefix, maxWaitMs = 180000, shotAt = [5, 10, 20, 30, 45, 60, 90, 120] } = {}) {
  const out = { question, timeline: [], shots: [] }
  const area = () =>
    page.evaluate(() => {
      const main = document.querySelector('.chat-box') || document.querySelector('.workspace__main') || document.body
      const assistants = [...document.querySelectorAll('.msg--assistant')]
      const last = assistants[assistants.length - 1]
      const text = main.innerText.replace(/\n{2,}/g, '\n')
      return {
        body: text.slice(0, 6000),
        assistantCount: assistants.length,
        lastAssistantLen: last ? last.innerText.length : 0,
        lastAssistantText: last ? last.innerText.slice(0, 4000) : '',
        stage: document.querySelector('.chat-box__stage')?.innerText?.trim() ?? null,
        waiting: !!document.querySelector('.chat-box__waiting'),
        errorBanner: /连接中断|出错|失败|重试/.test(text) ? text.split('\n').find((l) => /连接中断|出错|失败|重试/.test(l)) ?? null : null,
        sendDisabled: document.querySelector('.input-bar__send')?.disabled ?? null,
        sources: [...document.querySelectorAll('[class*="source"], [class*="citation"]')].map((e) => e.innerText.trim().slice(0, 120)).filter(Boolean).slice(0, 8),
      }
    })

  const input = page.locator('.input-bar textarea, textarea').first()
  await input.fill(question)
  const t0 = Date.now()
  await page.locator('.input-bar__send').click()
  let mi = 0
  let lastBody = ''
  let firstToken = null
  let terminal = null
  let stableLen = -1
  let stableCount = 0
  while (Date.now() - t0 < maxWaitMs) {
    const s = await area()
    const el = Math.round((Date.now() - t0) / 100) / 10
    if (s.body !== lastBody || s.stage) {
      lastBody = s.body
      out.timeline.push({
        t: el,
        stage: s.stage,
        waiting: s.waiting,
        len: s.lastAssistantLen,
        errorBanner: s.errorBanner,
        tail: s.body.slice(-200).replace(/\n/g, ' | '),
      })
    }
    if (firstToken === null && s.lastAssistantLen > 0) firstToken = el
    if (mi < shotAt.length && el >= shotAt[mi]) {
      const name = `${prefix}-t${String(shotAt[mi]).padStart(3, '0')}s`
      await shot(page, name)
      out.shots.push(name.endsWith('.png') ? name : `${name}.png`)
      mi++
    }
    if (s.errorBanner && !s.waiting) {
      terminal = { kind: 'error', t: el, banner: s.errorBanner }
      break
    }
    // 结束判定：没有等待/阶段提示，且回答长度连续 3 次采样（约 1.2s）不再变化
    if (!s.waiting && !s.stage && s.lastAssistantLen > 0 && el > 2) {
      if (s.lastAssistantLen === stableLen) stableCount++
      else {
        stableLen = s.lastAssistantLen
        stableCount = 0
      }
      if (stableCount >= 3) {
        terminal = { kind: 'answer', t: el }
        break
      }
    } else {
      stableCount = 0
    }
    await page.waitForTimeout(400)
  }
  const final = await area()
  out.firstToken = firstToken
  out.terminal = terminal ?? { kind: 'timeout', t: (Date.now() - t0) / 1000 }
  out.final = final
  await shot(page, `${prefix}-final`)
  return out
}
