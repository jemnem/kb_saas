# Stage 0 — 原型同步：mvp6-prototype.html 开发者控制台

> 拆自《MVP6规划.md》§3 Stage 0 行。决策依据：D8（MCP 配置自助获取：PAT 创建成功那一刻自动填入配置片段，之后卡片留占位符不回显旧令牌）、§5 前端约定（「开发者」页为手写 CSS 风格新页面，走原型先行流程）。硬规则：改动设计方案必须同步 HTML 原型——本 stage 是 Stage 3（前端开发者页）与 Stage 4（MCP 卡片激活）的交互蓝本。

## 目标

新建 `docs/prototypes/mvp6-prototype.html`：基础沿用 mvp3-prototype.html（登录页 / 应用外壳 / 侧栏导航 / CSS 设计变量全部复用），新增「开发者」控制台页面视图，承载三块内容：① API Keys 管理 ② MCP 接入卡片 ③ API 文档链接卡。本 stage 只产出原型文件，不改任何 src/ 代码。

## 前置知识

- mvp3-prototype.html 的骨架：登录页 `#view-login` + 应用外壳 `#shell`（侧栏 `nav.nav` 内 `data-nav` 按钮 + 顶栏面包屑 `#crumb` + 多个 `.content` 视图块）；路由是 `go(view)` 函数：按 `['kbs','docs','chat','graph','vault']` 数组切换 `#view-<name>` 的 display、同步 nav 高亮与 TITLES 面包屑，未登录落回登录页；
- 设计令牌沿用 `:root`（`--paper / --brand / --danger / --font-display / --font-mono` 等），`.btn / .dialog / .tag / .input / toast` 通用组件直接复用，不引入新 UI 体系；
- 「开发者」入口不属于"知识库详情"层级，是与知识库列表平级的顶级视图（面包屑只显示「开发者」，不拼 KB 名）。

## 任务清单（checkbox）

### 复制与骨架
- [ ] 复制 mvp3-prototype.html 为 `docs/prototypes/mvp6-prototype.html`，`<title>` 改为「kb-saas · MVP6 前端交互原型」，侧栏脚注版本号改 `v0.9.0-dev`；**原 mvp3-prototype.html 一个字符都不动**
- [ ] 保留登录页与全部既有视图（kbs/docs/chat/graph/vault），验证既有 `go()` 流转无回归
- [ ] 侧栏 nav 追加「开发者」项（`data-nav="dev"`，钥匙/终端类 SVG 图标）；`TITLES` 增 `dev:'开发者'`；`go()` 的视图数组补 `'dev'` 与对应渲染分支

### ① API Keys 管理（页面主体）
- [ ] 页头：标题「开发者」+ 描述文案（面向 AI Agent 的接入凭据与文档：API Keys、MCP 接入、API 参考）
- [ ] 列表表格：名称 / scope（`只读`=`tag-info`、`读写`=`tag-success`）/ 创建时间 / 最近使用（`last_used_at`，从未使用显示"从未"）/ 状态（活跃=tag-success、已吊销=tag-danger）/ 操作列（「吊销」仅活跃行可见）
- [ ] 空态：图标 + "还没有任何 API Key" + 引导文案（"生成一把 Key，让 Agent 凭它调用你的知识库"）+ 生成按钮
- [ ] 「生成 API Key」按钮 → 生成弹窗：名称输入（默认"我的 Agent"，≤50 字）+ scope 单选（只读 / 读写，默认只读）+ 取消/生成按钮
- [ ] 生成成功弹窗（独立状态，非普通 toast）：**明文 key 等宽字体完整展示 + 「一键复制」按钮 + 黄色警示条"明文仅此一次显示，关闭后无法再查看"**；底部按钮文案「我已保存，关闭」；关闭后回到列表
- [ ] 吊销：点击 → 确认弹窗（文案含"吊销后所有使用该 Key 的 Agent 立即收到 401，不可恢复"）→ 确认后该行状态变"已吊销"、吊销按钮消失

### ② MCP 接入卡片
- [ ] 卡片头：「MCP 接入」+ 说明"让 Claude Desktop / Cursor 等桌面 Agent 原生挂载你的知识库"
- [ ] Server URL 行：`http(s)://<host>/mcp` 等宽展示 + 一键复制按钮；旁注"传输：Streamable HTTP · stateless 模式"
- [ ] 配置片段代码块（Claude Desktop JSON 格式，含 `mcpServers` 结构）+ 「一键复制配置」按钮
- [ ] **占位态**：尚无生成过的 Key 时，片段中 token 位置显示 `<你的 API Key——生成后自动填入，不再回显>`，卡片下方引导文案"先在上方生成 API Key"
- [ ] **自动填入态**（D8）：生成成功那一刻，明文 key 自动填入片段对应位置；此后再打开页面 / 吊销后，片段回到占位符（不回显旧令牌）
- [ ] 状态提示行："MCP Server 计划在 Stage 4 上线，片段可先复制备用"（原型文案，实现阶段按实际上线状态切换）

### ③ API 文档链接卡
- [ ] 两行链接卡：`/docs`（Swagger UI，"浏览器内浏览全部接口"）与 `/openapi.json`（机器可读规范，"Agent 可直接读取的接口契约"），各带复制按钮
- [ ] 卡片尾注：鉴权方式一行说明（`Authorization: Bearer <API Key>`）

### 走查
- [ ] 按下方「测试计划」逐项点击走查，补齐过程中发现的状态缺口

## 涉及文件

| 文件 | 动作 |
|---|---|
| `docs/prototypes/mvp6-prototype.html` | 新建（复制 mvp3 基础 + 开发者视图） |
| `docs/prototypes/mvp3-prototype.html` | 只读参考，禁改 |
| `src/` 下任何代码 | 不改（本 stage 纯文档产物） |

## 接口 / 行为契约（原型为准，Stage 3/4 逐屏对照实现）

| 交互 | 行为 |
|---|---|
| 生成成功 | 明文 key 展示 + 一键复制 + 自动填入 MCP 片段（D8）；关闭弹窗后明文永不再现 |
| scope 语义 | 只读：查询/列库/列文档类操作可用，上传与删除类拒绝（403）；读写：全量可用 |
| 吊销 Key | 确认弹窗 → 行变"已吊销"；若无其他活跃 Key，MCP 片段回占位态 |
| 复制行为 | 三个复制点（明文 key / server URL / 配置片段）均有 toast"已复制"反馈；复制片段输出完整 JSON（含占位符或已填入的值） |
| 登录守卫 | 未登录 `go('dev')` 落回登录页（沿用既有 loggedIn 判断） |
| 面包屑 | 「开发者」为顶级视图，`#crumb` 只显示"开发者"，不拼 KB 名 |

## 测试计划

浏览器直接打开原型人工走查（纯静态单文件，双击即开）：

1. 登录 → 侧栏出现「开发者」→ 进入，面包屑正确、既有四个视图流转不受影响；
2. API Keys：空态 → 「生成」弹窗（默认名/默认只读）→ 提交 → 成功弹窗（警示条 + 等宽明文 + 复制）→ 「我已保存，关闭」→ 列表出现新行（最近使用="从未"）；
3. 再生成一把「读写」Key → 两行并存、scope tag 颜色区分；
4. 生成成功弹窗出现的同时，MCP 片段中占位符已被该明文替换（D8）；
5. 吊销一把 → 确认弹窗文案完整 → 行变"已吊销"；吊销全部后 MCP 片段回占位态；
6. 明文复制 / URL 复制 / 片段复制各点一次，toast 反馈、剪贴板内容正确；
7. 面包屑与 nav 高亮在开发者 ↔ 其他视图间切换正确；未登录直接触发 `go('dev')` 落回登录页。

## 验收标准

- 上述交互态走查全部符合契约表，无死路、无未定义状态（**走查所有交互态**是本 stage 的硬验收）；
- 原型为纯静态单 HTML 文件，无外部 JS 依赖（字体 CDN 除外），离线可开；
- mvp3-prototype.html 零改动；
- Stage 3/4 实现时可逐屏对照本原型，无"原型没画到的 UI 态"。

## 踩坑预留

- **别图省事直接改 mvp3-prototype.html**：那是 MVP3 的历史存档，必须复制为新文件；
- `go()` 的视图数组与 `TITLES` 忘记同步补 `dev` 是最高频手滑（症状：点击无反应或面包屑空）；
- 占位态与自动填入态是**两个渲染分支**：占位符文案必须含"生成后自动填入，不再回显"（D8 原文语义），实现阶段前端同样要防"吊销后片段还留着旧 key"；
- 成功弹窗里的明文**完整等宽展示、禁止中间打码**（打码即复制不可用）；打码诉求只存在于列表——而列表本来就不展示 key，只展示名称/scope/元数据；
- 明文 key 在原型里用 JS 变量模拟即可，但要预演实现阶段的关键约束：不进 Pinia、不进 localStorage、不进日志（Stage 3 落实，原型先把"关闭即销毁"画对）；
- 「开发者」视图是顶级导航项，别画进 KB 详情层级（面包屑与 Stage 3 路由设计都会走样）。

## 实现记录

（2026-12-15 回填）

**实际产出**：`docs/prototypes/mvp6-prototype.html`（复制 mvp3 基础后增量修改，约 3.4k 行）。mvp3-prototype.html 零改动（git diff 确认）；未触碰任何 `src/` 代码；未 commit。

**实现要点**：

- 路由接入：`TITLES` 增 `dev:'开发者'`；`go()` 视图数组补 `'dev'`、渲染分支 `if(view==='dev') renderDev()`；面包屑沿用既有条件表达式（dev 不在拼 KB 名的视图列表中，天然只显示「开发者」）；登录守卫沿用 `if(!loggedIn) view='login'`，未登录 `go('dev')` 落回登录页。
- ① API Keys：内存数组 `apiKeys`（id/name/scope/created/lastUsed/revoked，不进 localStorage）；空态与表格互斥渲染；scope tag `只读=tag-info`/`读写=tag-success`，状态 `活跃=tag-success`/`已吊销=tag-danger`；生成弹窗默认名「我的 Agent」（maxlength=50）+ scope 单选默认只读；生成成功为独立弹窗 `#dlg-key-done`——黄色警示条"明文仅此一次显示，关闭后无法再查看" + 明文完整等宽展示（不打码）+ 一键复制 +「我已保存，关闭」；吊销确认文案含"吊销后所有使用该 Key 的 Agent 立即收到 401，不可恢复"，确认后行变已吊销、吊销按钮消失。
- ② D8 两个渲染分支：`mcpFillKey`（片段填入的明文）+ `mcpKeyId`（填入来源 Key id）。生成成功那一刻 `mcpFillKey=plainKey` 片段自动填入（高亮绿色）；填入来源被吊销（或全部吊销）后 `mcpFillKey=null` 回占位符 `<你的 API Key——生成后自动填入，不再回显>`（高亮黄色），引导文案"先在上方生成 API Key"同步显隐；`closeKeyDone()` 关闭成功弹窗即置 `plainKey=null` 销毁明文（预演"不进 Pinia/localStorage/日志"约束）。Server URL 行、配置片段、`/docs`、`/openapi.json` 四个复制点均经 `devCopy()`（clipboard API + execCommand 降级）出 toast 反馈；复制片段输出完整 JSON（含占位符或已填入值）。状态提示行"MCP Server 计划在 Stage 4 上线，片段可先复制备用"已就位。
- ③ API 文档链接卡：`/docs`（Swagger UI）与 `/openapi.json` 两行卡 + 各自复制按钮，尾注鉴权说明 `Authorization: Bearer <API Key>`。

**与原型的偏差点**：

- 侧栏脚注整行同步为「MVP6 Stage 0 交互原型」（任务清单只要求改版本号，一并改文案避免残留 MVP3 字样）；启动欢迎 anno 文案同步为 MVP6 流程提示。
- MCP 配置片段采用 Claude Desktop/Cursor 通用 http 形态 `{mcpServers:{'kb-saas':{type:'http',url,headers:{Authorization}}}}`，Stage 4 实现时按真实字段校准。
- 吊销语义取"填入来源被吊销即回占位"：若片段填入的是 B 而吊销的是 A（B 仍活跃），片段保持填入 B——与契约"若无其他活跃 Key 回占位态"一致；明文来源只有最近一次生成的那把，不缓存多把明文（与 D8"不回显旧令牌"同向）。
- 模拟 Key 格式 `kb_` + 32 位 hex，仅原型演示用。

**自测结论**：结构校验（node 脚本）20 项全过——title/脚注/nav/TITLES/go 数组/视图块/三个弹窗/占位符文案/JS 函数/无 localStorage 引用，div 平衡 315/315，script 语法编译通过。交互流 smoke（vm 模拟 DOM，45 项断言）全过：登录守卫（未登录/登出后 `go('dev')` 落回登录页）→ 空态 → 生成（默认名/默认只读/读写）→ 成功弹窗（明文完整+复制）→ 三复制点内容正确 → 关闭销毁明文 → 行渲染（从未/读写/活跃/吊销按钮）→ 吊销（文案/已吊销/无按钮）→ 片段占位↔填入两分支往返 → 空名称拦截。测试计划第 1~6 项逻辑分支已全部覆盖；浏览器人工走查（第 7 项 nav 高亮/剪贴板实测）留给主窗口走查。
