---
name: err-pay-reconcile
description: 当用户反馈“已扣款/微信支付宝付了钱，但订单仍显示待支付(PENDING_PAYMENT)”或报错码命中 ERR_PAY_4002、疑似支付回调丢失（掉单）时触发。仅用于对账核查，不直接发起退款。
agent_scope:
  - data_agent
required_tools:
  - get_order_by_order_no
  - get_payment_gateway_logs
tool_tags:
  - order_read
  - payment_read
---

# ERR_PAY_4002（支付成功但订单卡在待支付）对账排障 SOP

## 1. 故障背景
大促高并发峰值下，微信/支付宝异步回调网关抢占 `mall-ops-mcp` 订单行锁超时或签名网络抖动，导致渠道已扣款成功，但商城订单仍停留在 `PENDING_PAYMENT`（或超时被系统关单变为 `CANCELLED`）。

## 2. 🔴 铁律红线
1. **双源交叉核验原则**：严禁只看订单表或只看用户口头描述！必须同时拉取订单详情与支付网关回调流水逐字段比对。
2. **禁止擅自建议直接退款**：若核实确属掉单且订单仍为 `PENDING_PAYMENT`，除非用户明确表态“不要商品了要求退钱”，否则在 `suggested_next` 中应建议优先走支付状态同步补单或人工推进履约，严禁诱导 `order_agent` 盲目退款。

## 3. 标准核查步骤（必须按序执行）

### Step 1：查询订单主表快照
调用 `get_order_by_order_no(order_no)`（注意：订单号形如 `ORD2026...`，**严禁**传给 `get_order_by_id`）：
- 记录订单状态 `order.status`、订单应付/实付金额 `order.payAmount`、归属用户 `order.userId`。
- **越权校验**：确认 `order.userId` 与当前会话 `user_id` 一致；若不一致，立即停止排查并在结论中报告越权风险。

### Step 2：查询支付网关回调流水
调用 `get_payment_gateway_logs(order_no)`，逐条检查返回的 `logs` 数组（字段已标准化为下划线格式）：
- 检查是否存在 `gateway_status == "SUCCESS"` 的流水记录；
- 比对金额：`paid_fee` 是否与订单金额一致；
- 检查回调落地状态：`callback_status` 是否为 `"FAILED"` 或 `"TIMEOUT"`，并记录 `trade_no`、`error_code`（如 `ERR_PAY_4002`）与 `callback_error`。

### Step 3：分类定性与结构化汇报
在提交给主管的 `key_facts` 中必须包含以下精确键值对：
- **分支 A（确认掉单 - 待补单）**：`order.status == "PENDING_PAYMENT"` 且存在 `gateway_status == "SUCCESS"` ➔ 记录 `reconcile_result=CONFIRMED_DROP_ORDER`、`trade_no=...`、`paid_fee=...`。
- **分支 B（关单冲突 - 需退回）**：`order.status == "CANCELLED"` 且存在 `gateway_status == "SUCCESS"` ➔ 记录 `reconcile_result=PAID_AFTER_CANCELLED`，提示订单已关单释放库存，需原路退款或转人工补偿。
- **分支 C（重复扣款）**：存在 **2 条及以上** 不同 `trade_no` 的 `gateway_status == "SUCCESS"` 流水 ➔ 记录 `reconcile_result=DUPLICATE_PAYMENT`，标记多扣笔数与流水号。
- **分支 D（渠道未扣款）**：所有流水 `gateway_status != "SUCCESS"` 或无流水 ➔ 说明实际扣款未成功，安抚用户核对银行账单冲正。