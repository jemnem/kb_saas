# Stage 1 — P0 静态发现层：llms.txt / robots.txt / sitemap.xml / 前端 meta + 修复 SPA 假 200

> 拆自《MVP6规划.md》§3 Stage 1 行。决策依据：D9（`/openapi.json` 公开维持现状；`/docs` Swagger UI 线上从关闭改为保留）；SPA 假 200 陷阱来源 = §2 基线自测（"SPA fallback 将未知路径全部返回 HTML 200——假阳性，比 404 更糟"）。对应 Ora 四层模型的 Discovery (20%) + Access (30%) 层。

## 目标

让 AI Agent 与搜索爬虫**抓得到、读得懂** kb-saas：

1. 后端真实服务 `/llms.txt`、`/robots.txt`、`/sitemap.xml` 三个静态发现文件（关键陷阱：必须由后端真实服务、绕过 SPA fallback）；
2. 前端 `index.html` 从"空 SPA 壳"补齐为可读的入口页（meta description / og / canonical / JSON-LD(SoftwareApplication) / noscript 保底）；
3. 修复 SPA 假 200：vite dev 与构建产物两种形态下，未知路径不再返回 HTML 200；
4. prod 环境恢复 `/docs`（D9，当前 `docs_url=None if prod`）。

## 前置知识

- **现状**：三个发现文件全部 404；`src/app/main.py` 的 `create_app()` 里 `docs_url=None if settings.app_env == "prod" else "/docs"`、`redoc_url=None`；后端未挂载任何静态目录（prod 静态托管形态本 stage 一并定案）；
- **SPA 假 200 的两个来源**：① vite dev（5173）对未知路径默认 fallback 到 index.html（`appType: 'spa'` 的默认行为，vite.config.ts 目前是裸配置）；② 未来构建产物部署若做"全部路径回 index.html"的兜底（nginx try_files 或后端 catch-all），同样会把 `/llms-typo` 这类探测路径回成 HTML 200；
- **llms.txt 约定**（社区惯例）：`#` 标题 + `>` 一段摘要 + `##` 分节 + 链接列表；内容是给 Agent 读的纯文本，不是 SEO 关键词堆砌；
- **robots.txt 语义**：路径前缀匹配、大小写敏感；`Disallow: /kb` 会同时命中 `/kb/anything`；`User-agent: *` 是兜底段，显式列出各 AI 爬虫 UA 段是为了"即使未来 * 段收紧，AI 搜索爬虫也明确放行"；
- **错误结构约束**：未知路径 404 走现有全局异常处理器（`{code:"NOT_FOUND", message, requestId}`），不回 HTML（errors.py 的 StarletteHTTPException 分支已具备）。

## 任务清单（checkbox）

### 后端：三个静态路由
- [ ] 新建 `src/app/routers/discovery.py`（无 prefix，独立于业务 router）：
  - `GET /llms.txt` → `Response(content, media_type="text/plain; charset=utf-8")`，内容固定四章节（见行为契约）；
  - `GET /robots.txt` → `text/plain; charset=utf-8`，UA 放行清单 + 私有路径屏蔽（见行为契约）；
  - `GET /sitemap.xml` → `application/xml`，内容用 `settings.site_public_url` 拼绝对 URL；
- [ ] `src/app/config.py`：新增 `site_public_url: str`（读 `SITE_PUBLIC_URL`，默认 `http://localhost:8000`；prod 必须配真实公网域名——Stage 7 公网 audit 的前置）；`.env.example` 同步补注释；
- [ ] `main.py`：注册 discovery router（**必须在任何 catch-all 之前**，FastAPI 按注册顺序匹配）；`docs_url` 改为无条件 `"/docs"`（D9：线上保留 Swagger UI；安全边界在鉴权/限流/配额而非文档保密）；`redoc_url` 维持 None。

### 后端：修复 SPA 假 200
- [ ] **vite dev**（`src/web/vite.config.ts`）：`configureServer` 钩子加中间件——请求路径不属于前端路由前缀（`/`、`/login`、`/kb/`）且不是 vite 内部资源（`/src`、`/node_modules`、`/@vite`、`/favicon.svg` 等带扩展名资源）时，直接回 404，**不再让 vite 的 spa fallback 接住**；同钩子里把 `/llms.txt`、`/robots.txt`、`/sitemap.xml` 代理转发到后端（`server.proxy`），开发时所见即真实产物；
- [ ] **构建产物 / prod**：`main.py` 在 `app_env == "prod"` 时挂载 `StaticFiles(directory=dist, html=True)`（资产路由）+ 显式 catch-all `GET /{full_path:path}`——**catch-all 只对前端路由前缀（`/`、`/login`、`/kb/`）返回 index.html，其余未知路径抛 404 走统一 JSON 错误结构**（这正是"未知路径不再回 HTML 壳"）；`dev` 环境不挂载（本地由 vite dev 服务前端）。

### 前端：index.html 补齐
- [ ] `meta description`：产品定位一句话（与 llms.txt 摘要同源）；
- [ ] `og:` 标签组：`og:title` / `og:type=website` / `og:url` / `og:description` / `og:site_name`；
- [ ] `<link rel="canonical" href="...">`：绝对 URL 必须来自单一配置源——`index.html` 中写 `__SITE_URL__` 占位符，`vite.config.ts` 用 `define`/`transformIndexHtml` 从 `VITE_SITE_URL`（`.env`）注入，**禁止在 HTML 里硬编码域名**；
- [ ] JSON-LD `@type=SoftwareApplication`：name / description / applicationCategory=BusinessApplication / operatingSystem=Web / url；**不写 offers 价格**（MVP6 明确不做定价页，无商业化定价——§1"明确不做"）；
- [ ] `<noscript>` 保底块：产品定位一段 + 核心能力列表 + 链接（llms.txt、/docs、/openapi.json）——Agent 无 JS 抓取时读这里。

### 文案章节（llms.txt / robots.txt 内容定稿）
- [ ] llms.txt 四章节成稿（见行为契约，字数克制、可直接给 Agent 读）；
- [ ] robots.txt UA 清单成稿：`OAI-SearchBot`、`Claude-SearchBot`、`ClaudeBot`、`PerplexityBot`、`GPTBot` 显式段 + `User-agent: *` 兜底段。

## 涉及文件

| 文件 | 动作 |
|---|---|
| `src/app/routers/discovery.py` | 新建 |
| `src/app/main.py` | 注册 router；`docs_url` 恢复；prod 静态托管 + catch-all |
| `src/app/config.py` | 增 `site_public_url` |
| `.env.example` | 增 `SITE_PUBLIC_URL` 说明 |
| `src/web/vite.config.ts` | dev 中间件 404 白名单 + 发现文件代理 + `__SITE_URL__` 注入 |
| `src/web/index.html` | meta / og / canonical / JSON-LD / noscript |
| `tests/integration/test_discovery.py` | 新建（见测试计划） |

## 接口 / 行为契约

### GET /llms.txt（200，text/plain; charset=utf-8）
```text
# 知库 kb-saas

> 多租户知识库 SaaS：上传文档，LightRAG 引擎解析入图，用自然语言提问，
> 回答带逐字引用。提供 REST API 与 MCP Server（Stage 4 上线后），可被 AI Agent 编程调用。

## 产品定位
（一段：面向个人与团队的"把散落知识变成可问答资产"，无 JS 也能读懂的产品说明）

## 核心端点
- GET  /health            健康检查
- GET  /openapi.json      机器可读接口规范（REST 全量）
- POST /auth/login        登录换取令牌
- POST /kb/{kb_id}/query  知识库问答（SSE）
- ...（以实现时 openapi.json 为准，llms.txt 只列"入口"，细节指回 openapi.json）

## 鉴权方式
- Web 会话：JWT（Authorization: Bearer）
- Agent / 程序化调用：PAT 个人访问令牌（Authorization: Bearer kb_...，Stage 3 上线）；
  在站内「开发者」页生成，只读/读写两种作用域

## When to use
- 用户要"基于我上传的文档回答问题"时用问答端点；
- 用户要"把这份资料存进知识库"时用上传端点（消耗入库额度）；
- 需要引用溯源、检索模式控制时先读 /openapi.json 的参数说明。
```

### GET /robots.txt（200，text/plain）
```text
# AI 搜索与 Agent 爬虫显式放行（公共页面）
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
```
（`Disallow: /auth`、`/kb` = 需登录的私有 API；`/docs`、`/openapi.json` 是给 Agent/开发者的工具页，爬虫无需索引。）

### GET /sitemap.xml（200，application/xml）
- `<urlset>` 至少含站点根 URL（`{site_public_url}/`）与 `/login`，`<lastmod>` 取部署日；
- URL 全部绝对、由 `settings.site_public_url` 拼出，与 robots 的 Allow 口径一致。

### 未知路径行为（假 200 修复后的统一契约）
| 形态 | 已知前端路由（/、/login、/kb/**） | 未知路径（如 /foo-bar） | /llms.txt 等发现文件 |
|---|---|---|---|
| vite dev (5173) | index.html 200（SPA 接管） | **404** | 代理到后端真实内容 |
| 构建产物 / prod | index.html 200（catch-all 仅限前端路由前缀） | **404 统一 JSON** `{code:"NOT_FOUND",message,requestId}` | 后端静态路由真实内容 |

## 测试计划

`tests/integration/test_discovery.py`（ASGI 客户端，不依赖真实引擎）：
1. `/llms.txt` 200 + Content-Type 以 `text/plain` 开头 + 内容含四章节标题（"When to use" 必含）；
2. `/robots.txt` 200 + text/plain + 含五个 AI 爬虫 UA 与 `Disallow: /kb`；
3. `/sitemap.xml` 200 + `application/xml` + URL 以 `settings.site_public_url` 开头；
4. 未知路径（dev 挂载态下直接打 app）返回 404 JSON 结构（`code=NOT_FOUND`，无 HTML）；
5. prod 模式构造 app：`/` 返回 index.html（有 `<noscript>`）；`/kb/abc` 返回 index.html；`/foo-bar` 404；
6. `docs_url` 存在性断言：`/docs` 路由在（prod/dev 都是 200）。

curl 验收清单（本地起服务逐项过）：
```bash
curl -i http://localhost:8000/llms.txt      # 200 text/plain，四章节齐全
curl -i http://localhost:8000/robots.txt    # 200 text/plain
curl -i http://localhost:8000/sitemap.xml   # 200 application/xml
curl -i http://localhost:8000/foo-bar       # 404 JSON，非 HTML 200
curl -i http://localhost:8000/docs          # 200（含 prod 模式）
curl -i http://localhost:8000/openapi.json  # 200
curl -i http://localhost:5173/foo-bar       # 404（vite dev 不再假 200）
curl -s http://localhost:5173/ | grep -E 'description|og:|canonical|JSON-LD|noscript'   # 均命中
```

## 验收标准

- 上述 curl 清单逐项 PASS（这就是本 stage 的验收主表）；
- 《agent-readiness-guide》§三 自检清单中 Discovery 层全过：llms.txt 可达、noscript 有内容、robots 放行公共页、sitemap 可解析；
- SPA 假 200 消除：三种形态（vite dev / prod 静态 / 后端直连）探测不存在路径均 404；
- 既有 API pytest 全量绿（静态路由不触碰业务链路）。

## 踩坑预留

- **路由顺序是生死线**：discovery 的三个显式路由、`/openapi.json`、`/docs` 必须先于 catch-all 注册，否则全被 catch-all 吞成 index.html（又造出假 200）；
- Content-Type 必须真实：`text/plain` / `application/xml`，一旦用 `HTMLResponse` 或默认 JSON 序列化，Agent 直接判"不是可读文档"；
- robots 的 `Disallow: /kb` 是前缀匹配——本项目 API 前缀恰好也是 `/kb`，写之前确认没有想被爬的 `/kb...` 公共页（当前没有，安全）；反之别写 `Disallow: /`；
- vite `configureServer` 返回的钩子默认**先于** vite 内部中间件执行，404 白名单逻辑要放在这里才能拦住 spa fallback；白名单漏掉 `/@vite`、`/node_modules` 会把 dev server 打挂；
- catch-all 只服务前端路由前缀（`/`、`/login`、`/kb/`），不要图省事 `path:path` 全兜——兜得越宽，假 200 复发面越大；
- `date_trunc` 式的时区坑在本 stage 不存在，但 sitemap 的 `<lastmod>` 别用本地时间字符串，用 ISO 日期即可；
- canonical / og:url 硬编码域名会让"换域名"变成全 HTML 检索替换——坚持 `__SITE_URL__` + 构建注入单源；
- `StaticFiles(html=True)` 只解决资产与 `/`，**它自己也有 SPA fallback 语义**（未知路径 404 但 `/` 优先），catch-all 与它叠加后务必按测试计划第 5 条实测三种路径，别靠推理。

## 实现记录

（MVP6 Stage 1 已实施，分支 feature/mvp6-agent-readiness）

### 实际路由文件

- `src/app/routers/discovery.py`（新建）：`GET /llms.txt`、`GET /robots.txt`、`GET /sitemap.xml`，均 `include_in_schema=False`、无 prefix、tag=`discovery`；Content-Type 分别为 `text/plain; charset=utf-8` / `text/plain; charset=utf-8` / `application/xml`；llms.txt 与 robots.txt 为模块常量定稿（契约文案），sitemap 由 `settings.site_public_url`（rstrip `/` 后拼 `/`、`/login`）+ `date.today().isoformat()` 生成 ISO `lastmod`。
- `src/app/config.py`：`Settings.site_public_url`（env `SITE_PUBLIC_URL`，默认 `http://localhost:8000`）；`.env.example` 同步注释。
- `src/app/main.py`：`docs_url="/docs"` 无条件（D9），`redoc_url=None`；`discovery_router` 第一个 include（先于一切 catch-all）；`_is_frontend_route()` 白名单（`/`、`/login` 及子路径、`/kb` 及子路径）；`app_env == "prod"` 时 `_mount_prod_frontend()`。

### catch-all 最终形态（prod 才挂载，dev 不挂载）

```python
application.mount("/assets", StaticFiles(directory=dist / "assets", check_dir=False), name="spa_assets")

@application.get("/{full_path:path}", include_in_schema=False)
async def spa_fallback(full_path: str) -> Response:
    if full_path == "" or _is_frontend_route("/" + full_path):
        return FileResponse(dist / "index.html", media_type="text/html")
    candidate = (dist / full_path).resolve()
    if candidate.is_file() and candidate.is_relative_to(dist_root):   # favicon.svg 等根级产物，防 ../ 穿越
        return FileResponse(candidate)
    raise StarletteHTTPException(status_code=404)                     # 统一 JSON 404
```

顺序：显式 API/discovery 路由 → `Mount("/assets")` → catch-all（`Mount("/")` 全路径全匹配会互相遮蔽，故不能根挂载）。

### vite 侧最终形态

- `configureServer` 移入独立插件 `spa-fallback-guard`（**它是 Plugin hook，写在 `server` 配置对象里会被 vite 8 静默忽略**）；404 白名单 = 前端路由前缀 ∪ 发现文件 ∪ vite 内部资源（`/@vite`、`/@fs`、`/@id`、`/node_modules`、`/src`、`/__`、带扩展名请求），其余直接 404，抢在 `htmlFallbackMiddleware` 之前（vite 8 注册顺序：configureServer hooks → proxy → static → htmlFallback → indexHtml）。
- `site-url` 插件 `transformIndexHtml: { order: "pre" }`：dev 管线为 `preHooks → 内置 devHtmlHook（URL 重写）→ normalHooks → postHooks`，必须先替换出 `http://` 绝对 URL 才不被内置重写加前导 `/`（normal 顺序实测 canonical 变成 `/http://...`）。
- `server.proxy`：`/llms.txt`、`/robots.txt`、`/sitemap.xml` → `VITE_API_BASE_URL`；`VITE_SITE_URL`（`src/web/.env`、`.env.example` 均补 `http://localhost:5173`）注入 `__SITE_URL__`。

### 测试与 curl 清单实测

- pytest 全量：`88 passed in 28.02s`（含新增 `tests/integration/test_discovery.py` 6 条；单独跑 6 passed）。prod 形态测试用 `dataclasses.replace(settings, app_env="prod")`（冻结 dataclass 不能直接 setattr）+ monkeypatch `main.settings` / `main._PROD_DIST`（tmp dist 含最小 index.html+assets/）。
- 后端 curl 清单（8000 被旧代码进程占用，按预案用 8001 验证新代码；行为同 8000）：
  - `/llms.txt` → `200 text/plain; charset=utf-8`，四章节齐全（含 "## When to use"）；
  - `/robots.txt` → `200 text/plain; charset=utf-8`，五个 AI 爬虫 UA 段 + `User-agent: *` + `Disallow: /kb`；
  - `/sitemap.xml` → `200 application/xml`，urlset 含 `http://localhost:8000/` 与 `/login`，`lastmod=2026-12-15`；
  - `/foo-bar` → `404 application/json`，`{"code":"NOT_FOUND","message":"资源不存在","requestId":"…"}`，非 HTML；
  - `/docs` → `200 text/html`；`/openapi.json` → `200 application/json`。
- vite dev curl 清单（5173 被用户旧 vite 占用，用 5174 `--bypass-lock` 验证新配置；vite 8 command-lock 禁止同项目双 dev 进程）：
  - `/foo-bar` → `404 text/plain`（假 200 消除）；`/`、`/login`、`/kb/123/documents` → `200 text/html`；`/@vite/client`、`/favicon.svg` → `200`；
  - 首页 grep `description|og:|canonical|JSON-LD|noscript` 五项全命中，canonical=`http://localhost:5173/`（`__SITE_URL__` 注入干净）；
  - `/llms.txt`、`/robots.txt`、`/sitemap.xml` → 经代理返回后端真实内容（响应头 `server: uvicorn`；因 8000 是旧代码进程，验证时以环境变量 `VITE_API_BASE_URL=http://localhost:8001` 临时指向新代码，默认配置在 8000 重启后即生效）。

### 与蓝本偏差点

1. `StaticFiles(directory=dist, html=True)` 根挂载不可行：`Mount("/")` 对一切路径全匹配，与 catch-all 必然互相遮蔽（谁在前谁吞掉对方）。实际挂 `/assets`（vite 产物目录）+ catch-all 内对 dist 根级真实文件（`/favicon.svg` 等 public/ 产物）做存在性放行（resolve 后限制在 dist 内防穿越），其余未知路径抛 404 JSON——测试计划第 5 条三种路径实测通过。
2. `configureServer` 必须写成插件 hook（vite 8 实测：写在 `server` 配置对象里不生效），蓝本"configureServer 钩子"以插件形式落地。
3. `transformIndexHtml` 需 `order: "pre"`，蓝本未提及顺序；晚于内置 devHtmlHook 会把相对形态占位符重写成 `/http://...`。
4. prod app 测试构造方式：冻结 dataclass 用 `dataclasses.replace` 生成 prod settings，未直接 monkeypatch `settings.app_env`。
5. 本机 8000/5173 已有旧代码进程（未杀），验收在 8001/5174 完成；vite 8 同项目双 dev 进程需 `--bypass-lock`。
