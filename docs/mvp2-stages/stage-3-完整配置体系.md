# Stage 3 — 完整可配置参数体系：后端契约与校验

> 本文拆自《[MVP2功能设计方案-修正版.md](MVP2功能设计方案-修正版.md)》功能三 §3.1~§3.4。前置依赖：无（与收藏链路相互独立，可与 stage-1/2 并行）；本阶段定稿后端契约与档位常量，前端面板见 [stage-4-回答配置面板前端.md](stage-4-回答配置面板前端.md)；上一阶段未过关不要进入本阶段。

### 阶段目标
把 LightRAG QueryParam 的最小可行集透出为**完整参数体系**：`QueryIn` 扩展为全 Optional + 白名单枚举校验的参数模型，[query_service.py](../../src/app/services/query_service.py) 组装 QueryParam（业务层 history 轮数参数化），缺省维持现值、契约向后兼容。

### 前置知识
- **三层设计原则**：用户常用项进主界面、进阶项进折叠档位区、运维项只走环境变量（不进 UI）。
- **配置生效规则**：用户参数仅作用单次请求（随 `QueryIn` 传入，**不落用户偏好表**，MVP2 不做记忆用户设置）；`bypass` 模式下检索类参数无效；越界走白名单校验 422。
- 与 [stage-4](stage-4-回答配置面板前端.md)（前端面板）约定：**档位↔数值映射表前后端共用一份常量**。

### 🔧 具体任务

**1. 常用层参数（主界面平铺）**

| 参数 | 引擎字段 | UI 术语 | 取值 | 默认 |
|---|---|---|---|---|
| 检索范围 | `mode` | 标准 / 全局 / 深挖 / 混合检索 / 快速回答 / 直答 | mix / global / local / hybrid / naive / bypass | mix |
| 回答格式 | `response_type` | 详述 / 要点 / 简短 | Multiple Paragraphs / Bullet Points / Single Paragraph | Multiple Paragraphs |
| 自定义要求 | `user_prompt` | 输入框 | ≤ 500 字 | 空 |
| 上下文记忆 | 业务层 `conversation_history` | 0 / 3 / 5 / 10 轮 | 整数 | 5 轮 |

**2. 进阶层参数（档位制，不裸数字）**

| 参数 | 引擎字段 | 档位映射 | 默认 |
|---|---|---|---|
| 检索广度 | `top_k` | 窄 30 / 标准 60 / 宽 100 | 标准（60） |
| 引用密度 | `chunk_top_k` | 少 6 / 标准 12 / 多 24 | 标准（12） |
| 回答预算 | `max_total_tokens` | 精简 3000 / 平衡·引擎默认 / 详尽 8000 | 平衡 |
| 图谱配比 | `max_entity_tokens` / `max_relation_tokens` | 不独立暴露，随预算档位按比例派生 | 引擎默认 |
| 重排序 | 全局 rerank 配置 | 开 / 关；未部署 rerank 模型时置灰提示 | 跟全局 |

**3. 全局运维层（不进 UI，只确认不动）**：`CHUNK_SIZE / CHUNK_OVERLAP`（MVP2 不动）、`MAX_ASYNC / LLM_MAX_CONCURRENCY`（=8）、embedding 模型/端点（全阶段一致硬约束）、rerank 模型（未部署，进阶开关前置条件）、`LLM_THINKING`（disabled）、限流/配额（已配置）。

**4. 后端实现**：
- `QueryIn` 扩展为完整参数模型（全部 Optional + 白名单枚举校验，非法值 422）；
- `query_service` 组装 QueryParam：`conversation_history` 从固定注入改为参数化（0 = 无记忆单轮问答）；档位值映射为引擎数值；`bypass` 分支跳过检索类参数。

**5. 契约测试**：缺省全等回归（三个字段缺省时行为与 MVP1 完全一致）+ 非法枚举 422 + bypass 时检索参数无效。

### 需要实现的文件或模块
| 文件 | 职责 |
|---|---|
| `src/app/routers/query.py` | QueryIn 参数模型扩展 + 白名单校验 |
| `src/app/services/query_service.py` | QueryParam 组装、history 轮数参数化、bypass 分支 |
| 档位映射常量（后端侧） | 与前端共用同一份映射定义 |
| `tests/integration/`（契约测试） | 缺省回归 / 422 / bypass / history 轮数 |
| `docs/prototypes/mvp2-prototype.html` | 原型同步验证（抽屉档位交互已实现） |

### ✅ 验证方式
契约测试全绿 + 手工走查：不改任何参数提问 → 行为与 MVP1 一致；切换检索范围为「快速回答（naive）」→ 回答风格可感知变化且回答显著变快；切换「直答（bypass）」→ 无检索引用；进阶档位改「宽 / 多」→ 引用来源变多；非法值（脚本直发 API）→ 422；上下文记忆改 0 → 不带历史。

### 常见坑
- **缺省行为漂移**：扩展 QueryIn 最容易把默认值改偏——缺省全等回归测试必须先行，任何字段缺省 = 现网现值。
- **裸数字进 UI**：进阶层只允许档位语义（窄/标准/宽），数值映射收在常量表，前后端各暴露一份就是两份真相。
- **bypass 分支漏处理**：直答模式没有检索过程，top_k / chunk_top_k 等检索类参数全部无效，要显式短路而不是让引擎报错。
- **history 参数化破坏现有注入**：当前固定最近 10 条注入，改参数化后默认 5 轮——确认默认值是"5 轮"而非沿用 10 条，避免隐性变更。
- **user_prompt 长度校验**：≤500 字在后端模型层校验（422），前端只做提示不做最终防线。

### 📖 学习重点
能说清：为什么配置分三层（触达性 vs 安全性：运维项误改代价高，只走环境变量）？为什么用户偏好不落库（MVP2 契约最小化，单次请求作用域天然无状态同步问题）？契约测试"缺省全等回归"防的是什么回归？

## 实现记录

> 2026-12-13 完成并验收通过：单元 6 例（tests/unit/test_query_config.py）+ 集成 2 例（tests/integration/test_query_contract.py）全绿；全量 pytest 24/24。

### QueryIn 最终字段表（全部 Optional + Literal 白名单，非法值 422）
| 字段 | 类型（Literal） | 缺省行为 |
|---|---|---|
| `mode` | mix / global / local / hybrid / naive / bypass | 引擎现值 mix |
| `response_type` | Multiple Paragraphs / Bullet Points / Single Paragraph | 引擎现值 |
| `user_prompt` | str ≤500 字 | 不注入 |
| `history_turns` | 0 / 3 / 5 / 10 | 5 轮（= MVP1 固定注入 10 条，零漂移） |
| `top_k` | narrow(30) / standard(60) / wide(100) 档位标识 | 引擎现值（1.5.8 默认 40） |
| `chunk_top_k` | few(6) / standard(12) / many(24) 档位标识 | 引擎现值（默认 20） |
| `max_total_tokens` | lean(3000) / balanced(引擎默认) / rich(8000) | 引擎现值 30000 |

### 档位常量定稿与关键决策
- **档位常量**：`query_service.TOP_K_GEARS / CHUNK_TOP_K_GEARS / BUDGET_GEARS`；前端镜像 `src/web/src/api/queryConfig.ts` 的 `GEAR_VALUES`（跨语言无法单文件，两处同源镜像 + 注释互指，改动必须同步）。
- **图谱配比随预算派生**：lean/rich 档按 `budget/30000` 比例缩放 `max_entity_tokens`（6000→600/1600）与 `max_relation_tokens`（8000→800/2133）——不派生会撞引擎预算校验（entity+relation > max_total 直接异常）；balanced 不设任何 token 字段。
- **bypass 显式短路**：`build_query_param` 中 mode=bypass 直接返回，检索类档位全部不传引擎。
- **"标准"档 ≠ 引擎现值**：引擎默认 top_k=40/chunk_top_k=20，文档档位"标准"=60/12。协调方式：**前端 dirty-send**——`configPayload` 只发与缺省不同的字段，未改任何设置时请求体与 MVP1 完全相同（缺省全等回归的真正落点）；用户显式选"标准"才发 standard→60。前端默认 chip 显示"标准"语义标签，不等于发参数。
- **rerank**：走全局配置不进单请求契约（QueryParam.enable_rerank 为全局开关），前端置灰提示"未部署 · 不可用"。
- **`conversation_repo.list_recent` 补 limit 参数**（默认 `_HISTORY_LIMIT=10`），既有调用方零改动。

### 契约测试覆盖
- 缺省全等回归（opts=None 与 MVP1 手写 QueryParam 逐字段相等）；档位映射；预算派生；balanced 不动；bypass 短路；user_prompt/response_type 透传；7 组非法值 422（含裸数字 top_k=60、history_turns=2、user_prompt 501 字）；build_context history_turns 0/3/缺省=10 条。

### UX v2 增量（2026-12-13 二次评审定稿）：数值自定义档
- 用户反馈"只有 3~4 个档位剥夺了自定义可能性"→ **契约放宽为「档位标识 | 范围内整数」双形态**，档位保留为快速选择，范围内任意整数放行，越界 422。定稿范围：history_turns 0–20 / top_k 10–200 / chunk_top_k 1–50 / max_total_tokens 1000–30000。
- 实现：QueryIn 的 4 个数值字段改 `str | int | None` + `field_validator` 分形态校验（str 查档位表、int 查范围）；`query_service._resolve()` 统一解析（档位 → 映射值，整数透传）；`build_query_param` 的 truthy 判断改 `is not None`（自定义 0 不会被吞——虽范围下限已防住，语义上必须严格）。
- 测试影响：原"裸数字 422"用例（top_k=60 / history_turns=2 / max_total_tokens=3000）**已全部合法**，改为越界用例（top_k=500/5、history_turns=21/-1、max_total_tokens=500/40000）；合法放行语义由单元层 QueryIn 模型验证覆盖（**不发起真实 POST——合法请求会进 SSE 烧 LLM**，这是本次踩的测试设计坑）。
