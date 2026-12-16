# MVP8 规划：Credits 体系（计量 · 计价 · 账本）

> 状态：规划定稿，待实施
> 来源：`docs/待解决问题.md` 2.4（配额粒度演进）+ 产品战略栈第二层「Credit 配额体系 = 计量计价语言」
> 前置：MVP6/7 已合入 main（异步 job、MCP、频控、job 独立限流已就位）

## 1. 背景与定位

- **现状**：用量控制是按次配额（query 100 次/日、upload 50 次/日，`usage_counter` 租户级收口），提交即计、失败不退；`llm_client` 仅进程级 token 聚合——无 per-call 归因、流式不统计 token、无明细落库。
- **目标**：以 credits（积分）作为唯一用量货币：token 级计量 → 按模型计价 → 账户化扣减；档位（free/pro）决定月度额度；为会员体系与支付体系预留同一账本接口。
- **战略卡位**：credits = 计量计价语言。支付 MVP 接入时仅新增流水类型（`recharge` / `subscription_grant`），账本零改动；会员体系直接读同一余额。

## 2. 决策定稿

| # | 决策点 | 结论 |
|---|---|---|
| D1 | 扣减模式 | **预扣 + 结算**：提交按预估预扣，完成按实际 token 结算（多退少补），失败退款 |
| D2 | 旧按次配额 | **credits 全量替代**，`usage_counter` 判定退役；频控 rate limit 保留（防滥用 ≠ 用量控制，正交） |
| D3 | 免费额度形态 | **包月重置**，自然月惰性刷新（判定时检查 `granted_period`，不跑 cron） |
| D4 | 升级落地 | 本期**仅手动改库**（`tenant.plan`），前端零负担；升级入口留给支付 MVP |
| D5 | 错误契约 | `402` + `code=CREDITS_INSUFFICIENT` + `details.remaining/required/plan`；MCP `isError` 透传；与 429（频控）语义分离 |
| D6 | 归因机制 | contextvars 贯穿「路由 → 统一模型入口 → LightRAG 回调 → 后台 job」；请求开始绑定 `(tenant_id, user_id, kind, ref_id)` |
| D7 | 流式 token | `stream_options.include_usage=true` 采集末包 usage；供应商不支持时按估算兜底并标记 `estimated` |
| D8 | 明细表一表两用 | `usage_record` 同时作为未来 LLM trace 面板的数据底座（存耗时/状态/错误摘要），避免重复建表 |
| D9 | 负余额 | 结算允许轻微透支（负余额），下次预扣拦截；**预扣是唯一硬闸** |
| D10 | 计价范围 | LLM 全量计费；embedding 计量入账但费率极低（可调，允许 ≈0） |

## 3. 目标架构

```mermaid
flowchart LR
  subgraph 请求链路
    A[API 入口<br/>REST · MCP 同账本] --> B[余额闸门<br/>服务层收口判定]
    B --> C[统一模型入口<br/>llm_client · contextvars 归因]
  end
  C -->|归因| D[(用量明细表<br/>usage_record)]
  B -->|预扣 · 结算| E[(Credits 账户<br/>余额 + 流水 credit_txn)]
  D -->|换算入账| E
  E -->|余额 · 用量| F[前端展示<br/>余额 chip · 用量页]
```

| 层 | 职责 | 落点 |
|---|---|---|
| 计量 | 每次模型调用落明细（kind/model/tokens/credits/耗时/状态/trace_id/ref） | `llm_client` + contextvars + 流式 include_usage |
| 计价 | credits = (prompt×输入率 + completion×输出率)×模型费率，config 费率表驱动 | 换算函数独立可测 |
| 账本 | `credit_txn` 流水 + 余额列，可对账；扣减与业务同事务 | migration + credits_service |
| 额度 | 档位 free/pro → 月度额度，自然月惰性刷新 | `tenant.plan` 列 + 档位配置 |
| 判定 | 替换按次配额成为唯一用量闸门；频控保留 | `quota_service` → credits 闸门，REST/MCP 天然继承 |
| 展示 | 余额 chip + 用量明细页 + 不足引导 | 前端 + OpenAPI |

## 4. 数据模型（migration 015~017 草案）

### 4.1 usage_record（015）

```sql
create table usage_record (
  id bigserial primary key,
  tenant_id uuid not null,
  user_id uuid not null,
  kind text not null,              -- query / ingest_extract / ingest_keyword / embed
  model text not null,
  prompt_tokens int not null default 0,
  completion_tokens int not null default 0,
  credits numeric(12,4) not null default 0,
  estimated boolean not null default false,   -- 流式无 usage 时的估算兜底
  duration_ms int,
  status text not null default 'ok',          -- ok / error / truncated
  error_code text,
  trace_id text,
  ref_type text,                   -- job / doc / query
  ref_id text,
  created_at timestamptz not null default now()
);
create index idx_usage_record_tenant_time on usage_record (tenant_id, created_at desc);
create index idx_usage_record_ref on usage_record (ref_type, ref_id);
```

### 4.2 credit_txn + credits_account（016）

```sql
create table credit_txn (
  id bigserial primary key,
  tenant_id uuid not null,
  user_id uuid,
  type text not null,              -- grant / prehold / settle / refund（预留 recharge / subscription_grant）
  amount numeric(12,4) not null,   -- 正=入账，负=扣减
  balance_after numeric(12,4) not null,
  reason text,
  ref_type text,
  ref_id text,
  period text,                     -- grant 归属月，如 '2026-12'
  created_at timestamptz not null default now()
);
create index idx_credit_txn_tenant_time on credit_txn (tenant_id, created_at desc);

create table credits_account (
  tenant_id uuid primary key,
  balance numeric(12,4) not null default 0,
  granted_period text,
  granted_amount numeric(12,4) not null default 0,
  updated_at timestamptz not null default now()
);
```

### 4.3 档位挂租户（017）

```sql
alter table tenant add column if not exists plan text not null default 'free';
```

单一事实源：档位在 `tenant.plan`；`credits_account` 不冗余 plan，只存余额与发放周期。

### 4.4 档位与费率配置（config.py，建议值待实测校准）

```python
CREDIT_PLANS = {
    "free": {"monthly_credits": 500},
    "pro":  {"monthly_credits": 5000},
}
CREDIT_RATES = {  # credits / 1k tokens
    "doubao-seed-2.1-lite": {"input": 1.0, "output": 2.0},
    "BAAI/bge-m3":          {"input": 0.02, "output": 0.0},  # D10 极低费率
}
CREDIT_PREHOLD = {"query": 15, "ingest_chunk": 1.5}  # 预扣单价
```

## 5. 计价与额度规则

- **公式**：`credits = (prompt_tokens × rate_in + completion_tokens × rate_out) / 1000`
- **建议额度**：free 500/月（≈ 50 次问答，或 1 次大文档入库量级）；pro 5000/月。数字在 Stage 1 实测用量后校准（可与 2.7 提并发的实测数据一起看）。
- **惰性刷新**：任何判定/记账前检查 `granted_period`：早于当前自然月 → 发放本月 grant（`type=grant, period=当月`）并更新账户，不跑 cron。
- **预扣时机**：
  - query：提交 job 时按 `CREDIT_PREHOLD.query` 预扣（txn=`prehold`，ref=job_id）。
  - upload：提交时按文件大小粗估 chunk 数预扣；抽取完成按实际 usage 一次结算（多退少补，不中间调整；偏差由 D9 负余额容忍兜底）。
- **结算**：pipeline 完成后汇总该 ref 的 `usage_record` → `settle`（实际 - 已预扣的差额）；失败 → `refund` 全额退预扣。

## 6. 判定与错误契约

- 闸门收口 `quota_service` → `credits_service.prehold(tenant, kind, ref)`：余额 < 预扣额 → 抛 `CreditsInsufficient` → HTTP `402`，body：`code=CREDITS_INSUFFICIENT`，`details={remaining, required, plan}`。
- MCP：工具返回 `isError` 内容透传同结构（`isError=true` + JSON text）。
- OpenAPI：错误响应 schema 增补 402；`llms.txt` 错误码表同步。
- 频控保留：RateLimit 头族与 429 语义不变（频控 ≠ 用量）。
- 退役：`usage_counter` 判定逻辑与相关 config 下线；表保留一个版本周期后归档（Backlog）。

## 7. 前端范围

- 顶栏余额 chip（点击进用量页）。
- 用量明细页：时间范围筛选 + 按 kind/日聚合汇总 + 明细列表（tokens / credits / status）。
- 402 不足引导：弹窗展示余额、所需、当前档位说明；本期无购买入口，文案引导"下月刷新/升级档位"。
- Stage 0 交付 HTML 交互原型（惯例目录 `mvp8-prototype`）。

## 8. Stage 拆分

| Stage | 内容 | 交付 / 验证 | migration |
|---|---|---|---|
| 0 | 原型同步 | HTML 交互原型（余额 chip / 用量页 / 不足引导）确认 | - |
| 1 | 计量层打通 | contextvars 归因 + 流式 usage 采集 + `usage_record` 全链路落明细；`tests/check_usage_metering.py`（入库/问答双链路断言明细行） | 015 |
| 2 | 账本与额度 | `credit_txn`/`credits_account` + `tenant.plan` + 档位惰性发放 + 预扣/结算/退款事务；对账脚本（余额 ≡ Σ流水） | 016/017 |
| 3 | 判定与契约 | credits 闸门替换按次配额、402 契约、OpenAPI/llms.txt 增补、REST+MCP 双通道扣减验证、余额/用量查询 API | 依赖 S2 |
| 4 | 前端 | 余额 chip + 用量明细页 + 不足引导 | 依赖 S0/S3 |
| 5 | 回归与报告 | 全链路回归（REST + MCP）、对账校验、MVP8 最终报告、待解决问题 2.4 勾销 | 全部 |

执行规则沿用 MVP 约定：功能分支按 Stage 开发，每 Stage 单独 commit，全部完成后统一 review。

## 9. 验收标准

1. REST 与 MCP 同账本：两通道扣减一致，MCP 无旁路。
2. 预扣→结算→退款闭环：对账脚本验证 `balance ≡ Σ(credit_txn.amount)`。
3. free 耗尽 → `402 CREDITS_INSUFFICIENT`；手动改 `plan=pro` 后新额度生效。
4. 流式回答 token 计入 `usage_record`（include_usage 生效，`estimated=false`）。
5. 跨月首次判定自动发放本月 grant（惰性刷新）。
6. 旧按次配额判定退役，全量回归绿。

## 10. 明确不做

支付/充值购买/订阅管理页、pricing 后台管理、多币种、发票；`usage_record` 分区归档（Backlog）；多模型分阶段路由（独立 Backlog 项，不在本 MVP）。

## 11. 开放问题

- 费率/额度数字均为建议值：Stage 1 上线实测后校准（结合 2.7 提并发改造的实测 token 数据）。
- 流式 usage 的 Ark `stream_options.include_usage` 兼容性需 Stage 1 首日验证，不支持则走估算兜底（D7）。
- `usage_record` 体量增长：先靠索引 + 时间过滤，出现性能问题再分区（记 Backlog）。
