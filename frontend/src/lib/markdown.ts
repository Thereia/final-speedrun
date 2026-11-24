/**
 * Markdown 渲染器（含 LaTeX 公式）。
 *
 * 模型输出的公式用 `\(...\)`（行内）和 `\[...\]`（独立）包裹，也常见 `$...$`
 * 与 `$$...$$`。这四种都要转成 KaTeX 节点，否则学习助手里的公式全是裸反斜杠。
 *
 * 实现为 markdown-it 的行内/块级规则，而不是先做字符串替换：markdown-it 的
 * 规则链天然会把代码块和行内代码排除在外，替换法做不到这一点。
 */
import MarkdownIt from 'markdown-it'
import katex from 'katex'
// KaTeX 的字体与排版样式，缺了公式会叠成一团
import 'katex/dist/katex.min.css'
import type StateInline from 'markdown-it/lib/rules_inline/state_inline.mjs'
import type StateBlock from 'markdown-it/lib/rules_block/state_block.mjs'

const KATEX_OPTIONS = {
  // 公式写错时输出红色错误文本，而不是抛异常把整段渲染搞崩
  throwOnError: false,
  strict: false as const,
  trust: false,
  /**
   * 只输出 HTML 版公式，不输出 MathML 副本。
   *
   * KaTeX 默认同时渲染两份：MathML 给屏幕阅读器，HTML 给人看。复制时两边的文本
   * 连同 <annotation> 里的 TeX 源码会一起被选中，同一个公式在粘贴结果里出现三遍。
   * 实测（KaTeX 0.19.1）output: 'html' 后复制只剩一份正常文本。
   * 代价是失去 MathML 的读屏支持；本次以复制正确为先，可访问性若要补需要额外的
   * 复制事件处理，不属于最小改动。
   */
  output: 'html' as const,
}

function renderInlineMath(content: string): string {
  return katex.renderToString(content, { ...KATEX_OPTIONS, displayMode: false })
}

function renderBlockMath(content: string): string {
  return katex.renderToString(content, { ...KATEX_OPTIONS, displayMode: true })
}

/**
 * 行内公式：$...$ 或 \(...\)
 *
 * 不认 `$$`（交给块级规则），也不认落单的 `$`——"花了 $100" 这种金额不该变公式。
 */
function mathInline(state: StateInline, silent: boolean): boolean {
  const src = state.src
  const pos = state.pos

  let open: string
  let close: string
  let contentStart: number

  if (src[pos] === '\\' && src[pos + 1] === '(') {
    open = '\\('
    close = '\\)'
    contentStart = pos + 2
  } else if (src[pos] === '$' && src[pos + 1] !== '$') {
    open = '$'
    close = '$'
    contentStart = pos + 1
  } else {
    return false
  }

  const end = src.indexOf(close, contentStart)
  if (end < 0) return false

  const content = src.slice(contentStart, end)
  // 空公式、跨段落都不算
  if (!content.trim() || content.includes('\n\n')) return false

  if (!silent) {
    const token = state.push('math_inline', 'math', 0)
    token.content = content
    token.markup = open
  }
  state.pos = end + close.length
  return true
}

/**
 * 块级公式：$$...$$ 或 \[...\]
 *
 * 允许写成单行 `\[ x \]`，也允许开闭分隔符各占一行、中间跨多行。
 */
function mathBlock(
  state: StateBlock,
  startLine: number,
  endLine: number,
  silent: boolean,
): boolean {
  let pos = state.bMarks[startLine] + state.tShift[startLine]
  let max = state.eMarks[startLine]
  const first = state.src.slice(pos, max).trim()

  let openDelim: string
  let closeDelim: string
  if (first.startsWith('$$')) {
    openDelim = '$$'
    closeDelim = '$$'
  } else if (first.startsWith('\\[')) {
    openDelim = '\\['
    closeDelim = '\\]'
  } else {
    return false
  }

  if (silent) return true

  // 单行形式：\[ x \] 或 $$ x $$
  const afterOpen = first.slice(openDelim.length)
  if (afterOpen.includes(closeDelim)) {
    const content = afterOpen.slice(0, afterOpen.indexOf(closeDelim))
    const token = state.push('math_block', 'math', 0)
    token.block = true
    token.content = content
    token.markup = openDelim
    token.map = [startLine, startLine + 1]
    state.line = startLine + 1
    return true
  }

  // 多行形式：找到闭合分隔符所在行
  let contentLines = [afterOpen]
  let nextLine = startLine + 1
  let closed = false
  while (nextLine < endLine) {
    pos = state.bMarks[nextLine] + state.tShift[nextLine]
    max = state.eMarks[nextLine]
    const line = state.src.slice(pos, max)
    const closeAt = line.indexOf(closeDelim)
    if (closeAt >= 0) {
      contentLines.push(line.slice(0, closeAt))
      closed = true
      break
    }
    contentLines.push(line)
    nextLine += 1
  }

  // 没闭合就交回给 markdown 当普通文本处理，别吞掉后面的内容
  if (!closed) return false

  const token = state.push('math_block', 'math', 0)
  token.block = true
  token.content = contentLines.join('\n').trim()
  token.markup = openDelim
  token.map = [startLine, nextLine + 1]
  state.line = nextLine + 1
  return true
}

function katexPlugin(md: MarkdownIt): void {
  md.inline.ruler.before('escape', 'math_inline', mathInline)
  md.block.ruler.before('fence', 'math_block', mathBlock, {
    alt: ['paragraph', 'reference', 'blockquote', 'list'],
  })
  md.renderer.rules.math_inline = (tokens, idx) => renderInlineMath(tokens[idx].content)
  md.renderer.rules.math_block = (tokens, idx) => renderBlockMath(tokens[idx].content)
}

/**
 * 引用编号：[1] / [12] → 可点链接。
 *
 * 只认「[数字] 且后面不是 (」：markdown 链接 `[1](url)` 的方括号也长这样，
 * 但它是链接文本，不能拆。代码块里的方括号不会被行内规则碰到，天然排除。
 */
/**
 * 新协议写 `[E3]`；旧数据里的裸 `[1]` 只有在「编号确实在本条消息的来源里」时才算引用，
 * 否则当普通文字（列表序号、代码下标不会被误渲染成死链）。
 * 当前消息的合法编号通过 renderMarkdown 的第三个参数临时挂在这里——md.render 是同步的。
 */
let citationContext: Set<number> | null = null

function pushCitation(state: StateInline, number: string): void {
  const token = state.push('citation', 'a', 0)
  token.content = number
}

function citationInline(state: StateInline, silent: boolean): boolean {
  const rest = state.src.slice(state.pos)

  const explicit = /^\[E(\d{1,3})\]/.exec(rest)
  if (explicit) {
    if (rest[explicit[0].length] === '(') return false
    if (!silent) pushCitation(state, explicit[1])
    state.pos += explicit[0].length
    return true
  }

  const legacy = /^\[(\d{1,3})\]/.exec(rest)
  if (!legacy || !citationContext?.has(Number(legacy[1]))) return false
  if (rest[legacy[0].length] === '(') return false
  if (!silent) pushCitation(state, legacy[1])
  state.pos += legacy[0].length
  return true
}

function citationPlugin(md: MarkdownIt): void {
  md.inline.ruler.before('escape', 'citation', citationInline)
  md.renderer.rules.citation = (tokens, idx) => {
    const n = tokens[idx].content
    return `<a class="citation" href="#cite-${n}" data-citation="${n}">[${n}]</a>`
  }
}

const md = new MarkdownIt({ html: false, linkify: true, breaks: true })
  .use(katexPlugin)
  .use(citationPlugin)

/**
 * markdown-it 的强调规则对 CJK 标点不友好：`**结论：**` 里的闭合 `**`
 * 前面是全角冒号、后面紧接汉字，被判成「左侧不能闭合」，于是原样输出。
 * 模型又恰好爱这么写，所以在渲染前把「**X：**」规整成「**X**：」。
 * 只处理正文行，代码块（``` / ~~~）里不动。
 */
function normalizeBoldPunctuation(source: string): string {
  let inFence = false
  return source
    .split('\n')
    .map((line) => {
      if (/^\s*(```|~~~)/.test(line)) {
        inFence = !inFence
        return line
      }
      if (inFence) {
        return line
      }
      return line.replace(/\*\*([^*\n]+?)([：:，。；！？、])\*\*/g, '**$1**$2')
    })
    .join('\n')
}

/**
 * 把 markdown 文本渲染成 HTML（含公式）。
 *
 * invalidCitations 是生成后校验出的越界编号：只给这些角标加 data-invalid，
 * 不改正文（正文已经逐字推给用户了）。
 */
export function renderMarkdown(
  content: string,
  invalidCitations: number[] = [],
  knownCitations: number[] = [],
): string {
  const previousContext = citationContext
  citationContext = new Set(knownCitations)
  let html: string
  try {
    html = md.render(normalizeBoldPunctuation(content))
  } finally {
    citationContext = previousContext
  }
  for (const n of invalidCitations) {
    html = html
      .split(`data-citation="${n}"`)
      .join(`data-citation="${n}" data-invalid="true"`)
  }
  return html
}
