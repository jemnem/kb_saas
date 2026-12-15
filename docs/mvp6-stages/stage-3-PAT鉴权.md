# Stage 3 — PAT 鉴权：migration 012 api_key + 接口 + deps 第三类凭证 + 开发者控制台页

> 拆自《MVP6规划.md》§3 Stage 3 行。决策依据：D2（**用户级 PAT**——当前一人一租户，表结构预留 scope 平滑升级租户级 Key；租户级留待多成员场景）、D8（PAT 创建成功那一刻自动填入 MCP 配置片段，之后卡片留占位符不回显旧令牌）、D9（OpenAPI 补 securitySchemes：PAT Bearer）、D6（scope 贯通是"只读 PAT 调写工具 403"的地基，Stage 4 直接复用）。

## 目标

用户级个人访问令牌（PAT）全链路：建表 → 生成/列表/吊销接口 → `auth/deps.py` 识别第三类凭证（Bearer PAT 与 JWT 并存）→ scope（只读/读写）贯通到写操作 → 前端「开发者」控制台页（按 mvp6-prototype.html 实现）。完成后 Agent 可凭 PAT + curl 直接调 API。

## 前置知识

- **现状鉴权链**（auth/deps.py，顺序是死的）：`_parse_bearer`（只认 `Authorization: Bearer <token>`）→ `decode_access_token`（JWT）→ `get_user_with_tenant` 实时回库（角色/归属/租户状态）→ `CurrentUser`；`tenant_workspace(kb_id)` 从 kb 行读 workspace 并校验归属。PAT 必须复用同一链路的"实时回库"段——令牌有效但用户已删 → 401、租户 suspended → 403，语义与 JWT 完全一致；
- **凭证形态区分**：JWT 是三段点分（`xxx.yyy.zzz`）；PAT 设计为固定前缀 `kb_` + 随机串。deps 层按前缀分流，一行判断即可，不需要新增依赖声明方式；
- **哈希选择**：PAT 是 256-bit 高熵随机 token，用 SHA-256 存哈希即可（暴力枚举无意义）；argon2 慢哈希是为低熵密码准备的，用在高熵 token 上纯属浪费——与 `password_hash` 用 argon2（pwdlib）并存不冲突；
- **migration 编号顺延**：最新为 `011_email_register.sql`，本 stage 用 **012**；用户表名是 `"user"`（SQL 保留字，引用需带引号）；
- **前端约定**：「开发者」页是手写 CSS 风格新页面（§5），UI 以 stage-0 原型 `docs/prototypes/mvp6-prototype.html` 为准；既有页面（KbList/Documents/Chat/Graph/ExcerptVault）零改动。

## 任务清单（checkbox）

### 数据层
- [ ] `migrations/012_api_key.sql`：建 `api_key` 表 + 索引（见契约节 DDL）；`migrations/down/` 补对应回滚脚本；
- [ ] 新建 `src/app/repos/api_key_repo.py`：`create` / `get_by_hash` / `list_by_user` / `revoke`（置 `revoked_at`）/ `touch_last_used`；
- [ ] 新建 `src/app/services/api_key_service.py`：
  - `generate(user_id, name, scope) -> (明文, 行)`：`secrets.token_urlsafe(32)`，明文 = `kb_` + token；库存 `sha256` hex + `prefix`（明文前 12 字符，列表展示用）；**明文只在返回值出现这一次**；
  - 单用户**活跃 Key 上限 20**，超出 `ConflictError`（409，"密钥数量已达上限，请先吊销不再使用的 Key"）。

### 接口层（挂 `routers/auth.py`，prefix=/auth）
- [ ] `POST /auth/api-keys`：body `{name(1~50 字去空格), scope("read_only"|"read_write")}` → 201 `{id, name, scope, key(明文仅此一次), prefix, created_at}`；name 空白 400 / 超长 422 / scope 非法 422 / 数量超限 409；
- [ ] `GET /auth/api-keys` → 200 `[{id, name, scope, prefix, created_at, last_used_at, revoked_at}]`（**不回 key_hash 也不回明文**）；
- [ ] `DELETE /auth/api-keys/{id}`：置 `revoked_at=now()` → 204；不存在/非本人 → 404；已吊销再吊销 → 409（ConflictError 语义：非法状态迁移）；
- [ ] `main.py`：OpenAPI 补 `securitySchemes`（`patBearer`: http bearer，说明"kb_ 前缀 PAT"）——D9 收尾；
- [ ] 各新端点 `responses=` 挂 Stage 2 的 `err_responses()`（401/403/404/409/422）。

### 认证链扩展（auth/deps.py）
- [ ] `current_user` 内分流：token 以 `kb_` 开头 → PAT 路径（`sha256(token)` 查 `api_key_repo.get_by_hash`）；否则走 JWT 原路径。PAT 路径失败语义：**不存在/哈希不匹配/已吊销 → 401**（"令牌无效或已吊销"，不区分原因细节，防枚举）；
- [ ] PAT 路径复用 `get_user_with_tenant`：用户不存在 → 401；租户非 active → 403（与 JWT 完全一致）；
- [ ] `CurrentUser` 增字段 `auth_scope: str | None`（JWT 路径 = None 表示完整权限；PAT = "read_only"/"read_write"）——`@dataclass(frozen=True)`，检查全部构造点（含测试 fixture）同步；
- [ ] 新增依赖工厂 `require_scope_write`：`auth_scope == "read_write"` 或 `auth_scope is None` 放行，否则 `ForbiddenError(code="INSUFFICIENT_SCOPE", status=403)`（message 含当前 scope 与所需 scope）；
- [ ] 写操作端点接线（upload/建库/删库/删文档/会话改名/删会话等一切非 GET）：`Depends(require_scope_write)` 或在其后追加；**只读端点不加**；
- [ ] `last_used_at` 节流更新：距上次 > 60s 才写库（防每请求一写放大连接池压力）；
- [ ] 日志红线：明文 key 绝不落日志——`logging.redact` 处理认证上下文，PAT 路径日志只出现 `prefix`。

### 前端「开发者」控制台页
- [ ] `src/web/src/api/apikeys.ts`：`create/list/revoke`（复用 `client.ts`，401 处理沿用 utils/errors）；
- [ ] `src/web/src/views/Developer.vue` + `developer.css`（手写 CSS，参照 stage-0 原型逐屏实现）：① API Keys 管理（空态/列表/生成弹窗/成功弹窗=明文+警示条+一键复制/吊销确认）② MCP 接入卡片（server URL + Claude Desktop JSON 配置片段一键复制；**创建成功那一刻明文自动填入片段，关闭弹窗后回到占位符**，D8；卡片提示"MCP Server 在 Stage 4 上线后生效"）③ API 文档链接卡（`/docs`、`/openapi.json`）；
- [ ] `router/index.ts`：AppShell children 增 `{ path: 'developer', name: 'developer', component: Developer }`；`AppShell.vue` 侧栏导航加「开发者」顶级项；
- [ ] 明文 key 只存组件局部状态，弹窗关闭即销毁——**不进 Pinia、不进 localStorage、不进 URL**。

## 涉及文件

| 文件 | 动作 |
|---|---|
| `migrations/012_api_key.sql`（+ down） | 新建 |
| `src/app/repos/api_key_repo.py` | 新建 |
| `src/app/services/api_key_service.py` | 新建 |
| `src/app/auth/deps.py` | PAT 分流 + auth_scope + require_scope_write |
| `src/app/routers/auth.py` | 三个 /auth/api-keys 端点 |
| `src/app/routers/{kb,documents,query,excerpts}.py` | 写端点挂 require_scope_write |
| `src/app/main.py` | securitySchemes |
| `src/web/src/api/apikeys.ts`、`views/Developer.vue`、`views/developer.css`、`router/index.ts`、`components/AppShell.vue` | 前端新页 |
| `tests/integration/test_api_keys.py` | 新建 |

## 接口 / 行为契约

### api_key 表（migration 012）
```sql
CREATE TABLE api_key (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id      uuid        NOT NULL REFERENCES "user"(id) ON DELETE CASCADE,
    name         text        NOT NULL,
    scope        text        NOT NULL CHECK (scope IN ('read_only', 'read_write')),
    key_hash     text        NOT NULL UNIQUE,          -- sha256(明文) hex
    prefix       text        NOT NULL,                 -- 明文前 12 字符，列表识别用
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,
    revoked_at   timestamptz
);
CREATE INDEX idx_api_key_user ON api_key(user_id);
CREATE INDEX idx_api_key_active ON api_key(user_id) WHERE revoked_at IS NULL;
```
（D2：user_id 粒度即"用户级 PAT"；未来升级租户级 Key 时在此表上加 tenant 维度列/scope 枚举，不动既有行。）

### 凭证识别与 scope 矩阵
| 凭证 | 识别 | 有效条件 | auth_scope | 写操作 | 读操作 |
|---|---|---|---|---|---|
| JWT | 三段点分 | 验签通过 + 用户/租户实时有效 | None | ✅ | ✅ |
| PAT 读写 | `kb_` 前缀 + 哈希命中 + 未吊销 | 同上 | read_write | ✅ | ✅ |
| PAT 只读 | 同上 | 同上 | read_only | **403 INSUFFICIENT_SCOPE** | ✅ |
| 无凭证/无效/已吊销 | — | — | — | 401 UNAUTHORIZED | 401 |

### 生成响应（明文唯一出现点）
```json
{"id":"...","name":"我的 Agent","scope":"read_only",
 "key":"kb_9f86d081884c7d659a2f...","prefix":"kb_9f86d08188","created_at":"..."}
```

### 错误语义汇总
| 场景 | 响应 |
|---|---|
| 未带/格式错/未知/已吊销 PAT 调 API | 401 `{code:"UNAUTHORIZED"}` |
| 只读 PAT 调写端点 | 403 `{code:"INSUFFICIENT_SCOPE", message:"当前令牌为只读作用域…", details:{scope:"read_only", required:"read_write"}}` |
| 租户 suspended（PAT 有效） | 403（与 JWT 一致） |
| 生成时活跃 Key 已 20 把 | 409 `{code:"CONFLICT"}` |
| 重复吊销 | 409；吊销他人/不存在 | 404 |

## 测试计划

`tests/integration/test_api_keys.py`（scope 贯通为主轴）：
1. 生成：201 带明文（`kb_` 前缀）+ name/scope 正确；name 空白 400 / 超 50 字 422 / scope 非法 422；
2. 明文唯一性：库中 key_hash 与明文 sha256 对上；列表/再次查询均无明文字段；
3. 读写 PAT：列库 200 / 建库 201 / 上传 200（全链路可用）；
4. **只读 PAT：列库/列文档/查询类 200；建库、上传、删库、删文档、改/删会话全部 403 且 code=INSUFFICIENT_SCOPE**（scope 贯通测试核心）；
5. 吊销：吊销后该 PAT 调任何端点 401；重复吊销 409；吊销他人 Key 404；
6. PAT 用户隔离：A 的 Key 查 B 的 kb → 403/404（沿用 tenant_workspace 语义）；
7. JWT 回归：既有用 JWT 的集成测试全量绿（凭证并存不互扰）；
8. last_used_at：调用后字段更新；60s 内重复调用不重复写（行为可观测即可）；
9. 数量上限：第 21 把 409；
10. `/openapi.json` 断言 securitySchemes 含 patBearer。

## 验收标准

- 上述 10 条 pytest 全绿、既有全量 pytest 无回归；
- **Agent 实用验收**（规划 §4）：PAT + curl 完成"列库 → 上传文档 → 查询"全链路（读写 Key）；只读 Key 上传被 403；
- 前端走查（对照 mvp6-prototype.html）：生成弹窗"明文仅此一次"警示 + 一键复制、MCP 片段创建瞬间自动填入、吊销后占位符回归；
- 明文 key 在日志/响应体（生成之外）/前端持久化中三处均不存在（grep 日志抽查）。

## 踩坑预留

- **CurrentUser 是 frozen dataclass**：加字段后所有构造点（含测试 fixture、未来 Stage 4 的 MCP 侧构造）必须同步，漏一处就是 TypeError；
- 前缀判断用 `token.startswith("kb_")`——别用"是否含点"判 JWT（自定义 token 变体会误伤）；`decode_access_token` 对非法 JWT 抛错，PAT 分流要**在其之前**完成；
- PAT 认证失败统一 401、不细分"未找到/已吊销"——区分原因等于给枚举攻击递梯子；
- `key_hash` 用 sha256 不用 argon2：高熵随机 token 抗不了暴力也没必要抗（理由写进 repo 文件头注释，防 review 反复）；
- `prefix` 只存不猜：别试图从 hash 反推前 12 位；
- 吊销即时生效依赖"每请求回库查 key 行"——**不要给 key 行加进程内缓存**，吊销立即 401 是契约；
- last_used_at 节流阈值 60s 内的写入不做强一致要求（丢一次更新无害）；
- 前端成功弹窗关闭即销毁明文——状态提升到 store 就是事故（D8 的"不回显旧令牌"会被打破）；
- `require_scope_write` 要覆盖**未来新增写端点**：在 routers 写端点清单上补一行注释式清单，Stage 4 的 MCP 工具层单独复用 scope 判断（不依赖 FastAPI Depends）。

## 实现记录

（2026-12-15 回填）

### Migration 实际 DDL 偏差

无偏差：`migrations/012_api_key.sql` 与契约 DDL 逐字段一致（id/user_id/name/scope/key_hash/prefix/created_at/last_used_at/revoked_at + 双索引），已用 `scripts/migrate.py` 应用到本地 PG（5433/kb_saas），information_schema 验证通过。down 脚本 `migrations/down/012_api_key.down.sql` 文件存在且语法正确（drop 索引 → drop 表，含手动回退后删 schema_migrations 登记行说明），未执行（按任务要求）。

### 写端点接线清单（require_scope_write，routers 内留注释式清单）

| Router | 写端点 |
|---|---|
| kb.py | POST /kb（建库）、DELETE /kb/{kb_id}（删库） |
| documents.py | POST /kb/{kb_id}/documents（上传）、PATCH /kb/{kb_id}/documents/{doc_id}/meta、DELETE /kb/{kb_id}/documents/{doc_id} |
| query.py | PATCH /kb/{kb_id}/sessions/{session_id}（改名）、DELETE /kb/{kb_id}/sessions/{session_id}（删会话）；POST /kb/{kb_id}/query 属查询类（SSE 问答）**不挂**——只读 PAT 可提问 |
| excerpts.py | POST /kb/{kb_id}/excerpts、PATCH /kb/{kb_id}/excerpts/{excerpt_id}、DELETE /kb/{kb_id}/excerpts/{excerpt_id} |
| graph.py | 全 GET，无写端点 |

实现要点：`InsufficientScopeError(ForbiddenError)` 子类（errors.py），code=INSUFFICIENT_SCOPE 继承 403，符合"异常类型即语义"设计；`last_used_at` 节流在 SQL 条件里原子完成（`last_used_at IS NULL OR <= now() - interval '60 seconds'`），无先读后写竞争窗口；PAT 分流 `token.startswith("kb_")` 在 `decode_access_token` 之前；CurrentUser 加 `auth_scope: str | None = None`（默认值保持 JWT 构造点/测试 fixture 零改动，全仓仅 deps.py 一个构造点）。

### pytest 数量

全量 102 条：**101 passed + 1 既有 flaky**（tests/unit/test_email_verification_repo.py::test_insert_and_get_active_code——PG 容器时钟比宿主机快约 7-9ms，该断言 `expires_at - now() <= 600s` 一侧零余量，实测偏移下基线同样失败，与本 stage 无关；单跑该文件 9/9 绿）。新增 tests/integration/test_api_keys.py 9 条测试函数全绿（覆盖测试计划 10 条，其中第 7 条 JWT 回归由全量承担）。

### 前端走查

- `npm run build`（vue-tsc -b + vite build）无 TS 错误；
- vite dev（5174，5173 被占用）启动后 `/developer` 路由 200 返回 index.html，`/src/views/Developer.vue` 模块编译加载成功，未知路由仍 404（假 200 修复口径未破坏）；
- **走查中修复一处路由可达性缺陷**：Stage 1 的 SPA 假 200 修复把前端路由做成白名单（vite.config.ts `isFrontendRoute` 与 main.py `_is_frontend_route` 同口径），`/developer` 未登记时 dev/prod 直达均 404——两处白名单已同步补 `/developer`；
- UI 对照原型逐屏实现：page-head + 生成按钮、Keys 表格（prefix 副行/权限/状态 tag/吊销 link-btn）、空态、MCP 接入卡（占位符 ph 黄 ↔ 填入 filled 绿两态、Stage 4 上线 tag、dev-guide 提示）、API 文档卡（/docs、/openapi.json 行）、生成弹窗（scope 单选+hint）、成功弹窗（明文警示条+一键复制+meta）、吊销确认弹窗；D8 按原型实现——生成成功瞬间明文自动填入片段，成功弹窗关闭即销毁明文变量（plainKey=null 永不回显），来源 Key 吊销后片段回占位符；明文仅存组件局部 ref，不进 Pinia/localStorage/URL。浏览器 UI 自动化走查因沙箱 SSRF 策略无法访问 localhost，以 curl+构建+模块编译三层验证替代。

### Agent 实用验收（8001 实测，15 步全 PASS）

注册拿 JWT → 建读写/只读 PAT → 读写 PAT：列库 200 / 建库 201 / 上传 200 / 列文档 200 → 只读 PAT：列库/列文档 200，建库/上传/删库 403 INSUFFICIENT_SCOPE（details={scope:"read_only", required:"read_write"}）→ 吊销 204 → 吊销后调用 401 UNAUTHORIZED → 重复吊销 409 → /openapi.json securitySchemes 含 patBearer（http bearer，"kb_ 前缀 PAT…"）。

### 日志红线实测

短生命周期后端实测：完整明文 key（40+ 字符）在后端日志中出现 **0 次**；PAT 相关日志（已生成/认证通过/已吊销）只出现 prefix（12 字符）+ key_id + scope。源码 grep 无明文入日志调用点；logging.py SENSITIVE_KEYS（api_key/token/authorization）机制兜底仍在。
