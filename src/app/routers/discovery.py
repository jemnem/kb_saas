"""静态发现层路由（MVP6 Stage 1）：/llms.txt、/robots.txt、/sitemap.xml。

规则：
- Content-Type 必须真实（text/plain / application/xml）：Agent 与爬虫依据它
  判断"是可读文档还是页面壳"，一旦用 HTMLResponse 或 JSON 序列化即被判死。
- 无 prefix、独立于业务 router；在 main.py 中必须先于任何 catch-all 注册
  （FastAPI 按注册顺序匹配，被 catch-all 吞掉 = 又造出假 200）。
- 内容为静态文案定稿（stage-1 行为契约），sitemap 的绝对 URL 用
  settings.site_public_url 拼出，换域名只改一处配置。
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter
from fastapi.responses import Response

from app.config import settings

router = APIRouter(tags=["discovery"])

# llms.txt 四章节定稿（契约文案）：给 Agent 读的纯文本，不是 SEO 堆砌。
# 端点列表只列"入口"，细节指回 /openapi.json（与实现时 openapi 保持同源口径）。
LLMS_TXT = """# 知库 kb-saas

> 多租户知识库 SaaS：上传文档，LightRAG 引擎解析入图，用自然语言提问，
> 回答带逐字引用。提供 REST API 与 MCP Server，可被 AI Agent 编程调用。

## 产品定位
知库 kb-saas 面向个人与团队，把散落在文档里的知识变成可问答的资产：上传
TXT / Markdown / PDF 文档，LightRAG 引擎解析并构建实体关系图，之后用自然语言
提问即可获得带逐字引用的回答。知识按租户隔离、按知识库组织；本页是无需
JavaScript 的产品说明，机器可读的接口规范见 /openapi.json。

## 核心端点
- GET  /health                     健康检查（liveness）
- GET  /openapi.json               机器可读接口规范（REST 全量，以下仅列入口）
- GET  /docs                       Swagger UI（交互式 API 文档）
- POST /auth/register              邮箱验证码注册
- POST /auth/login                 登录换取令牌（JWT）
- POST /kb                         创建知识库（language 必填：zh 或 en，
                                   建后不可改；决定图谱抽取输出语言）
- POST /kb/{kb_id}/documents       上传文档入库（消耗入库额度）
- POST /kb/{kb_id}/query           知识库问答（SSE 流式，回答带逐字引用）
- POST /kb/{kb_id}/query/job       异步问答：202 返回 job_id，免 SSE 客户端
- GET  /queries/{job_id}           轮询异步问答结果（completed 带 answer/citations）
- POST /mcp                        MCP Server 入口（Streamable HTTP，stateless，
                                   PAT 鉴权；工具 kb_list_kbs/kb_list_documents/
                                   kb_query/kb_upload_document，无删除类工具）
- GET  /kb/{kb_id}/graph/overview  知识图谱（实体/关系）只读查询
- 其余端点（会话、摘录、文档状态、图谱扩展等）以 /openapi.json 为准

## 鉴权方式
- Web 会话：JWT（Authorization: Bearer，短时效访问令牌 + 刷新令牌）
- Agent / 程序化调用：PAT 个人访问令牌（Authorization: Bearer kb_...）；
  在站内「开发者」页生成，只读/读写两种作用域

## When to use
- 用户要"基于我上传的文档回答问题"时用问答端点（POST /kb/{kb_id}/query）；
- 用户要"把这份资料存进知识库"时用上传端点（POST /kb/{kb_id}/documents，消耗入库额度）；
- 需要引用溯源、检索模式控制、会话与摘录等细节时先读 /openapi.json 的参数说明。
"""

# robots.txt 定稿：显式列出各 AI 爬虫 UA 段 + * 兜底段——即使未来 * 段收紧，
# AI 搜索爬虫仍明确放行公共页。Disallow 是前缀匹配：/kb、/auth 是私有 API，
# /docs、/openapi.json 是给 Agent/开发者的工具页，爬虫无需索引。
ROBOTS_TXT = """# AI 搜索与 Agent 爬虫显式放行（公共页面）
User-agent: OAI-SearchBot
User-agent: Claude-SearchBot
User-agent: ClaudeBot
User-agent: PerplexityBot
User-agent: GPTBot
Allow: /
Disallow: /auth
Disallow: /kb
Disallow: /docs
Disallow: /openapi.json

User-agent: *
Allow: /
Disallow: /auth
Disallow: /kb
Disallow: /docs
Disallow: /openapi.json
"""


@router.get("/llms.txt", include_in_schema=False)
async def llms_txt() -> Response:
    """Agent 阅读入口：四章节纯文本（定位 / 端点 / 鉴权 / When to use）。"""
    return Response(content=LLMS_TXT, media_type="text/plain; charset=utf-8")


@router.get("/robots.txt", include_in_schema=False)
async def robots_txt() -> Response:
    """爬虫放行清单：AI 搜索爬虫显式段 + * 兜底段。"""
    return Response(content=ROBOTS_TXT, media_type="text/plain; charset=utf-8")


@router.get("/sitemap.xml", include_in_schema=False)
async def sitemap_xml() -> Response:
    """站点地图：绝对 URL 全部由 settings.site_public_url 拼出，lastmod 用 ISO 日期。"""
    base = settings.site_public_url.rstrip("/")
    lastmod = date.today().isoformat()
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"  <url><loc>{base}/</loc><lastmod>{lastmod}</lastmod></url>\n"
        f"  <url><loc>{base}/login</loc><lastmod>{lastmod}</lastmod></url>\n"
        "</urlset>\n"
    )
    return Response(content=xml, media_type="application/xml")
