/**
 * 共享 Markdown 渲染：markdown-it（html 关闭）+ DOMPurify 双层防护。
 * Chat 气泡与摘录详情共用同一渲染器——渲染器升级对存量快照无损（方案二核心）。
 */
import MarkdownIt from 'markdown-it'
import DOMPurify from 'dompurify'

const md = new MarkdownIt({ html: false, linkify: true, breaks: true })

/**
 * markdown 换行规范化（模型输出的常见形态兜底）：
 * 1. 段落升级——句末标点（。！？；）后的单换行升级为空行分段，让段落有
 *    间距不挤在一起；下一行是 markdown 块结构（标题/列表/引用/代码/表格）
 *    时不升级，避免破坏原有结构。
 * 2. 标题拆行——模型偶发把有序列表压进标题行（"### 收费规则 1. 距离条件…"），
 *    渲染时列表会被吞进 h3。在编号前补换行；正常输出不受影响。
 */
function normalizeMd(content: string): string {
  return content
    .replace(/([。！？；])\n(?!\s*(?:[#>*+`~|\-]|\d+[.)]))/g, '$1\n\n')
    .replace(/^(#{1,6}\s+[^\n]*?)\s+(\d+\.\s)/gm, '$1\n$2')
}

/** 渲染 markdown（html 关闭 + DOMPurify 兜底），返回可直接 v-html 的 HTML */
export function renderMd(content: string): string {
  return DOMPurify.sanitize(md.render(normalizeMd(content)))
}
