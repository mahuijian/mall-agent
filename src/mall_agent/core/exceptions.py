"""业务异常与错误码。"""
from enum import IntEnum


class ErrorCode(IntEnum):
    """错误码约定：前三位与 HTTP 状态码一致，便于网关和前端统一处理（团队规范）。"""
    PARAM_INVALID = 40001            # 400：参数错误
    UNAUTHORIZED = 40101             # 401：未登录或 Token 无效/已过期
    SESSION_FORBIDDEN = 40301        # 403：无权访问该会话
    SESSION_NOT_FOUND = 40401        # 404：会话不存在或不属于当前用户
    MCP_SERVER_NOT_FOUND = 40402     # 404：MCP 服务不存在
    MCP_SERVER_EXISTS = 40901        # 409：MCP 服务名称已存在
    APPROVAL_NOT_PENDING = 40902     # 409：会话当前没有待审批操作
    APPROVAL_PENDING = 40903         # 409：会话存在待审批操作，暂不能继续对话
    INTERNAL_ERROR = 50000           # 500：未知错误
    TOOL_ROUNDS_EXCEEDED = 50001     # 500：工具调用回合超限
    MCP_CONNECT_FAILED = 50205       # 502：连接 MCP 服务失败
    LLM_UNAVAILABLE = 50301          # 503：大模型服务不可用


class AppError(Exception):
    """业务异常。Service 层抛出，全局异常处理器统一转换为响应。"""

    def __init__(self, code: ErrorCode, message: str, http_status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status