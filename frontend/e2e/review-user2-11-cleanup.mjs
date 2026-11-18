import { launch, shot, STATE } from './review-user2-lib.mjs'

/**
 * 第十一步：清理。删掉我建的笔记本（连带上传的 docx），退出登录，
 * 并确认列表为空、localStorage 里的 token 被清掉。
 */
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = { dialogs: [] }
try {
  page.on('dialog', async (d) => {
    out.dialogs.push({ type: d.type(), message: d.message() })
    await d.accept()
  })

  await page.goto('http://localhost:5173/', { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1800)
  // 如果在工作区，先返回
  const back = page.getByRole('button', { name: '← 返回笔记本' })
  if (await back.count()) {
    await back.click()
    await page.waitForTimeout(1000)
  }
  await shot(page, '43-home-before-cleanup')

  // 打开卡片菜单 → 删除
  await page.locator('.notebook-card__menu-trigger').first().click()
  await page.waitForTimeout(400)
  await shot(page, '44-card-menu-open')
  const del = page.getByRole('menuitem', { name: '删除' })
  await del.click()
  await page.waitForTimeout(2500)
  await shot(page, '45-after-delete')

  out.afterDelete = await page.evaluate(() => ({
    body: document.body.innerText.slice(0, 400),
    cards: document.querySelectorAll('.notebook-card').length,
    activeNotebookId: localStorage.getItem('notebook_active_id'),
    convKeys: Object.keys(localStorage).filter((k) => k.startsWith('chat_conversation_id')),
  }))
  out.apiAfterDelete = log.api.filter((x) => x.includes('/api/notebooks')).slice(-5)

  // 退出登录
  await page.getByRole('button', { name: '退出' }).first().click()
  await page.waitForTimeout(1500)
  out.afterLogout = await page.evaluate(() => ({
    body: document.body.innerText.slice(0, 300),
    hasLoginForm: Boolean(document.querySelector('.login__form')),
    keys: Object.keys(localStorage),
  }))
  await shot(page, '46-after-logout')

  // 复核：直接看接口（页面已登出，token 应该没了 → 401 也说明清理生效）
  console.log(JSON.stringify(out, null, 2))
} finally {
  await browser.close()
}
