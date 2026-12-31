---
name: order-cancel-intercept
description: 当用户申请取消订单、拍错重拍关闭订单、或对尚未签收的订单发起取消与仓配物流拦截写操作时触发。
agent_scope:
  - order_agent
required_tools:
  - cancel_order
tool_tags:
  - order_write
---

# 订单取消与仓配物流拦截执行 SOP

## 1. 🔴 状态机红线（对齐下游 Java `OrderStatus` 契约）
调用 `cancel_order` 前，必须根据主管任务中传达的订单当前状态执行前置判断：
- `PENDING_PAYMENT`（待支付） / `PAID`（已支付待发货）：🟢 **允许直接调用 `cancel_order`**（已支付订单下游会自动联动原路退回）。
- `SHIPPED`（已发货在途）：🟠 **有条件允许** —— 仅限普通快递且用户确认需要尝试物流拦截时调用 `cancel_order`（备注写明 `"在途申请物流拦截取消"`）；生鲜冷链一旦发出（`SHIPPED`）严禁调用取消拦截！
- `DELIVERED`（已妥投签收） / `COMPLETED`（已完成） / `CANCELLED` / `REFUNDED`：🔴 **绝对禁止调用 `cancel_order`**！已签收商品请直接在结论中告知主管“已签收订单不支持取消拦截，请引导用户走退货退款流程”。

## 2. 标准执行步骤

### Step 1：核对状态合法性
若上游尚未查明订单当前 `status`，请勿盲目调用 `cancel_order`，直接返回 `status="failed"` 并设置 `suggested_next="请先派 data_agent 查询该订单当前状态与商品类目"`。

### Step 2：规范调用取消接口
满足允许条件时，调用 `cancel_order(order_no=..., reason=...)`，`reason` 需清晰记录用户取消原因及当前所处履约阶段。

### Step 3：应对状态异常与驳回
若下游返回 `InvalidOrderStateException` 或收到 `[人工驳回]`，立即终止重试，如实回传最新状态。