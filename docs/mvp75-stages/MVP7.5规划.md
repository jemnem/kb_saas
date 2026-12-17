# MVP7.5 规划：五路通道 Provider 独立配置（仅环境变量）

> 状态：规划定稿，待用户确认后执行
> 来源：用户提出五路 LLM/embedding 通道独立配置需求（extract / keyword / query / vlm / embedding），2026-12-17 产品分析定稿。
> 本 MVP 为配置/引擎接线改动，无新交互页面，**不做原型**，规划轻量化（单文档 + 三 Stage）。

## 一、背景与产品决策

### 1.1 问题

当前全平台只有一套主 LLM 配置（`LLM_BINDING / LLM_MODEL / OPENAI_API_BASE / OPENAI_API_KEY`）+ 一套独立 embedding 配置（`EMBEDDING_*`，SiliconFlow BGE-M3）。入库抽取与查询生成共用同一模型，无法实现"入库链路便宜模型、查询链路高质量模型"的组合。

### 1.2 产品判断（2026-12-17 分析定稿）

模型 provider 配置的归属层级判定：

| 判断标准 | 事实 | 指向 |
|---|---|---|
| 谁付钱 | 模型 API 账单平台统一付 | 运营成本变量 |
| 影响谁 | 五路通道决定全平台所有租户的抽取/查询行为 | 全局配置 |
| 改错后果 | 换 embedding = 全库向量重建，不可逆 | 高危运维操作 |

结论：这是**平台运营配置**，不是租户功能。三条路线对比后决策：

| 路线 | 结论 |
|---|---|
| A 环境变量 | **采纳（本期）**：零界面改动、key 不落库、部署即审计 |
| B 平台管理界面 | 推迟：需新增平台 admin 身份 + key 加密落库 + 审计基建；且需先定义 BYOK 与 Credits 计费边界，留到支付/会员 MVP 同期设计 |
| C 租户级 BYOK | 远期商业化功能：直接打破 MVP8 Credits 计费模型（自带 key 扣不扣 credits），不纳入 |

关键概念澄清：现有 `admin` 是**租户内**等级制角色（`viewer < member < admin < owner`，deps.py `_ROLE_RANK`），隐式租户下人人都是 owner，无法用于区分"平台运营方"。若将来做界面配置，需先引入正交的平台 admin 身份（建议 `ADMIN_EMAILS` 环境变量白名单起步）——本期不做。

### 1.3 技术摸底结论（2026-12-17 实测）

- LightRAG 1.5.8 角色注册表（`lightrag/llm_roles.py:53-58`）：四个 LLM 角色 `extract / keyword / query / vlm`，每角色独立优先级队列（`concurrency_group=llm:{role}`）。
- **引擎不向注入的 `llm_model_func` 传任何角色标识**（无 role/hash/keyword_extraction 参数），靠 kwargs 启发式区分 extract/keyword/query 不可行。
- **引擎原生支持按角色注入**：`LightRAG(role_llm_configs={...})`（lightrag.py:1155），每角色可覆盖 func / max_async / timeout；未覆盖角色回落 base `llm_model_func`（lightrag.py:2355）——是"回落"不是"互斥"。
- 引擎官方 `EXTRACT_*` 等 env 仅在 `lightrag_server.create_app` 路径被消费；kb-saas 直接实例化 `LightRAG`，env 不会自动生效，需自行读取并组装 `role_llm_configs`。
- 每角色独立并发免费生效：引擎按 `{ROLE}_MAX_ASYNC_LLM` env 播种角色队列上限（llm_roles.py:140-165），无需额外接线。
- vlm 是纯预留：kb-saas 全项目无多模态场景，`VLM_PROCESS_ENABLE` 默认 False；且 vlm 调用携带 `image_inputs` 参数，当前 `unified_llm` 的 `_PROVIDER_KEYS` 过滤器会将其静默丢弃——启用 vlm 有前置改造。

## 二、决策定稿

| # | 决策点 | 结论 |
|---|---|---|
| D1 | 配置方式 | **仅环境变量**，启动时读取，改配置需重启。不做界面、不做 admin 身份/观测端点（推迟到支付/会员期与 BYOK 一起设计） |
| D2 | 通道范围 | 本期接线 **extract / keyword / query 三路**；embedding 维持现状不动（已独立且换模型=全库重建）；**vlm 角色不做**——角色归属澄清（2026-12-17 用户复核）：PDF 表格/公式分析在引擎里挂 **extract 角色**（pipeline.py:7662 MM analysis 走 `use_extract_func`），本期 extract 接线已覆盖其配置需求；vlm 角色仅服务独立图片输入（`image_inputs`，需 `vlm_process_enable=True`）。当前 kb-saas 用 pypdf 纯文本抽取，表格图片未进任何 LLM 链路，表格质量的真实前置是**解析器升级**（已登记待解决问题 3.4 Backlog，非本 MVP 范围） |
| D3 | env 命名 | 沿用 LightRAG 引擎官方命名：`{ROLE}_LLM_BINDING` / `{ROLE}_LLM_MODEL` / `{ROLE}_LLM_BINDING_HOST` / `{ROLE}_LLM_BINDING_API_KEY` / `{ROLE}_MAX_ASYNC_LLM` / `{ROLE}_LLM_TIMEOUT`（ROLE ∈ EXTRACT/KEYWORD/QUERY/VLM），运维可直接对照引擎官方文档 |
| D4 | 回退语义 | 通道以 `{ROLE}_LLM_BINDING` 为开关：**未设 → 该通道整体回落主配置**（行为与现状完全一致，零配置零行为变化）；已设 → 该通道 `LLM_MODEL / LLM_BINDING_HOST / LLM_BINDING_API_KEY` 三项必须显式配置（缺任一启动期 fail-fast 报错），`LLM_TIMEOUT / MAX_ASYNC_LLM` 可缺省（用引擎默认） |
| D5 | 统一入口不破 | 角色包装函数内部仍收敛到 `llm_client.unified_llm`（重试/信号量闸门/埋点不变）；wrapper 将 role 标签随调用透传，为 MVP8 `usage_record.kind`（ingest_extract / ingest_keyword）归因预留 |
| D6 | 引擎接线方式 | `rag_registry` 建实例时按已配置通道组装 `role_llm_configs` 传入 `LightRAG`；只覆盖已配置通道，未配置通道走引擎默认回落 base |
| D7 | 并发模型 | 引擎角色队列 `{ROLE}_MAX_ASYNC_LLM` 作为通道级闸门；kb-saas 全局 `LLM_MAX_CONCURRENCY` 保持总闸不变（进程级共享，MVP 阶段可接受；主通道与旁路通道分属不同 provider 时全局闸门偏保守，暂不细分） |
| D8 | 不做清单 | 不做界面/管理页；不做平台 admin 身份与观测端点；不做 vlm；不动 embedding（含 `EMBEDDING_FUNC_MAX_ASYNC` 接线）；不做配置热更新；不做租户级/KB 级模型配置 |

## 三、方案设计

### 3.1 配置流转

```mermaid
flowchart LR
  subgraph 启动期
    E["环境变量<br/>EXTRACT_LLM_* / KEYWORD_LLM_* / QUERY_LLM_*"] --> C["config.py<br/>通道读取 + fail-fast 校验"]
  end
  C --> R["rag_registry<br/>按已配置通道组装 role_llm_configs"]
  R --> L["LightRAG 实例<br/>未配置角色回落 base"]
  L -->|extract| W1["role wrapper<br/>role=extract"]
  L -->|keyword| W2["role wrapper<br/>role=keyword"]
  L -->|query 或回落| W3["unified_llm<br/>主配置"]
  W1 & W2 --> U["llm_client 统一入口<br/>重试 · 信号量 · 埋点"]
  U --> P1["per-channel client<br/>host/key/model 按通道"]
  W3 --> P0["主 client"]
```

### 3.2 config.py：通道配置结构

```python
@dataclass(frozen=True)
class LLMChannelConfig:
    role: str            # extract / keyword / query / vlm
    binding: str         # 开关：None = 未配置（回落主配置）
    model: str
    api_base: str
    api_key: str
    timeout: int | None  # None → 引擎默认
    max_async: int | None  # None → 引擎默认（{ROLE}_MAX_ASYNC_LLM 语义一致）
```

- `load_settings()` 遍历 `("extract", "keyword", "query", "vlm")` 读 `{ROLE大写}_LLM_*`；`binding` 未设 → 该通道整体记为 None（不构造半配置对象）；
- `binding` 已设 → model / host / key 缺一即抛启动错误（fail-fast，防"host 换了 key 还是旧 provider"类半配置事故）；
- vlm 本期只读不接线（D2 不做，配置读了也无效——是否连读取都跳过，实现时以"少代码"原则定，倾向 vlm 完全不读）；
- `.env.example` 补充三通道注释模板（默认注释掉，保持零配置=现状）。

### 3.3 llm_client：角色标签化 wrapper

```python
async def unified_llm_for_role(prompt, *, role: str, **kwargs) -> str | AsyncIterator[str]:
    """按 role 查通道配置；未配置通道直接转发 unified_llm（主配置）。"""
```

- per-channel `AsyncOpenAI` 客户端按 `(role, api_base, api_key, model)` 缓存（模式对齐 `get_embedding_client` 单例）；
- 重试策略复用统一入口既有逻辑（瞬时故障重试、鉴权/参数错误立即失败）；
- 全局信号量 `_gate` 不变（D7）；
- `unified_llm` 增加可选 `role` 参数（默认 None），埋点上下文记录通道标签——MVP8 `usage_record.kind` 归因的直接数据源，本期仅透传不落库。

### 3.4 rag_registry：组装 role_llm_configs

```python
role_llm_configs = {}
for ch in settings.llm_channels:          # 仅已配置通道
    role_llm_configs[ch.role] = RoleLLMConfig(
        func=partial(unified_llm_for_role, role=ch.role),
        max_async=ch.max_async,           # None → 引擎按 {ROLE}_MAX_ASYNC_LLM 或默认
        timeout=ch.timeout,
    )
rag = LightRAG(..., role_llm_configs=role_llm_configs or None)
```

- `RoleLLMConfig` 从引擎导入（site-packages lightrag/llm_roles.py），注册表只做组装不做角色语义；
- 实例缓存语义不变：通道配置是进程级静态配置（改配置重启），不涉及 MVP7 语言那种"首次创建固化"问题——所有实例同配置，无需区分。

### 3.5 默认行为不变验证

零配置（三个通道 env 全未设）时：`role_llm_configs=None` → 引擎四角色全部回落 base `unified_llm` → 行为与现状完全一致。这是回归测试的第一断言。

## 四、Stage 划分

| Stage | 内容 | 交付 |
|---|---|---|
| Stage 1 配置层 | config.py 通道结构 + fail-fast 校验 + `.env.example` 模板 + llm_client wrapper/per-channel client 缓存 + role 透传 + 单测（含半配置报错、零配置回落） | `feat(mvp7.5): Stage 1 配置层与角色包装` |
| Stage 2 引擎接线 | rag_registry 组装 role_llm_configs + 真实 smoke：配 extract 通道指向第二 provider，入库一份文档验证流量走新通道；query 走主配置验证回落 | `feat(mvp7.5): Stage 2 引擎角色接线` |
| Stage 3 回归验收 | pytest 全量 + 零配置回归断言（行为与现状一致）+ 中文抽取质量抽查（旁路通道不劣化）+ 实现记录回填本文档 | `docs(mvp7.5): 回归与实现记录` |

## 五、验收标准

1. 零配置启动：所有通道行为与现状一致（回归第一断言）；
2. `EXTRACT_LLM_BINDING` 已设但缺 model/host/key 任一 → 启动期明确报错（指出缺哪项）；
3. 配置 extract 通道后入库：抽取流量走通道 provider（日志/埋点可见 role 标签与目标 host），query/keyword 不受影响走主配置；
4. 配置 keyword 或 query 通道后发起问答：关键词抽取/生成分别走对应通道，流式正常；
5. 未配置通道（含 vlm）回落主配置，引擎实例上未出现对应 role 覆盖；
6. 统一入口约束保持：重试策略、全局信号量、埋点路径与改造前一致（代码审查确认 wrapper 内无旁路调用）；
7. pytest 全量通过。

## 六、执行注意

- 沿用 MVP6/7 执行规则：基于 main 拉功能分支 `feat/mvp7.5-channel-config`，每 Stage 单独 commit，全部完成后统一 review + 完整报告；
- `_PROVIDER_KEYS` 过滤器会丢弃引擎传来的 `_priority / response_format / image_inputs / enable_cot`——本期维持现状（`response_format` 被丢弃是否影响 JSON 抽取质量需在 Stage 3 抽查确认；实际上 `response_format` 若已被丢弃而现有抽取质量正常，说明引擎对该参数无强依赖，不改）；`image_inputs` 丢弃仅影响 vlm 角色（本期不接线），PDF 表格/公式分析挂 extract 角色不受影响；
- 通道 env 与引擎官方 env 同名（D3）：注意 kb-saas 是自行读取组装，不依赖引擎 config 层——两者名字相同但消费路径不同，文档里写清楚避免误以为设置了就自动生效；
- embedding 红线：本期任何改动不得触碰 embedding 配置与 EmbeddingFunc 构造（换模型=全库重建）；
- 服务验证用 Shell `run_in_background` 直接跑 uvicorn（沙箱内 dev.sh 会被回收），完整冒烟依赖用户侧真实 API key。

## 七、实现记录

> 2026-12-17 全部完成。分支 `feat/mvp7.5-channel-config`，三个 Stage 各一个 commit，未 push。

### 7.1 各 Stage 实际改动

| Stage | Commit | 实际改动 |
|---|---|---|
| Stage 1 配置层 | `58206a2` | `config.py`：`LLMChannelConfig`（frozen dataclass）+ `Settings.llm_channels`；`load_settings` 遍历 extract/keyword/query 读 `{ROLE}_LLM_*`，binding 为开关（未设/空白→通道整体不存在），已设则 model/host/key 缺一 fail-fast（错误一次列全缺失 env 并指名角色），timeout/max_async 可缺省（None→引擎默认）、非整数报错；**vlm 完全不读**（D2/D8 倾向项落定）。`llm_client.py`：非流式核心抽为 `_unified_llm_text`（闸门/重试/埋点唯一实现）；`unified_llm` 增加可选 `role` 埋点标签；`unified_llm_stream` 参数化 client/model/role；新增 `unified_llm_for_role`（未配置→转发 unified_llm，已配置→per-channel 客户端，按 (role, base, key, model) 缓存）。`.env.example` 补三通道注释模板。单测 15 条 |
| Stage 2 引擎接线 | `a172aed` | `rag_registry.py`：`_build_role_llm_configs()` 按已配置通道组装 `{role: RoleLLMConfig(func=partial(unified_llm_for_role, role=...), max_async, timeout)}`，`LightRAG(role_llm_configs=...)` 注入；零配置返回 None。单测 5 条（组装语义）+ `tests/check_llm_channel_routing.py` 分流验证脚本（真实 API，check_ 前缀不被 pytest 收集） |
| Stage 3 回归验收 | 本次 | pytest 全量 + 零配置回归断言（单测 + 真实服务启动）+ 中文抽取质量抽查 + 本实现记录 |

### 7.2 引擎核实结论（Stage 2 核实）

- **RoleLLMConfig None 语义**：未配置角色不进字典 → 引擎 `raw_func = cfg.func or base_llm_func` 回落 base `llm_model_func`（主配置），是回落不是互斥；`role_llm_configs=None` 与改造前行为完全一致。
- **角色 func 参数面**：引擎调用约定为 prompt 位置传参 + `hashing_kv / history_messages / response_format / _priority / keyword_extraction / stream` 等全部走 kwargs（`_wrap_llm_role_func` 绑定）；`unified_llm_for_role(prompt, *, role, **kwargs)` 完整承接，未知 kwargs 进 `_PROVIDER_KEYS` 过滤。
- **deepcopy 安全**：`func` 必须引用模块级函数——引擎初始化 asdict 会 deepcopy partial，模块级函数被原子拷贝、行为不变；绑定方法会把持有 asyncio.Task 的注册表拖进拷贝（同 `_embed_as_2d_array` 的既有教训）。

### 7.3 验收标准 1-7 勾稽

| # | 验收项 | 覆盖方式 | 结果 |
|---|---|---|---|
| 1 | 零配置启动行为与现状一致 | 单测 `test_zero_config_has_no_channels`（llm_channels==()）+ `test_zero_config_passes_no_role_configs`（role_llm_configs=None）；真实服务：.env 无任何 `{ROLE}_LLM_*` 键，uvicorn 直跑 /health 200，启动日志 9 行与应用启动→连接池→MCP→startup complete，无 role/通道新日志；wrapper 单测确认零配置转发 unified_llm | ✅ |
| 2 | 半配置 fail-fast | 单测：缺 host 指名 env、三项全缺一次列全、必填空白按缺失报错、timeout/max_async 非整数报错（4 条） | ✅ |
| 3 | extract 通道入库走通道 provider，query/keyword 不受影响 | 中文抽查：引擎日志 `extract LLM func: 4 new workers initialized`（角色队列生效）+ 完成日志 `role=extract model=doubao-seed-2.1-lite` + per-channel 客户端独立于主客户端实例；keyword/query 无通道键、无通道客户端（回落主配置）；入库 processed | ✅ |
| 4 | keyword/query 通道问答分流 + 流式正常 | Stage 2 `check_llm_channel_routing.py`：query 通道流式走 per-channel client + role=query 完成日志，keyword 回落；Stage 3 抽查 query（未配通道）流式正常（hybrid 49 chunks 实时生成带引用） | ✅ |
| 5 | 未配置通道（含 vlm）回落，实例无对应 role 覆盖 | 单测 `test_two_channels_leave_unconfigured_role_absent`（extract+query 同配时 keyword/vlm 不进字典）+ `test_vlm_never_read`（VLM env 全设齐也不产生通道）；抽查运行日志四角色（extract/keyword/query/vlm）队列均正常 shutdown——未覆盖角色走引擎默认注册 | ✅ |
| 6 | 统一入口约束保持 | 代码审查：wrapper 非流式/流式均收敛 `_unified_llm_text`/`unified_llm_stream`（全局信号量 `_gate`、瞬时故障重试、埋点为同一实现），无旁路调用；per-channel client `max_retries=0` 归一（重试策略归统一入口管） | ✅ |
| 7 | pytest 全量通过 | `tests/` 全量 149 passed（unit 50 + integration 99），34.23s | ✅ |

### 7.4 与规划的偏差

- **第二 provider 缺席的降级取舍**：当前 .env 只有主 LLM 一家（火山 Ark），Stage 2 smoke 与 Stage 3 抽查的通道均复用主配置同 host/key/模型名（doubao-seed-2.1-lite）。分流证明力来自 per-channel 客户端实例独立 + role 标签 + 通道 model 日志，非"不同 host 流量"；换第二 provider 时只改通道 env，无需改代码。
- **`unified_llm_stream` 参数化**：规划 3.3 只提到 `unified_llm` 加 role 参数；实现时流式入口也参数化 client/model/role（通道流式分流必需），埋点结构与改造前一致，role 标签仅在角色通道调用时进日志上下文（`_with_role`，None 时结构不变）。
- **`response_format` 疑问落定（执行注意遗留）**：引擎源码仅在 `entity_extraction_use_json=True` 时给 llm func 传 `response_format={"type":"json_object"}`（默认 False → 传 None），kb-saas 未开 JSON 抽取模式——该参数在当前链路上根本不出现，`_PROVIDER_KEYS` 丢弃与否无实际影响；抽查抽取 processed 且实体/关系质量正常，进一步佐证引擎对该参数无强依赖。维持现状不改。
- **文档清理注意**：`adelete_by_doc_id` 默认 `delete_llm_cache=False` 不清 LLM 缓存——抽查临时 workspace 清理后 `lightrag_llm_cache` 残留 7 行，需手动 DELETE（见 7.6 运维提示）。

### 7.5 中文抽取质量抽查（验收 3）

- 场景：extract 通道 env 指向主配置同 host/key（降级取舍见 7.4），564 字中文文档《新能源汽车产业链概览》经 rag_registry 组装的真实 LightRAG 实例入库（workspace 临时隔离，addon_params language=简体中文，模拟真实 zh KB）；PG 5433 隧道在线。
- 结果：doc status **processed**（1 chunk）；抽取 **40 实体节点 + 36 关系边**，无乱码、无碎片化。实体样例：`天齐锂业 [organization]`、`锂资源 [naturalobject]`、`磷酸铁锂 [artifact]`；关系样例：`赣锋锂业 -> 锂资源`、`恩捷股份 -> 隔膜`、`宁德时代 -> 特斯拉/蔚来/理想`（公司-客户关系抽取准确）。
- 分流与回落：extract 走 per-channel 客户端（role=extract 埋点可见）；query 通道未配——hybrid 非流式回答结构清晰引用抽取实体，流式回答实时生成 49 chunks（94 字带引用标注）正常。旁路通道未劣化抽取与问答。
- 清理：`adelete_by_doc_id` + `lightrag_llm_cache` 手动清理，全部 13 张 LIGHTRAG_* 表该 workspace 0 残留，临时 working_dir 已删除。

### 7.6 运维提示

- 通道 env 与引擎官方同名（D3），但 kb-saas **自行读取组装**：`config.py load_settings()` → `rag_registry._build_role_llm_configs()` → `LightRAG(role_llm_configs=...)`。设置即生效于新建 LightRAG 实例（实例懒创建，已有 workspace 实例空闲淘汰后重建时生效）；引擎官方 env 的消费路径（`lightrag_server.create_app`）kb-saas 不走，勿混淆。
- embedding 未动（EMBEDDING_* 红线全程未触碰）；通道配置是进程级静态，**改配置需重启**。
- 清理验证用临时 workspace 时，注意 `lightrag_llm_cache`（含 extract 抽取缓存与 query 缓存）不在 `adelete_by_doc_id` 默认清理范围。
