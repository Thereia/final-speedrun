import { describe, expect, it } from 'vitest'
import { renderMarkdown } from '../lib/markdown'

describe('markdown 渲染', () => {
  it('行内公式 \\(...\\) 渲染成 KaTeX 节点', () => {
    const html = renderMarkdown('时间片为 \\(q\\) 时最坏等待')
    expect(html).toContain('katex')
    expect(html).not.toContain('\\(q\\)')
  })

  it('独立公式 \\[...\\] 渲染成块级 KaTeX', () => {
    const html = renderMarkdown('\\[ R_{worst} \\approx (n-1)\\cdot q \\]')
    expect(html).toContain('katex-display')
    expect(html).not.toContain('\\[')
  })

  it('美元符号写法 $...$ 与 $$...$$ 同样支持', () => {
    expect(renderMarkdown('已知 $n=5$ 个进程')).toContain('katex')
    expect(renderMarkdown('$$E = mc^2$$')).toContain('katex-display')
  })

  it('普通 markdown 仍然工作', () => {
    const html = renderMarkdown('**加粗** 和 `代码`')
    expect(html).toContain('<strong>加粗</strong>')
    expect(html).toContain('<code>代码</code>')
  })

  it('代码块里的美元符号不被当成公式', () => {
    const html = renderMarkdown('```\nlet price = $100\n```')
    expect(html).toContain('<code')
    expect(html).not.toContain('katex')
  })

  it('行内代码里的美元符号不被当成公式', () => {
    const html = renderMarkdown('价格是 `$100` 元')
    expect(html).toContain('<code>$100</code>')
    expect(html).not.toContain('katex')
  })

  it('公式只输出一份文本，复制时不会被重复副本污染', () => {
    const html = renderMarkdown('公式 \\(q\\)')
    // 剥掉标签模拟「选中复制」拿到的文本。KaTeX 默认还会输出 MathML 和
    // <annotation> 里的 TeX 源码，同一个 q 会在复制结果里出现三遍。
    const copied = html.replace(/<[^>]+>/g, '').replace(/\s/g, '')
    expect(copied).toBe('公式q')
  })

  it('非法公式不会让整段渲染崩掉', () => {
    const html = renderMarkdown('坏公式 \\(\\frac{1}{\\) 后面还有文字')
    expect(html).toContain('后面还有文字')
  })

  it('原始 HTML 不透传（XSS 防护）', () => {
    const html = renderMarkdown('<script>alert(1)</script>')
    expect(html).not.toContain('<script>')
  })

  it('单个 $ 不会被误判成公式（金额场景）', () => {
    const html = renderMarkdown('这个班有 5 个学生，花了 $100')
    expect(html).toContain('$100')
  })

  it('把 [E1] 渲染成显示为 [1] 的可点链接', () => {
    const html = renderMarkdown('结论见 [E1]，另见 [E12]。')
    expect(html).toContain('class="citation"')
    expect(html).toContain('data-citation="1"')
    expect(html).toContain('data-citation="12"')
    expect(html).toContain('>[1]</a>')
  })

  it('旧数据里的裸 [1] 只有编号在本轮来源里才链接', () => {
    const linked = renderMarkdown('结论见 [1]，另见 [2]。', [], [1])
    expect(linked).toContain('data-citation="1"')
    expect(linked).not.toContain('data-citation="2"')
    expect(linked).toContain('[2]')
  })

  it('列表序号 [1] 不会被当成引用', () => {
    const html = renderMarkdown('1. 第一条\n2. 第二条')
    expect(html).not.toContain('data-citation')
  })

  it('不拆 markdown 链接 [1](url)', () => {
    const html = renderMarkdown('[1](https://example.com)', [], [1])
    expect(html).toContain('href="https://example.com"')
    expect(html).not.toContain('data-citation')
  })

  it('越界引用只加 data-invalid，不改正文', () => {
    const html = renderMarkdown('结论 [1]，另一处 [9]。', [9], [1, 9])
    expect(html).toContain('data-citation="1"')
    expect(html).toContain('data-citation="9" data-invalid="true"')
    // 正文文字没有被改写，只是角标多了标记
    expect(html).toContain('>[9]</a>')
  })

  it('**结论：** 这种全角标点写法也能加粗（markdown-it 的 CJK 边界问题）', () => {
    const html = renderMarkdown('**结论：**实验三计 100 分。')
    expect(html).toContain('<strong>结论</strong>：')
    expect(html).not.toContain('**结论')
  })

  it('代码块里的 **X：** 原样保留，不做规整', () => {
    const html = renderMarkdown('```\n**结论：**\n```')
    expect(html).toContain('**结论：**')
  })
})
