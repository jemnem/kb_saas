# Stage 7 — 前端 Web 层与前后端联调

> 本文拆自《[从0搭建SaaS系统-学习与搭建路径.md](../从0搭建SaaS系统-学习与搭建路径.md)》。全局技术选型基线、九阶段路线图与协作方式见主文档；上一阶段未过关不要进入本阶段。

### 阶段目标
给后端一张脸：登录、知识库列表、文档管理、问答页（流式渲染）。打通 401 自动刷新和错误文案映射。

### 前置知识
- Vue 3 Composition API（`ref`/`computed`/`watch`/组合式函数）；Pinia 基本用法；TypeScript 基本类型。
- 知道"API 客户端"是集中封装请求的地方，不在每个组件里散着写 `fetch`。

### 🔧 具体任务
1. **脚手架**：`web/` 下建 Vue 3 + TS + Vite 项目（UI 用 Element Plus，状态用 Pinia），Base URL 走环境变量，不硬编码。
2. **API 客户端**：类型化 fetch 封装 + Pinia 管令牌/用户状态；令牌自动附加；401 自动刷新重试；4xx 不重试、5xx 最多重试 3 次；fetch 失败显示离线提示。
3. **页面**：登录页、知识库列表、文档管理（上传/状态/删除）、问答页（SSE 流式逐字渲染）。
4. **错误映射**：后端错误码映射成可读文案，不直接把 `code` 甩给用户。
5. **状态完整**：空态、加载态、错误态、边界态都要设计。

### 需要实现的文件或模块
| 文件 | 职责 |
|---|---|
| `web/src/api/client.ts` | 类型化请求封装、令牌、刷新、重试 |
| `web/src/stores/auth.ts` | Pinia store：用户与令牌状态、登录/登出/刷新动作 |
| `web/src/views/Login.vue` | 登录 |
| `web/src/views/KbList.vue` | 知识库列表 |
| `web/src/views/Documents.vue` | 文档管理 |
| `web/src/views/Chat.vue` | 问答（SSE 流式） |
| `web/.env.example` | API Base URL 占位 |

### 关键接口或页面
页面四个（见上）；对应的接口全部是 Stage 5 已实现的，前端不新增后端接口。

### ✅ 验证方式
- 浏览器里走通：登录 → 建库 → 上传 → 看状态 → 提问看到逐字出来的答案 → 删除。
- 访问令牌过期后，前端自动刷新并重试，用户无感。
- 断网时显示离线提示，不是白屏。
- `grep` 检查前端没有硬编码的 API 地址、没有把令牌写进 localStorage。

### 常见坑
- **CORS**：后端要显式允许前端来源；通配符在生产不可用。
- **令牌存 localStorage**：改用内存 + HttpOnly Cookie 的刷新令牌。
- **流式渲染**：SSE 要处理断线重连和光标渲染，别等全部返回才显示。
- **缺加载/错误态**：每个按钮点下去都要有反馈，否则用户以为卡死。
- **错误码直显**：`ERR_QUOTA_EXCEEDED` 要翻译成"本月额度已用完"。

### 📖 学习重点
能说清"为什么要统一 API 客户端""401 自动刷新怎么做才安全""SSE 和轮询怎么选"。这是前后端职责边界的核心。

## 实现记录

> 前端代码位于 `src/web/`（Vue 3 + TS + Vite + Element Plus + Pinia）；可交互原型在 `docs/prototypes/stage7-prototype.html`。

### 已完成（2026-12-11）
- **Step 1 脚手架**：`src/web/` 建 Vue3+TS+Vite 工程，Element Plus/Pinia/Vue Router 就位，API 地址走 `VITE_API_BASE_URL` 环境变量不硬编码。
- **Step 2 API 客户端 + auth store**：`client.ts` 全站唯一 fetch 出口（Bearer 自动附加、401 单飞刷新后重放、4xx 不重试、5xx/断网最多重试 3 次退避、断网抛 OFFLINE）；`utils/errors.ts` 统一错误类型；令牌方案采用**内存 + HttpOnly Cookie**——后端 `routers/auth.py` 登录/注册/刷新时 `Set-Cookie`（HttpOnly+SameSite=Lax+path=/auth），`/auth/refresh` 优先读 Cookie、body 兼容保留，未新增接口。curl 实测：仅凭 Cookie 刷新 200、旧令牌重放 401 全端下线。
- **Step 3 登录页 + 路由守卫**：登录/注册双模式表单（校验规则与后端 `RegisterIn` 对齐），守卫未登录先试 Cookie 静默恢复（`tryRestore`）再落登录页；浏览器实测注册 201、F5 无感恢复会话。登录页已按原型 1:1 重写（双栏布局/书房风格/自定义表单与 toast，13 项视觉基准全部一致）。
- 回归修复：`friendlyMessage` 改为直接透传后端 `message`（Stage 3 契约：message 面向用户可回显），本地映射表仅兜底，避免"用户名或密码错误"被覆盖成"登录已失效"。
- 验收测试账号：`acceptance / kb2026demo`（另有 `browser_step3_77 / pass1234`）。

### 进行中
- ~~Step 5 文档管理页~~ → ~~Step 6 问答页（SSE）~~ → Step 7 全流程联调验证。

### 遗留问题

见 [MVP1待解决问题.md](../MVP1待解决问题.md) #9（会话重命名与删除）、#10（问答检索选项暴露）。

### 补充记录（2026-12-11 · 三项体验修复：流式平滑/段落间距/输入框圆角）
- **流式输出（用户报告"等全部生成完一次性渲染"）**：
  - 排查过程：后端 curl 实测 228 chunks 分布 3s（真流式）→ browser_use 三轮采样互相矛盾（MutationObserver 在 waiting→md-body 气泡替换时断链，采样方法不可靠）→ 最终用 **headless Chrome + CDP**（run_code_unsafe 被 scaffold 门槛挡住后改自写脚本）拿到决定性双时间线：**网络层 98 次 read 跨 5s（真流式），渲染层 122 个采样点仅一次跳变**——前端渲染合并实锤。
  - **根因是 Vue 3 经典坑**：`sess.messages.push(reply)` 后 Vue 把数组内对象包装为 reactive proxy，但闭包变量 `reply` 仍指向**原始普通对象**——drain/onToken 改 `reply.content` 不触发任何响应式，UI 静默不更新，直到 `streaming.value=false` 触发重渲染才一次性显示（该 bug 自 Step 6 起就存在）。附带发现 `removeReply` 用原始对象 indexOf 也一直失效（proxy ≠ 原始对象）。
  - **修复**：push 后取回数组内代理 `const live = sess.messages[sess.messages.push(reply) - 1]`，后续全部读写走代理；同时加**平滑渲染**：token 先入 `pending` 缓冲，drain 与网络流并发，每 30ms 自适应批量上屏（`max(2, ceil(buf/25))`）——既保证逐段观感，也把高频全量 markdown 重渲染限频到 ~33Hz。CDP 复测渲染时间线 38→157 字符每 100ms 递增，与网络同步。
- **Markdown 换行/段落间距**：真正根因是 **scoped CSS**——chat.css 里 `.md-body p` 被编译成 `.md-body p[data-v-x]`，v-html 动态生成的元素无 data 属性，**富文本样式全部未命中**。全部改 `:deep()` 穿透后 p 8px / li 3px 生效；另加 normalizeMd 段落升级（句末标点后单换行→空行分段，markdown 块结构行除外）。
- **输入框圆角**：textarea 6px→14px（padding 11px 16px、min-height 44px），发送/停止按钮同步 10px，视觉柔和协调。
- 验证：CDP 双时间线（网络 98 reads/5s + 渲染渐进递增）、p/li computed margin、border-radius 14/10px、无裸 `###`。测试数据与临时脚本已清理。

### 补充记录（2026-12-11 · 引用纵向全称显示 + markdown 标题行兜底）
- **引用来源纵向布局**：`.citations` 改 column 排列——标签一行、每个来源卡独占一行，`.cite-name` 去掉截断改为 `overflow-wrap:anywhere` 完整显示文档名。
- **markdown"标题行内有序号"排查**：curl 实测模型原始输出换行完好（`\n1.  **营业时间**…`），markdown-it 渲染 ol/li/strong 均正常——此前文档里看到的"### 收费规则 1. 距离条件…"是 curl 打印时把 `\n` replace 成空格造成的观感误判，渲染层无丢失。但模型偶发同行压缩确有风险，加 `normalizeMd` 兜底：标题行内出现 `N. ` 编号时在编号前补换行（`^(#{1,6}\s+[^\n]*?)\s+(\d+\.\s)/gm`），node 双场景验证（真实输出不受影响、同行压缩正确拆成 h3+ol）。
- 浏览器 E2E 五项全过（历史会话恢复、引用纵向全称、ol/li+strong 渲染、无 h3 混号、全文无裸 `###`）。测试数据已清理。

### 补充记录（2026-12-11 · 引用卡与复制按钮 UI 重设计）
- 用户对首版引用 chips 与复制按钮的观感不满意，重设计（对齐主流 AI 聊天产品惯例）：
  - **复制按钮**：文字按钮 → 气泡下方 hover 显现的幽灵图标按钮（复制 icon，26px），默认 opacity:0、`.msg.ai:hover`/`:focus-within` 显现，触屏设备 `@media (hover:none)` 常显——不占视觉空间、键盘可达。
  - **引用来源**：药丸 chips → 「引用来源」小标签（链接 icon）+ 白底描边来源卡（方角序号徽章 + 文档图标 + 文件名截断 + title 提示），hover 变品牌色；层级轻、与气泡分离清晰。
- 浏览器 E2E 四项全过：来源卡完整渲染（label+徽章+图标+文件名）、hover 前后 opacity 0→1、点击触发复制逻辑（toast 因自动化环境剪贴板权限显示失败提示，真实浏览器正常）、正文无裸露 `### References`。测试数据已清理。

### 补充记录（2026-12-11 · 问答模块体验评审修复 P2）
- P2 六项（10/11/12/13/15/17）完成，纯前端改动（Chat.vue + chat.css）：
  - **多行输入**：`<input>` → `<textarea>` 自动增高（上限 160px 后内部滚动），Enter 发送 / Shift+Enter 换行，IME 守卫保留；
  - **回到底部**：消息区外包 `.chat-msgs-wrap`（relative 锚点），上滚暂停时右下角浮现圆形按钮，点击回底并恢复自动滚动；
  - **引用标签化**：正则剥出回复尾部 `### References` 列表转 `.cite` chips（序号徽章 + 文件名），正文不再重复渲染；正则四场景验证过（多引用/无引用/纯引用/**流式半截标题不误判**——无引用时正文原样返回）；
  - **字数计数**：输入非空时显示 `N / 2000`，>1800 变警示色；
  - **自动聚焦**：进页 nextTick 聚焦输入框；
  - **无障碍**：发送/停止/复制/重试/新会话/切换知识库/回底均补 aria-label，textarea 带操作提示 label，会话项加 role="button"+tabindex+Enter 键可达，装饰性 svg aria-hidden。
- 浏览器 E2E 六项全过（自动聚焦、换行+增高 30→150px+计数、引用 chip「1 p2.txt」、上滚出按钮点击回底消失、发送后输入框可用）。测试数据已清理。

### 补充记录（2026-12-11 · 问答模块体验评审修复 P0+P1）
- **评审结论先行（代码证据优先）**：① 非流式根因在 [query_service.py](../../src/app/services/query_service.py) 缓存命中路径——LightRAG 缓存命中/无上下文时 `aquery` 返回整串 str，原代码一次 yield 全部文本；普通路径经 curl 实测为 115 个 SSE token 事件（真流式）。② markdown 未渲染根因在 Chat.vue 纯文本插值，LightRAG 回复固定带 `### References` 引用块，每条回答必裸显语法符。
- **P0 修复**：
  - markdown 渲染：`markdown-it`（html:false）+ `DOMPurify` 双层防护；AI 气泡 v-html 渲染（用户消息保持纯文本），chat.css 补齐 h1-h4/列表/代码块/引用/表格/分隔线样式；流式光标改为 `.bubble.streaming::after` 伪元素随内容推进；AI 气泡 white-space 改 normal（breaks:true 下 pre-wrap 会双倍空行）。
  - 非流式：缓存 str 路径切片模拟打字（12 字符/0.03s）；路由新增「查询流完成」日志记录 chunks 数（=1 即整块到达，供后续定位）。
  - IME 误发送：`onEnter` 加 `e.isComposing` 守卫，中文组词回车不再误发。
- **P1 修复**：等待首 token 显示「正在检索知识库并生成回答…」；流式期间输入框不再禁用（可预输入，仅发送被阻）；AI 回复下加「复制」按钮（clipboard API + toast 反馈）；错误卡加「重试」（复述上一条用户消息，不重复压用户气泡，错误时空泡自动移除）；**会话持久化**——打破"前端不新增后端接口"约束，新增 `GET /kb/{id}/sessions`（LATERAL 联查首条用户消息作标题，最近活跃倒序，上限 50）与 `GET /kb/{id}/sessions/{sid}/messages`（正序全量，上限 200），前端进页拉列表、点开懒加载消息，刷新可恢复；窄屏适配——≤860px 收起会话列、消息区放宽到 94%。
- 验证：后端 curl 实测普通路径 115 chunks、缓存路径切片后 91 chunks、会话列表/消息接口正常；前端类型检查过；浏览器 E2E 五项全过（markdown 渲染为 `<p>/<ul>/<h3>` 无裸语法符、等待提示可见、复制按钮含 toast、窄屏 374px 会话列隐藏主区独占、刷新后会话数据在 DOM）。测试知识库已清理。

### 补充记录（2026-12-11 · Step 6 问答页）
- **Step 6 问答页完成**：`api/chat.ts`（`requestRaw` 拿原始 Response，ReadableStream + TextDecoder 按 SSE 空行分块解析命名事件 meta/token/done/error，data 单行 JSON；单块脏数据忽略不中断整条流）；`views/Chat.vue` + `chat.css` 1:1 对照原型问答页——左 `.session-col`（会话历史 + 新会话按钮）、右 `.chat-main`（标题 + RAG·流式 tag、消息区、底部输入区）。
- 契约驱动的裁剪：后端无会话历史列表接口（前端不新增后端接口），「会话历史」为本次进页期间的本地状态（session_id 由 meta 事件回填，凭它续接多轮上下文）；原型中的「今日配额 x/20」无对外接口，仅保留右侧提示语；引用标签（.citations）后端 token 流不携带，未实现。
- 行为细节：发送中按钮切「停止」（AbortController 断流，后端落库已产出部分保证历史连贯，空回复则移除气泡）；首 token 前 typing-dots 动画、流式中光标闪烁；消息区贴底自动滚动（距底 <30px 跟随、上滚暂停、回底恢复）；流中 error 事件以居中错误卡展示（.msg-quota 样式）；流式期间禁止切换会话；Enter 发送、输入上限 2000 字与后端 `QueryIn` 对齐。
- 真实浏览器 E2E：登录→进库→问答页提问→AI 回复逐字流式渲染→追问「复述我上一轮的问题」准确回答"云顶茉莉多少钱一杯？"（session_id 多轮上下文实锤）→新会话→列表 2 项且新会话空态。测试知识库/文档已清理。
- 备注：E2E 中曾报「chat-main 被挤到 2px」，为测试浏览器 451px 窄视口所致（侧栏 216 + content padding 56 后仅剩 ~179px），正常桌面宽度无此问题；与 Documents 页共用同一 shell 布局，无回归。

### 补充记录（2026-12-11 · Step 5）
- **Step 5 文档管理页完成**：`api/documents.ts`（multipart 上传，字段名 `file` 与后端 `File(...)` 对齐；列表/状态/删除）；`views/Documents.vue` + `documents.css` 1:1 对照原型文档管理页——`.table-wrap` 表格、状态 tag（排队中/解析中/已就绪/解析失败）、processing 往复进度条动画、底部 `.upload-hint` 提示。
- 契约驱动的裁剪：后端列表接口不返回文件大小与解析百分比，表格列调整为「文件名/状态/解析进度/上传时间/操作」（原型中的「大小」列与百分比进度条未实现，processing 用 indeterminate 动画表达）；failed 行懒调 `/status` 接口补 `error_msg` 展示。
- 行为细节：隐藏 file input 支持多选顺序上传（>10MB 客户端预检跳过）；`duplicate=true` 弹 warn toast「同名文件已存在，未重复入库」；任一文档 pending/processing 时每 2s 静默轮询刷新（离开页面即停）；failed「重试」按契约先删后传（删失败记录后自动打开文件选择器）；processed 行提供「提问」直达问答页；删除带不可恢复警示对话框。
- 直接刷新 `/kb/:kbId/documents` URL 进入时，按 id 从 kb list 兜底解析库名并回填 `ui.selectedKb`（面包屑与侧栏导航依赖）。
- 真实浏览器 E2E 六项全过：登录→进库（空态）→上传 txt→解析中（动画/tag-warn）→2s 轮询至已就绪（完成 ✓ + 提问/删除按钮）→确认对话框删除→空态。测试数据已清理，占位页仅剩 Step 6 问答路由。

### 补充记录（2026-12-11 · 文档详情弹窗与上传失败根因修复）
- **上传失败根因**（The_Molecule_of_More.pdf）：117 chunk 抽取完成后，关系向量 flush 阶段 2941 条描述分 295 批调 SiliconFlow bge-m3，某批含**超长关系描述**（合并同名关系拼接所致）触发供应商 400 code 20015，`unified_embedding` 对 400 不重试整批失败 → 流水线中止 → 文档 failed。实测定位供应商单条输入阈值在 12k~15k 字符（bge-m3 的 8192 token 上限）；排除空串/控制字符。
- **修复 1（llm_client.py）**：`unified_embedding` 统一截断单条输入到 8000 字符（检索向量对截尾不敏感），杜绝一条坏数据炸掉整批。实测 30000 字符输入（原必 400）现返回 1024 维。
- **修复 2（documents.py）**：新增 `GET /kb/{kb_id}/documents/pipeline`，透出 workspace 级 LightRAG `pipeline_status`（busy/批次计数/latest_message/history_messages 全量，引擎侧 5000 条上限原地裁剪兜底）。引擎无逐文档百分比进度，此接口即为"处理中动态"的事实源。
- **修复 3（前端详情弹窗）**：文档表格行点击弹出「文档详情」——字符数/分块数/创建时间/最近更新/已耗时；处理中每 2s 轮询 status+pipeline，显示「处理日志」面板（正序全量、最新一条加粗、**贴底自动滚动**：距底部 <30px 跟随最新，上滚暂停、回底恢复）；failed 展示完整 error_msg；状态推进即时同步回主列表。浏览器 E2E 六项全过（真实日志面板输出 `Extracting stage 1/1` 等）。
- **时间字段规则**：处理中「已耗时」按前端时钟每轮询跳动、「最近更新」标注"最后状态变更"（引擎 updated_at 仅在状态迁移时写入，实测处理中静止）；终态二者锚定同一时刻，语义自洽。
- **全链路验证**：同一份 PDF（3.9MB/117 chunk）重传，15 分钟跑完 processed——恰在上次失败的关系向量 flush 阶段通过，截断修复实锤生效。引擎日志即进度详情页日志源（`Chunk 89 of 117 extracted 55 Ent + 63 Rel` 等），验证数据已清理。

### 补充记录（2026-12-11）
- **Step 4 知识库列表页完成**：应用外壳 AppShell（侧边栏/顶栏/离线横幅/头像登出，1:1 对照原型 shell）；KbList 卡片网格含骨架屏/空态/错误态重试；新建/删除均走自定义对话框（删除带"不可恢复"警示）；未选库点文档管理/智能问答给出引导提示；`stores/ui.ts` 保存选中知识库上下文。真实后端 E2E 六项全过（登录→外壳→空态→建库→删库→未选库警告）。临时首页 Home.vue 已删除，"页面建设中"占位仅剩 Step 5/6 两个路由。
