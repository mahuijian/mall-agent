---
name: abnormal-refund-risk-audit
description: 当涉及高金额订单（≥500元）申请仅退款、用户已签收却声称未收到货要求退款、或主管要求对买家历史退单率做风控前置核查时触发。
agent_scope:
  - data_agent
required_tools:
  - get_order_by_order_no
  - list_orders
tool_tags:
  - order_read
  - risk_read
---

# 大额与异常退款申请前置风控核查 SOP

## 1. 适用目标
在大额或存疑售后进入 `order_agent` 动账退款前，由 `data_agent` 核查当前订单履约真相及该买家近期历史退单集中度，识别恶意“仅退款”套利风险。

## 2. 标准核查步骤

### Step 1：核验目标订单履约状态与金额
调用 `get_order_by_order_no(order_no)`：
- 记录订单实付金额 `payAmount`、当前状态 `status`（重点关注是否已处于 `DELIVERED` 已签收状态）。

### Step 2：拉取当前用户近期历史订单分布
调用 `list_orders(user_id=当前登录用户整数ID, page=0, size=10)`（注意：`user_id` 必须严格等于当前会话 `user_id`，严禁传其他用户 ID）：
- 统计返回列表中总订单数 `total_checked` 以及状态为 `REFUNDED` 的订单数 `refunded_cnt`；
- 计算近期退单率 `refund_ratio = refunded_cnt / total_checked`。

### Step 3：输出风控分级判定建议
- **🔴 高危拦截建议**：若（目标订单 `status == "DELIVERED"` 却声称未收到货且 `payAmount >= 500`）**或**（历史订单数 ≥ 4 且 `refund_ratio >= 0.5`）：
  - 在 `key_facts` 标注 `risk_level=HIGH`、`recent_refund_ratio=...`；
  - 在 `suggested_next` 中明确建议主管：**“命中高风险仅退款特征，禁止派发 order_agent 自动退款，建议直接 handoff_human 转风控专员人工核实物流底单”**。
- **🟢 正常放行建议**：未命中上述高危特征时，标注 `risk_level=NORMAL`，允许进入后续常规售后判断。