---
name: ops-metrics-sql-diagnosis
description: 当需要统计大盘订单履约指标、排查某时间段支付回调失败率突增、统计特定错误码(如 ERR_PAY_4002)影响订单量或编写只读运营分析 SQL 时触发。单笔订单查询请勿触发本技能。
agent_scope:
  - data_agent
required_tools:
  - query_ops_metrics_sql
tool_tags:
  - ops_sql
  - metrics
---

# 电商订单与支付履约监控 SQL 诊断 SOP

## 1. 🔴 安全护栏红线（违反将被 `data_guard` 直接拦截）
1. **严格只读单语句**：仅允许 `SELECT` 或 `WITH ... SELECT`，**严禁**出现分号 `;`、SQL 注释（`--` 或 `/* */`）及任何 DML/DDL 关键字。
2. **强制显式 `LIMIT`**：每条 SQL 末尾**必须显式携带 `LIMIT N`（且 `N <= 50`）**！不带 `LIMIT` 会被 `validate_readonly_sql` 直接软拦截打回！
3. **仅限访问以下 4 个授权表/视图**（严禁访问用户密码、银行卡、会话消息等隐私表）：
   - `v_ops_payment_metrics`（支付渠道小时级成功率与掉单汇总视图）
   - `v_ops_order_metrics`（订单状态分布与履约时效汇总视图）
   - `mall_orders`（订单主表：`id`, `order_no`, `user_id`, `status`, `total_amount`, `pay_amount`, `created_at`）
   - `mall_payment_gateway_logs`（网关流水表：`id`, `order_no`, `trade_no`, `channel`, `gateway_status`, `paid_fee`, `callback_status`, `error_code`, `callback_at`）

## 2. 标准诊断步骤与 Few-Shot 合规 SQL 范例

### Step 1：先查汇总统计，严禁无条件 `SELECT *`
排查批量异常时，先按渠道（`channel`）或错误码（`error_code`）聚合统计影响面：

```sql
SELECT channel, error_code, callback_status, COUNT(*) AS affected_cnt
FROM mall_payment_gateway_logs
WHERE gateway_status = 'SUCCESS' AND callback_status <> 'SUCCESS'
GROUP BY channel, error_code, callback_status
ORDER BY affected_cnt DESC
LIMIT 20
```

### Step 2：抽样受影响订单明细（按需）
若需定位典型受损订单号，关联 `mall_orders` 抽样 Top 10：

```sql
SELECT o.order_no, o.status AS order_status, p.channel, p.trade_no, p.paid_fee, p.error_code
FROM mall_orders o
JOIN mall_payment_gateway_logs p ON o.order_no = p.order_no
WHERE o.status = 'PENDING_PAYMENT' AND p.gateway_status = 'SUCCESS'
ORDER BY p.callback_at DESC
LIMIT 10
```

### Step 3：提炼指标结论
在 `key_facts` 中输出受影响总单数、主要错误码占比及Top渠道，**严禁**将原始多行 SQL 结果集直接原样粘贴进 `conclusion`。