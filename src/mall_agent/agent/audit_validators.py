import json
import re
from typing import Any

from langchain_core.tools import BaseTool

# 基础设施不可用特征关键字（同时兼容标准 [UPSTREAM_*] 错误码与现有 client.py 中文超时提示）
INFRA_ERROR_MARKERS: tuple[str, ...] = (
    "[UPSTREAM_UNAVAILABLE]",
    "[UPSTREAM_TIMEOUT]",
    "DATA_SOURCE_UNAVAILABLE",
    "超时",
    "无法连接",
    "异常状态码 50",
)

# 高危写操作黑名单：只读核查与分析类 Graph 物理剔除，绝不挂载给大模型
HIGH_RISK_WRITE_TOOLS: set[str] = {"create_refund", "cancel_order"}

RAW_PHONE_REGEX = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
ORDER_NO_REGEX = re.compile(r"ORD[-_]?\d{8,}", re.IGNORECASE)


def filter_readonly_mcp_tools(tools: list[BaseTool]) -> list[BaseTool]:
    """按最小权限原则裁剪 MCP 工具集，物理移除退款与取消订单等高危写工具。"""
    return [t for t in tools if t.name not in HIGH_RISK_WRITE_TOOLS]

def is_upstream_infra_error(raw_output: Any) -> tuple[bool, str]:
    """
    判断 MCP 工具输出是否属于下游基础设施不可用故障（决定是否跳过重试直接交由 Replanner 改道）。
    同时兼容：
    1. MCP 标准 ToolError / ToolException 抛出的错误文本（如 "[UPSTREAM_UNAVAILABLE] ..."）
    2. 现有 mall-mcp-server 遗留的字典信封格式（{"ok": False, "error": "请求订单服务超时..."}）
    """
    if isinstance(raw_output, str):
        try:
            parsed = json.loads(raw_output)
        except json.JSONDecodeError:
            hit = any(marker in raw_output for marker in INFRA_ERROR_MARKERS)
            return hit, raw_output
    elif isinstance(raw_output, dict):
        parsed = raw_output
    else:
        return False, str(raw_output)

    if isinstance(parsed, dict) and parsed.get("ok") is False:
        err_msg = str(parsed.get("error", ""))
        hit = any(marker in err_msg for marker in INFRA_ERROR_MARKERS)
        return hit, json.dumps(parsed, ensure_ascii=False)

    return False, json.dumps(parsed, ensure_ascii=False)

def deterministic_static_check(draft: str, is_final_report: bool) -> list[str]:
    """Verifier 第一道防线：纯 Python 确定性静态校验（0 Token 成本、毫秒级拦截）。"""
    errors: list[str] = []
    if not draft or len(draft.strip()) < 15:
        errors.append("步骤输出内容为空或过短。")
        return errors

    if is_final_report:
        # 1. PII 隐私红线：拦截任何漏脱敏的 11 位手机号（兜底 query_ops_metrics_sql 等未脱敏通道）
        raw_phones = RAW_PHONE_REGEX.findall(draft)
        if raw_phones:
            errors.append(
                f"【数据安全红线】检测到未脱敏明文手机号 {raw_phones}！必须脱敏为 138****5678 格式。"
            )
        # 2. 审计凭证完整性：报告必须锚定具体的异常订单号
        if not ORDER_NO_REGEX.search(draft):
            errors.append("【审计要素缺失】报告中未列出具体的异常订单号（如 ORD2026...）。")
        # 3. SOP-PAY-019 业务禁忌：针对 ERR_PAY_4002 掉单严禁误导直接原路退款
        if "ERR_PAY_4002" in draft and "直接退款" in draft and "禁止" not in draft and "严禁" not in draft:
            errors.append("【违反 SOP-PAY-019】针对 ERR_PAY_4002 掉单严禁建议直接退款，应优先做支付状态同步补偿！")

    return errors