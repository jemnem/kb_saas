# Stage 3 — 前端：登录页注册视图 + api/auth.ts

> 拆自《MVP4功能设计方案.md》§8。原型蓝本：mvp4-prototype.html（Stage 0）。

### 阶段目标
登录页支持「登录 / 注册」切换；注册走邮箱验证码全流程；登录参数从用户名换成邮箱；令牌处理零改动（复用现有内存 + HttpOnly Cookie 架构）。

### 🔧 具体任务
| 文件 | 改动 |
|---|---|
| `src/web/src/api/auth.ts` | `login(email, password)` 参数改邮箱；新增 `sendRegisterCode(email)`（200/429）、`register({email, code, username, password})`（返回 TokenPair，与 login 同构）；UserOut 类型加 `email` |
| `src/web/src/views/Login.vue` | 顶部「登录 \| 注册」标签页切换（复用原型样式与 theme.css 令牌）；注册表单四字段（邮箱/验证码+获取按钮/昵称/密码）；获取按钮 60s 倒计时（200 即启动；429 停止并提示）；前端预校验（邮箱格式/6 位码/昵称长度/密码长度）不过不发请求；错误映射：400→「验证码错误或已失效」、409→「该邮箱已被注册」、422→字段级、429→「发送过于频繁」；成功 → 「注册成功，已自动登录」→ 跳转主界面；登录 401 文案改「邮箱或密码错误」 |
| token store | **零改动**（注册 201 与登录 200 走同一入库路径）；仅确认 UserOut.email 展示处（顶栏/菜单）如需要则替换 username 展示逻辑 |

### 边界场景（必须覆盖）
| 场景 | 处理 |
|---|---|
| 倒计时中切到登录页再切回 | 计时器状态保留或重置均可，但不得重复叠加计时器（watch 清理） |
| 注册成功但 /me 拉取失败 | 走现有登录同款错误处理，不清 token |
| 验证码粘贴带空格 | 提交前 trim；粘贴非数字即时校验提示 |
| 重复点击「获取验证码」 | 倒计时期间按钮 disabled，防连点 |
| 网络错误发码 | 提示通用网络错误，按钮恢复可点（不启动倒计时） |

### 需要实现的文件
`src/web/src/api/auth.ts`、`src/web/src/views/Login.vue`。

### ✅ 验证方式
浏览器走查（对照原型）：登录/注册切换、倒计时、四类错误态、真实收码注册一次（QQ 邮箱）、注册后自动进入主界面且刷新页面登录态保持；`npm run build` 通过。

### 常见坑
- 401 刷新竞态：注册后立即可能有并发请求踩 401-refresh 队列，现有机制已处理，别新造轮子；
- 倒计时用 `setInterval` 必须 `onUnmounted` 清理，防止路由跳走后仍跑；
- UserOut 顶栏如果原来显示 username（昵称）保持不变即可，email 无需新展示位。

---

## 执行记录（2026-12-14）

1. **改动面**：api/auth.ts（User 加 email、sendRegisterCode/register/registerPayload 类型化、login 改 email）、stores/auth.ts（login/register 签名）、Login.vue（auth-tabs 切换 + 注册四字段 + code-row 倒计时按钮）、login.css（auth-tabs/code-row/btn-ghost/占位样式，与原型对齐）。token store 逻辑零改动。
2. **错误处理直接复用 friendlyMessage**：后端 message 本就面向用户（「验证码错误或已失效」「该邮箱已被注册」「发送过于频繁，请稍后再试」「邮箱或密码错误」），前端透传即可，未新增本地翻译表条目。
3. **倒计时实现**：60s setInterval；sending/loading 分离（发送中…与倒计时独立状态）；发送失败不启动倒计时、按钮恢复；onUnmounted 清理；倒计时期间按钮 disabled 防连点（浏览器实测二次点击被 disabled 拦截）。
4. **浏览器走查（dev 全链路，验证码经 debug 列回读）7 项全过**：tab 切换与字段差异、空/非法邮箱不发请求、倒计时启动与递减、倒计时防连点、验证码注册成功自动登录跳主界面、错密码 401 文案、正确密码登录成功。
5. 真实 QQ 邮箱收码走查留 Stage 4。`npm run build` 通过。
