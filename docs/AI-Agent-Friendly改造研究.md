# kb-saas AI-Agent-Friendly 改造研究

> 研究日期：2026-12-10
> 参考来源：[Ora.ai](https://ora.ai/) 及其 [Agent-Ready 研究](https://ora.ai/research)（25.4 万站点扫描数据）
> 性质：纯研究文档，不含代码改动。结论可直接作为后续 Stage 规划输入。

---

## 1. 背景：Agent 是新的访客

Ora 的核心观点：**Agent（ChatGPT、Claude、Cursor 等）正在成为网站和 API 的新"访客"**，但绝大多数服务没有为它们做准备。其研究结论：

- 扫描的 25.4 万站点中，**99.7% 对 Agent 不友好**（评分低于 B）；
- 全网平均分 40 / 100，中位数 38，只有 **0.3% 达到 A 级**；
- **Agent-Ready 的业务被 Agent 推荐的概率约为普通站点的 2 倍**；
- 平均分自 2026 年 3 月以来从 5 分涨到 40 分——生态正在快速迁移，窗口期有限。

Ora 用四层加权模型给站点打分，权重设计与全网表现如下：

| 层 | 含义 | 权重 | 全网平均 | 全网通过率代表项 |
|---|---|---|---|---|
| **Discovery** 发现 | Agent 能否找到你 | 20% | 43% | llms.txt 存在（44.9%） |
| **Access** 读取 | Agent 能否读懂你提供什么 | 30% | 46% | OpenAPI spec 公开（11.1%） |
| **Usability** 使用 | Agent 能否登录、调用 API、完成任务 | 40% | 38% | OAuth 2.0（14%）、MCP Server（6.6%） |
| **Payments** 交易 | Agent 能否完成付费闭环 | 10% | 3% | x402 支付协议（0.06%） |

关键洞察：**"便宜的层"（元数据、发现）全网跑在前面，"需要真实工程投入的层"（鉴权、集成）严重滞后**——Usability 权重最高却只有 38 分，这正是机会所在。

---

## 2. kb-saas 现状诊断

对照四层模型逐层评估 kb-saas（Stage 5/6 完成时的状态）：

| 层 | 现状 | 缺口 |
|---|---|---|
| Discovery | 无任何 Agent 可发现的入口（无 llms.txt、未收录任何注册表） | 全缺 |
| Access | FastAPI 自动生成 openapi.json，但未公开暴露；文档面向人类阅读 | 需暴露 + 增加 Markdown 版 |
| Usability | JWT 短期令牌为自家 Vue 前端设计（交互式登录）；SSE 是查询唯一出口；errors.py 已有统一错误体系，但未面向机器优化 | 鉴权、错误码、任务模型、MCP |
| Payments | MVP 无支付 | 只需定价页可读，整层可暂缓 |

**一个重要判断**：Ora 的框架主要面向"让 Agent 读懂并操作你的网站"，而 kb-saas 的核心交付物是**数据服务（知识库检索/问答）而不是页面**。因此 kb-saas 的 Agent-Friendly 路线应偏 **API/MCP-first**：重点投入 Usability 层，网页层的 JSON-LD 等优先级放低。

---

## 3. 改造方案（按四层展开）

### 3.1 Discovery 层（20%）——让 Agent 找到你

| 动作 | 说明 | 成本 |
|---|---|---|
| `/llms.txt` | 站点根路径放置能力声明文件：产品一句话定位、核心 API 端点列表、文档链接、鉴权方式、MCP 端点（若有）。业界通过率 45%，是最基础的发现协议 | 极低（静态文件） |
| 注册 MCP registry | 有 MCP Server 后提交到官方注册表、skills.sh 等目录，让 Agent 生态可检索 | 低 |
| Agent discovery file | 部分平台读取的 Agent 发现文件，可随 llms.txt 一并覆盖 | 极低 |

### 3.2 Access 层（30%）——让 Agent 读懂你

| 动作 | 说明 | 成本 |
|---|---|---|
| 公开 `/openapi.json` | FastAPI 现成生成，配置暴露 + Swagger/ReDoc 文档页即可。全网只有 11% 做到，性价比极高 | 极低 |
| Markdown 版 API 文档 | Agent 读 Markdown 比渲染 HTML 准确得多。提供 `AGENT.md` / `api.md`：端点、参数、错误码、配额规则、示例 | 低 |
| 机器可读的能力/配额说明 | 每租户配额、限流规则、模型版本等写成结构化文档 | 低 |

### 3.3 Usability 层（40%，重点）——让 Agent 用起来

**① MCP Server（最重要的一项）**

把核心能力封装为 MCP 工具，建议首批工具集：

```text
kb_upload_document   上传文档到指定知识库
kb_list_documents    列出知识库内文档及状态
kb_query             知识库检索问答（非流式，返回完整答案+引用）
kb_list_kbs          列出当前租户的知识库
```

完成后，Claude Desktop / Cursor / 任意支持 MCP 的 Agent 可以直接挂载 kb-saas 作为知识库工具。**kb-saas 本质上就是"给 AI 用的知识库"，MCP 化是产品放大器，不是营销装修。**

**② 面向机器的鉴权（PAT / API Key）**

Agent 没法走浏览器交互式登录。现有 JWT 架构可平滑扩展：

| 方案 | 说明 | 适用 |
|---|---|---|
| PAT（个人访问令牌） | 用户在控制台手动生成长期令牌，作用域可限定只读/读写 | 最简单，MVP 首选 |
| API Key（租户级） | 面向租户/集成的密钥，走独立限流与配额池 | 面向第三方集成 |
| OAuth2 client credentials | 机器对机器授权，MCP 官方规范基于 OAuth 2.1 | 做 MCP 远程服务时需要 |

注意：现有 `refresh_token` 表和 `auth/deps.py` 的依赖注入结构支持新增一类凭证类型，不需要推翻现有体系。

**③ 统一 JSON 错误码（Agent 靠错误自愈）**

Agent 会根据错误响应决定重试策略。要求：

- 错误结构稳定：`{code, message, detail}`，code 全局唯一且语义化；
- 限流返回 `429` + `Retry-After` 响应头（现有 PG 窗口限流可直接输出）；
- 配额不足返回明确的 `quota_exceeded` 类错误码而非笼统 403。

**④ 长任务异步化（job 模型）**

Agent 不适合挂在一个 SSE 流上等 50–90s 首 token 延迟。提供任务模型：

```text
POST /documents        → 202 {job_id}     提交入库任务
GET  /jobs/{job_id}    → {status, result} 轮询状态
GET  /queries/{id}     → 完整答案 + 引用   取结果
```

这恰好与《MVP1待解决问题》中"①SSE 断开后回答不完整"是同一个解法方向：**生成与推送解耦**，后台生成完整回复落库，Agent 走轮询，Web 前端继续走 SSE。一次改造同时服务两边。

### 3.4 Payments 层（10%）——可暂缓

- MVP 无支付，整层可以先不做；
- 只需保证定价页存在且可读（可选 `pricing.md`）；
- x402/MPP 等支付协议全网采用率 <0.1%，观望即可。

---

## 4. 优先级路线图（按 ROI）

```mermaid
flowchart TD
    subgraph P0["P0 零成本 · 1 天内"]
        A1[公开 openapi.json + Swagger 页]
        A2["/llms.txt 能力声明"]
        A3[错误码规范化 + 429 Retry-After]
    end
    subgraph P1["P1 高价值 · 核心投入"]
        B1["PAT / API Key 鉴权"]
        B2["MCP Server（首批 4 工具）"]
    end
    subgraph P2["P2 生态扩展"]
        C1[Markdown 版 Agent 文档]
        C2[注册 MCP registry / skills.sh]
    end
    subgraph P3["P3 观望/暂缓"]
        D1[定价页机器可读]
        D2[WebMCP / NLWeb / x402]
    end
    P0 --> P1 --> P2 --> P3
```

| 优先级 | 内容 | 理由 |
|---|---|---|
| **P0** | openapi.json 暴露、llms.txt、错误码规范 | FastAPI 现成能力，改配置 + 写静态文件，几乎零风险 |
| **P1** | PAT/API Key、MCP Server | 决定 kb-saas 能否被 Agent 生态真正"用起来"，是产品放大器 |
| **P2** | Markdown Agent 文档、注册目录 | 有了 P1 的实体后再推广 |
| **P3** | Payments、低采用率协议 | 全网采用 <5%，价值未验证 |

---

## 5. 与现有规划的衔接

| 关联点 | 说明 |
|---|---|
| 《MVP1待解决问题》#1 SSE 断开回答不完整 | 与 Usability ④"长任务异步化"是同一解法：生成落库 + 轮询/拉取，Agent 与 Web 双端受益 |
| MVP1 待解决 #2 查询首 token 延迟 50–90s | 异步 job 模型天然掩盖延迟问题，Agent 侧不再感知 |
| Stage 4 鉴权体系 | PAT/API Key 可作为 refresh_token 之外的第三类凭证扩展，复用 deps.py 依赖注入 |
| Stage 5 限流/配额 | 429 + Retry-After 直接复用 PG 窗口限流的窗口信息输出 |
| 前端 Vue 3（Stage 7） | 控制台增加"API Key 管理"页面即可，与前端选型无冲突 |

---

## 6. 结论

1. **kb-saas 做 Agent-Friendly 不是可选项，而是产品定位的自然延伸**——它本来就是给 AI 用的知识库，Agent 化等于打开了第二分发渠道（Agent 推荐）。
2. **资源有限时按 ROI 打**：P0 三件事一天内可完成且零风险；P1 的 MCP Server + PAT 是决定性投入。
3. **异步 job 模型是"一鱼两吃"**：同时解决 Agent 可用性和 MVP1 已知的 SSE 断连问题，建议作为后续 Stage 的候选主题。

---

## 附：Ora 研究关键数据备查

- 四层权重：Discovery 20 / Access 30 / Usability 40 / Payments 10；
- 全网平均 40 分，中位 38，A 级以上仅 0.3%；
- 分层平均：Access 45.6% > Discovery 43.1% > Usability 37.7% > Payments 2.8%；
- 行业排行（27 类）：Commerce Tools 60 分居首，Travel 27 分垫底；Developer Tools 51 分（第 4）；
- 协议采用率（24 项检查）：llms.txt 44.9%、JSON-LD 30.7%、Markdown Agent 文档 27.6%、OAuth 2.0 14%、JSON 错误响应 12.7%、OpenAPI 11.1%、MCP Server 6.6%、WebMCP 4.9%、A2A agent-card 0.95%、NLWeb 0.54%、x402 0.06%；
- 排名前列的公司（Telnyx、Fly.io、Apify、Tavily、Exa 等）共同点：清晰的发现层 + MCP 端点 + 结构化数据 + 可用的鉴权——与本文 P0/P1 建议一致。
