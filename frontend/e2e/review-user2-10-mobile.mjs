import { launch, shot, saveJson, STATE } from './review-user2-lib.mjs'

/**
 * 第十步：移动端 390×844（iPhone 12 宽度）走查：
 * 首屏 → 工作区 → 会话 → 展开来源，记录横向溢出、可点区域尺寸、聊天区是否被侧栏挤没。
 */
const { browser, ctx, page, log } = await launch({ viewport: { width: 390, height: 844 }, hasTouch: true, storageState: STATE })
const out = {}
try {
  await page.goto('http://localhost:5173/', { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(2200)
  out.home = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth,
    body: document.body.innerText.slice(0, 300),
  }))
  await shot(page, '38-mobile-home')

  await page.getByText('数据库系统原理 · 期末复习', { exact: true }).first().click()
  await page.waitForTimeout(2200)
  out.workspace = await page.evaluate(() => {
    const r = (s) => {
      const el = document.querySelector(s)
      if (!el) return null
      const b = el.getBoundingClientRect()
      return { x: Math.round(b.x), y: Math.round(b.y), w: Math.round(b.width), h: Math.round(b.height) }
    }
    return {
      scrollWidth: document.documentElement.scrollWidth,
      sidebar: r('.workspace__sidebar'),
      chat: r('.workspace__chat'),
      input: r('.input-bar'),
      msgList: r('.message-list'),
      buttons: [...document.querySelectorAll('button')].map((b) => {
        const bb = b.getBoundingClientRect()
        return { t: b.innerText.trim().slice(0, 12), w: Math.round(bb.width), h: Math.round(bb.height) }
      }).filter((b) => b.w > 0),
      body: document.body.innerText.slice(0, 600),
    }
  })
  await shot(page, '39-mobile-workspace')

  // 打开历史会话
  const item = page.locator('.conversation-list__item').first()
  if (await item.count()) {
    await item.click()
    await page.waitForTimeout(2000)
  }
  await shot(page, '40-mobile-conversation')
  out.conv = await page.evaluate(() => {
    const r = (s) => {
      const el = document.querySelector(s)
      if (!el) return null
      const b = el.getBoundingClientRect()
      return { y: Math.round(b.y), h: Math.round(b.height) }
    }
    return {
      scrollWidth: document.documentElement.scrollWidth,
      scrollHeight: document.documentElement.scrollHeight,
      msgList: r('.message-list'),
      input: r('.input-bar'),
      bubbleWidth: Math.round(document.querySelector('.msg')?.getBoundingClientRect().width || 0),
    }
  })

  // 展开来源
  const src = page.locator('.sources__summary').first()
  if (await src.count()) {
    await src.click()
    await page.waitForTimeout(600)
  }
  await shot(page, '41-mobile-sources-expanded')
  out.sources = await page.evaluate(() => ({ scrollWidth: document.documentElement.scrollWidth, scrollHeight: document.documentElement.scrollHeight }))

  // 输入框聚焦并输入，看是否被遮挡/是否触发缩放（viewport meta 有）
  await page.locator('textarea').fill('考试范围是什么？')
  await page.waitForTimeout(400)
  await shot(page, '42-mobile-typed')
  out.typed = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    active: document.activeElement?.tagName,
    inputTop: Math.round(document.querySelector('.input-bar').getBoundingClientRect().top),
    innerHeight,
  }))

  saveJson('10-mobile.json', { ...out, log })
  console.log(JSON.stringify(out, null, 2))
} finally {
  await browser.close()
}
