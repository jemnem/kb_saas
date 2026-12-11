# MVP1 待解决问题

> Stage 5 实现过程中识别出的已知问题与增强方向。均为有意延后处理（不阻塞主线），每条记录场景、现状、期望与方案方向，供 MVP2 规划时评估。

## 1. SSE 断开后回答不完整（生成与推送未解耦）

**发现时间**：2026-12-09，Stage 5 查询接口实现与断开场景实测。

**场景**：用户发起问答后关闭页面 / 切断网络 / 取消请求，服务端 SSE 流被客户端断开取消。

**现状**（[routers/query.py](../src/app/routers/query.py)）：

- 客户端断开 → uvicorn 取消流生成器 → LLM 生成**立即中断**；
- 落库内容：user 消息完整（开流即落库），assistant 只存**已产出的截断部分**（`CancelledError`/`GeneratorExit` 分支处理）；
- 下次带同一 session_id 访问：历史自动注入 ✓，但上轮回复是截断版。

**期望**：断开后服务端在后台**继续生成完整回答并存库**；下次访问该会话自动带上完整历史（ChatGPT 网页版行为）。

**方案方向**：生成与推送解耦——LLM 消费在独立后台任务中完成并攒全量落库，SSE 仅作为"订阅转发"层，客户端断开只断转发不断生成。需要同时设计"孤儿生成任务"的收尾与失败处理。

**取舍**：

| 策略 | 优点 | 代价 |
|---|---|---|
| 现状（断开即停，存半截） | 省 token 费用，实现简单，无孤儿任务 | 历史里是半句话，体验差 |
| 解耦（后台生成完整存库） | 会话历史完整，体验好 | 用户走了也烧完 token；需管理孤儿任务与失败收尾 |

**附带发现**（本场景引出的已修复项，留档备查）：

1. 客户端断开抛 `CancelledError`/`GeneratorExit`（继承 `BaseException`），`except Exception` 接不住——需专门分支保存部分回复后原样上抛（`GeneratorExit` 后禁止再 yield）。已修复。
2. 消息表存在"孤儿 user 消息"（断开轮次只存了 user）属预期行为，不是数据 bug。

## 2. 查询首 token 延迟高（~50-90s）——已缓解 ✅

**发现时间**：2026-12-09，Stage 5 冒烟实测。

**场景**：SSE 问答从请求到首个 token 产出延迟明显，主要耗时在引擎关键词抽取的 LLM 调用（doubao-seed-2.1-lite 关键词轮生成 4000+ token，日志实测 54-94s）。

**根因（已确认，2026-12-09）**：doubao-seed 系列默认开启深度思考，思考输出占 completion token 大头。同题对比实测：thinking disabled 2.1s / 53 tokens，enabled 16.0s / 1089 tokens。

**已缓解（2026-12-09）**：新增 `LLM_THINKING` 配置（.env，默认 disabled），[llm_client.py](../src/app/llm_client.py) 经 `extra_body.thinking.type` 透传 Ark API，非流式与流式两条通道均已接入；检索本身 <2s，keyword 抽取从 40s 级降到秒级，完整链路首 token 延迟显著下降。

**剩余观察项**：若优化后仍不达标，可评估关键词抽取换更轻模型（引擎支持按 role 配置）。

**影响**：不阻塞功能正确性，影响交互体验。

## 3. 换 embedding 模型后旧 workspace 拒绝启动

**发现时间**：2026-12-09，Stage 2/5 期间实测（用户将 embedding 从 doubao 换为 SiliconFlow bge-m3）。

**场景**：`EMBEDDING_MODEL` 更换后，引擎对记录过旧模型基线的 workspace 抛 `EmbeddingBaselineMismatchError`，实例无法创建——导致该 KB 的文档列表/查询/删除全部失败。

**现状**：`delete_kb` 等"先 get 实例再操作"的编排会直接失败；旧 workspace 数据需 `lightrag-clear-storage` 或按 workspace 列 SQL 清理。

**方案方向**：产品层面明确策略——检测到基线不匹配时给用户明确报错并引导重建 KB；或提供迁移/重建工具（重嵌入旧文档）。MVP 阶段以"明确报错 + 手动重建"处理，工具化延后。

**业界参照（2026-12-09 讨论）**：embedding 层没有"备模型"概念——换模型 = 换向量空间 = 存量向量全部作废，只能全量重嵌入 + 蓝绿索引原子切换（计划内迁移），无法故障切换。真正的互备是 **同模型、多供应商部署**：同一份模型权重（如自托管或另一家供应商的 bge-m3）→ 同一向量空间，切换只改 API 地址，存量向量有效；LightRAG 基线校验只比对模型名+维度，不比对供应商，因此换供应商不触发基线不匹配。

## 3b. embedding 单 host，缺自动互备

**发现时间**：2026-12-09，Stage 5 收尾讨论（用户提出主/次模型互备需求）。

**场景**：embedding 供应商故障时查询/入库全挂。当前 [llm_client.py](../src/app/llm_client.py) 按 `EMBEDDING_BINDING_HOST` 单端点建唯一客户端，只有"手动互备"（改 .env + 重启，几分钟运维动作），无自动 failover。

**现状**：MVP 单实例可接受；真正需要自动互备的时机 = 多实例/生产化部署阶段。

**方案方向**：`EMBEDDING_BINDING_HOSTS=主,备` 多端点列表 + 客户端层熔断轮替（连续失败切备端点保持一段时间）。**硬约束**：备端点必须提供同名模型（向量空间一致，运行时只能校验维度、无法校验语义，约束要靠文档与注释钉死）；仅对瞬时故障（超时/连接/429/5xx）切换，401/参数错误直接报错。与限流改造（#5）同批作为"生产化前置项"。

## 4. 跨库检索（一个用户多个 KB 联合查询）

**发现时间**：2026-12-09，Stage 5 设计讨论。

**场景**：用户拥有多个知识库，希望一次提问覆盖多个库。

**现状**：接口为单库语义（`POST /kb/{id}/query`），一个 LightRAG 实例只服务一个 workspace；多库联合需聚合多实例检索结果并融合排序。

**方案方向**：新增聚合查询接口（并发调多实例检索 → 结果融合重排 → 单流返回）。成本与延迟显著上升，MVP 不做，接口语义已预留扩展空间。

## 5. 限流器为进程内存实现，多实例扩容时失效——已迁移 ✅

**发现时间**：2026-12-09，Stage 5 配额与限流实现。

**场景**：[ratelimit.py](../src/app/ratelimit.py) 的滑动窗口计数器存在进程内存字典里。单实例部署准确；一旦横向扩容（多容器 + 负载均衡），每实例只看到部分请求、各自独立计数——"每分钟 10 次"实际放行约 N×10 次，且哪次被拒取决于负载均衡分发，限流行为随机化。配额计数器在 PG 中（共享存储），无此问题。

**已迁移（2026-12-09，应用户要求，云上自动扩容场景）**：限流器迁到 PG 窗口表 `rate_limit_window`（migration 006，主键 tenant/kind/window_start），UPSERT 自增 + 固定分钟窗口，跨实例共享账本，扩容安全。细节：被拒请求随事务回滚撤销计数（与配额语义一致）；窗口翻转时顺带清理该租户的过期行（免定时任务）；**顺带补齐了 upload 接口的限流**（原实现只限了 query，`RATE_LIMIT_UPLOAD_PER_MINUTE=30`）。实测：429/回滚/跨租户隔离/kind 独立计数/过期清理/HTTP 接线全部通过。

**方案说明（按规模分级）**：PG 窗口表为当前方案（零新组件，与配额同一套运维模型）；**升级 Redis 的触发条件**：QPS 上千或限流查询开始挤占连接池（PG 方案唯一硬伤——每次判定占一个池连接）时，才迁 Redis `INCR + EXPIRE`。固定窗口最坏放行 2×per_minute 的边界突发，对保护模型预算的语义足够，真滑动窗口留待规模需要时评估。

## 6. 配额粒度演进：次数 → credits / token

**发现时间**：2026-12-09，Stage 5 配额设计讨论。

**场景**：现代 SaaS 普遍采用 credits 积分制（内部真实消耗按定价换算为统一积分，用户界面只见积分扣减），而非按原始次数计。

**现状**：MVP 按"次"计（query 100 次/日、upload 50 次/日，租户级收口、成员级留痕）。`llm_client` 已统计每次调用的 token 数，但未上报到用量体系。

**方案方向**：增加用量明细表（每次调用记 user/kind/tokens/时间），token × 换算率 = credits 扣减；套餐 = credits 包月额度。按成员单独限配额只需判定处加 `WHERE user_id`（计数已带该维度）。

## 7. 删除文档不清 query 答案缓存，同句重问命中删除前内容——已修复 ✅

**发现时间**：2026-12-09，Stage 6 集成测试（集成测试抓到的真实产品行为）。

**场景**：删除文档后，用**完全相同的问题**再次提问——引擎 query 答案缓存按问题文本（+查询参数）做 key，删除文档只清该文档的抽取缓存（`delete_llm_cache`），不清全局 query 缓存 → 同句重问直接命中删除前的缓存答案，用户能看到已删除文档的内容。

**已修复（2026-12-09，方案 = workspace 级清理）**：[doc_service.delete_document](../src/app/services/doc_service.py) 成功分支加一条 SQL——`DELETE FROM lightrag_llm_cache WHERE workspace=$1 AND cache_type='query'`。按文档精准反查不可能（query 缓存行内无 doc_id，引擎源码 `_REFERENCE_CARRYING_CACHE_TYPES` 仅含 "extract"，结构性限制）；workspace 级清理只损失"下次查询的缓存加速"，extract 缓存完好（删除护栏与重建依赖它，清了会重烧账单）。集成测试已把"同句重问"恢复为真实断言（修复回归锁）。附带发现：引擎实例内存缓存存在短窗口时序（删除清 PG 后立刻查询偶发命中内存旧索引），同属删除一致性范畴，PG 行数断言为准。

## 8. 召回质量评估体系（RAG eval）缺失

**发现时间**：2026-12-09，Stage 6 测试范围讨论。

**场景**：现有测试只断言"召回链路通 + 语言一致"（回答含文档特有词），无法回答"召回是否相关、排序好不好、多文档场景准确率"。

**现状**：Stage 6 集成测试的召回冒烟是二值断言（命中/不命中），不是质量评估。

**方案方向**：建标注集（问题 + 期望命中的文档/要点），跑批量检索统计命中率/排序位置；或引入 RAGAS 类框架评估 faithfulness/relevance。属于产品化阶段工作，不塞进 pytest。

## 9. 会话重命名与删除（问答页会话管理不完整）

**发现时间**：2026-12-11，Stage 7 问答模块体验评审。

**场景**：用户希望对左侧「会话历史」中的会话改名或删除（误建的会话、过时话题），目前两个操作都不可用。

**现状**：会话标题是列表查询时从 `conversation_message` 聚合动态取"首条用户消息"生成的（见 [conversation_repo.list_sessions](../src/app/repos/conversation_repo.py)），没有可写的标题存储，也没有删除接口；前端会话项无任何操作入口。

**方案方向**：

1. 迁移：新增会话级 title 存储（在 `migrations/003_conversation.sql` 基础上加列，或建 conversation 会话表）；
2. 后端两个接口：`PATCH /kb/{kb_id}/sessions/{session_id}`（改标题；列表查询时自定义标题优先、首条用户消息兜底）与 `DELETE /kb/{kb_id}/sessions/{session_id}`（消息连带清理），权限沿用 `tenant_workspace`；
3. 前端：会话项 hover 显示重命名/删除操作（重命名行内编辑、删除带"不可恢复"确认），删除当前活跃会话后清空 activeKey。

## 10. 问答检索选项未暴露（LightRAG QueryParam 大量可配项被硬编码）

**发现时间**：2026-12-11，Stage 7 问答模块体验评审。

**场景**：LightRAG `QueryParam` 提供丰富的查询配置（检索模式/回答格式/用户自定义指令等），但当前接口只透传 `query + session_id`，`mode="mix"` 等在 [query_service.py](../src/app/services/query_service.py) 硬编码，用户无法控制回答行为。

**现状**：`QueryIn` 仅两个必选字段；检索模式固定 mix、回答格式固定 Multiple Paragraphs、无自定义指令通道。

**方案方向**（已调研，最小可行集）：

1. **检索模式 `mode`**：local（实体细节）/ global（全局主题）/ hybrid / naive（纯向量）/ mix（图谱+向量，现值）/ bypass（不检索直答）。前端术语翻译为「标准 / 全局 / 快速回答」下拉，不裸露英文枚举；
2. **回答格式 `response_type`**：Multiple Paragraphs / Bullet Points / Single Paragraph → 「详述 / 要点 / 简短」；
3. **自定义要求 `user_prompt`**：可选输入框（如"用表格对比"），注入 prompt 模板。

进阶项按需跟进：`top_k`/`chunk_top_k` 做"详尽/平衡"档位（裸数字不进 UI）；`only_need_context` 可做"查看引用原文"调试入口；`enable_rerank` 与 token 预算类（max_entity/relation/total_tokens）保持全局配置。后端改动小：`QueryIn` 加三个可选字段（白名单校验）透传 QueryParam，缺省维持现值、契约向后兼容。
