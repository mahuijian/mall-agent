"""HS256 JWT 生成与解析工具（纯标准库实现，无额外依赖）。

命令行快速生成测试 Token：
    uv run python -m mall_agent.core.auth --user-id 1001 --tenant-id 8888 --role customer
"""
import argparse
import base64
import hashlib
import hmac
import json
import time

from mall_agent.core.config import get_settings
from mall_agent.core.exceptions import AppError, ErrorCode
from mall_agent.schemas.user import CurrentUser, UserRole

_VALID_ROLES: frozenset[str] = frozenset({"user", "admin"})
_ROLE_TO_CODE: dict[str, str] = {"user": "u", "admin": "a"}
_CODE_TO_ROLE: dict[str, str] = {v: k for k, v in _ROLE_TO_CODE.items()}
_SHORT_SIG_BYTES = 12


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _sign(signing_input: str, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    return _b64url_encode(digest)


def _sign_short(signing_input: str, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    return _b64url_encode(digest[:_SHORT_SIG_BYTES])


def _get_secret(secret: str | None) -> str:
    return secret if secret is not None else get_settings().security.jwt_secret.get_secret_value()


def create_access_token(
    user_id: str,
    tenant_id: str | None = None,
    role: UserRole = "user",
    *,
    expires_minutes: int | None = None,
    secret: str | None = None,
) -> str:
    """生成紧凑短 Token（~36 字符，HMAC-SHA256 签名，携带 user_id / tenant_id / role / exp）。"""
    settings = get_settings()
    resolved_user_id = user_id.strip()
    if not resolved_user_id:
        raise ValueError("user_id 不能为空")
    if role not in _VALID_ROLES:
        raise ValueError(f"role 必须为 {sorted(_VALID_ROLES)} 之一，收到: {role}")

    resolved_tenant_id = (tenant_id or settings.rag.tenant).strip()
    ttl_minutes = expires_minutes if expires_minutes is not None else settings.security.jwt_expire_minutes
    exp_ts = int(time.time()) + ttl_minutes * 60

    raw_payload = f"{resolved_user_id}|{resolved_tenant_id}|{_ROLE_TO_CODE[role]}|{exp_ts:x}"
    payload_b64 = _b64url_encode(raw_payload.encode("utf-8"))
    signature_b64 = _sign_short(payload_b64, _get_secret(secret))
    return f"{payload_b64}.{signature_b64}"


def _decode_short_token(payload_b64: str, signature_b64: str, *, secret: str | None = None) -> CurrentUser:
    expected_sig = _sign_short(payload_b64, _get_secret(secret))
    if not hmac.compare_digest(signature_b64, expected_sig):
        raise AppError(ErrorCode.UNAUTHORIZED, "Token 签名校验失败", http_status=401)

    try:
        raw_payload = _b64url_decode(payload_b64).decode("utf-8")
        user_id, tenant_id, role_code, exp_hex = raw_payload.split("|")
        exp = int(exp_hex, 16)
    except (ValueError, UnicodeDecodeError) as exc:
        raise AppError(ErrorCode.UNAUTHORIZED, "Token 内容无法解析", http_status=401) from exc

    if time.time() >= exp:
        raise AppError(ErrorCode.UNAUTHORIZED, "Token 已过期，请重新登陆", http_status=401)
    role = _CODE_TO_ROLE.get(role_code)
    if not user_id or not role:
        raise AppError(ErrorCode.UNAUTHORIZED, "Token 载荷非法", http_status=401)
    return CurrentUser(user_id=user_id, tenant_id=tenant_id, role=role)  # type: ignore[arg-type]


def decode_access_token(token: str, *, secret: str | None = None) -> CurrentUser:
    """校验签名与有效期，解析出 CurrentUser；同时支持短 Token（2段）和标准 JWT（3段）。"""
    parts = token.strip().split(".")
    if len(parts) == 2:
        return _decode_short_token(parts[0], parts[1], secret=secret)
    if len(parts) != 3:
        raise AppError(ErrorCode.UNAUTHORIZED, "Token 格式非法", http_status=401)

    header_b64, payload_b64, signature_b64 = parts
    signing_input = f"{header_b64}.{payload_b64}"
    expected_sig = _sign(signing_input, _get_secret(secret))
    if not hmac.compare_digest(signature_b64, expected_sig):
        raise AppError(ErrorCode.UNAUTHORIZED, "Token 签名校验失败", http_status=401)

    try:
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
    except (ValueError, UnicodeDecodeError) as exc:
        raise AppError(ErrorCode.UNAUTHORIZED, "Token 内容无法解析", http_status=401) from exc

    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise AppError(ErrorCode.UNAUTHORIZED, "不支持的 Token 签名算法", http_status=401)
    if not isinstance(payload, dict):
        raise AppError(ErrorCode.UNAUTHORIZED, "Token 载荷格式非法", http_status=401)

    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or time.time() >= exp:
        raise AppError(ErrorCode.UNAUTHORIZED, "Token 已过期，请重新登陆", http_status=401)

    user_id = str(payload.get("sub") or "").strip()
    tenant_id = str(payload.get("tenant_id") or get_settings().rag.tenant).strip()
    role = str(payload.get("role") or "customer").strip()
    if not user_id:
        raise AppError(ErrorCode.UNAUTHORIZED, "Token 缺少 sub (user_id)", http_status=401)
    if role not in _VALID_ROLES:
        raise AppError(ErrorCode.UNAUTHORIZED, f"Token role 非法: {role}", http_status=401)

    return CurrentUser(user_id=user_id, tenant_id=tenant_id, role=role)  # type: ignore[arg-type]


def main() -> None:
    token = create_access_token(
        user_id="10001",
        tenant_id="8888",
        role="user",
        expires_minutes=10000000,
    )
    print("创建token", token)

    print("解码 token", decode_access_token(token))



if __name__ == "__main__":
    main()
