---
name: fresh-damage-refund
description: 当执行生鲜/水果类目（如车厘子、草莓等）坏果变质按比例包赔退款、或部分金额售后赔付写操作时触发。
agent_scope:
  - order_agent
required_tools:
  - create_refund
tool_tags:
  - refund_write
---

# 生鲜类目坏果包赔核算与退款执行 SOP

## 1. 🔴 资金安全红线
1. **不支持无理由整单拒收全额退**：生鲜类目除整箱腐烂（坏果率 ≥ 50%）外，严禁未经比例核算直接按全额发起 `create_refund`。
2. **精确核算公式**：
   - 若坏果比例 < 50%：`应退赔付金额 = round(实付金额 * (坏果数量 / 总数量), 2)`；
   - 若坏果比例 ≥ 50%：按整单实付可退余额全额赔付。
3. **单笔上限意识**：系统硬护栏规定单笔退款超过 AI 提审上限（默认 2000.00 元）或超过订单剩余可退余额时会被 `[护栏拦截]`。遇到拦截时**严禁改小金额强行拆单重试**，应立即停止调用工具并在报告中建议主管转高级人工专员（`handoff_human`）。

## 2. 标准执行步骤

### Step 1：校验主管传入任务的完备性
确认主管 `task` 中已明确给出：
1. 目标订单号 `order_no`；
2. 经 `data_agent` 核实的订单实付金额与签收状态（必须在签收后 24 小时有效期内）；
3. 明确的计算后退款金额 `amount`（保留 2 位小数，且 `amount > 0`）。

### Step 2：发起受控退款调用（自动进入 HITL 审批）
调用 `create_refund(order_no=..., amount=..., reason=...)`：
- `reason` 必须采用规范审计格式：`"生鲜坏果包赔：总计X份坏损Y份，按比例核定赔付"`，以便前端审批台（`order_approval`）审核员一眼核验计算依据！

### Step 3：处理护栏或人工审批反馈
- 若返回 `ok=True`：在 `key_facts` 中记录 `refund_status=SUCCESS`、`refund_amount=...`、`new_status=...`。
- 若收到 `[护栏拦截]` 或 `[人工驳回]`：**绝对禁止原样或篡改参数二次调用 `create_refund`**，直接将 `status` 置为 `"failed"` 并如实汇报驳回原因。