import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession

# 1. 严禁出现的写操作/危险函数黑名单
_FORBIDDEN_KEYWORDS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY|"
    r"EXECUTE|CALL|INTO|PG_SLEEP|PG_READ_FILE|LO_IMPORT|LO_EXPORT|SET|RESET)\b",
    re.IGNORECASE,
)

# 2. 允许大模型做统计分析的白名单表（防止大模型去 SELECT * FROM t_chat_message 偷看隐私会话！）
_ALLOWED_TABLES = {"t_api_error_log", "t_llm_call_log"}

# 匹配 FROM / JOIN 后的表名
_TABLE_REF_RE = re.compile(r"\b(?:FROM|JOIN)\s+([a-zA-Z_][a-zA-Z0-9_.]*)", re.IGNORECASE)

MAX_SQL_ROWS = 50


def validate_and_rewrite_sql(raw_sql: str)->str:
    """应用层静态校验：单语句 + 只读 SELECT/WITH + 表白名单 + 强制 LIMIT 封顶。"""
    sql = raw_sql.strip().rstrip(";").strip()
    if not sql:
        raise ValueError("SQL 不能为空")

    # 拦截多语句注入 (例如: SELECT 1; DROP TABLE t_order) 与注释绕过
    if ";" in sql or "--" in sql or "/*" in sql:
        raise ValueError("安全拦截：禁止包含分号多语句或 SQL 注释符")

    if not re.match(r"^(SELECT|WITH)\b", sql, re.IGNORECASE):
        raise ValueError("安全拦截：仅允许 SELECT 或 WITH 只读查询")

    bad_kw = _FORBIDDEN_KEYWORDS.search(sql)
    if bad_kw:
        raise ValueError(f"安全拦截：禁止使用关键字 '{bad_kw.group(0)}'")

    # 校验引用的表是否都在允许统计的白名单内（忽略 WITH 子句定义的 CTE 别名）
    cte_aliases = {m.lower() for m in re.findall(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s+AS\s*\(", sql, re.IGNORECASE)}
    referenced = {m.split(".")[-1].lower() for m in _TABLE_REF_RE.findall(sql)} - cte_aliases
    illegal_tables = referenced - _ALLOWED_TABLES
    if illegal_tables:
        raise ValueError(
            f"权限拦截：禁止查询表 {sorted(illegal_tables)}，仅允许查询指标表 {sorted(_ALLOWED_TABLES)}"
        )

    # 强制行数限制 LIMIT <= 50
    limit_match = re.search(r"\bLIMIT\s+(\d+)\b", sql, re.IGNORECASE)
    if not limit_match:
        sql = f"{sql} LIMIT {MAX_SQL_ROWS}"
    elif int(limit_match.group(1)) > MAX_SQL_ROWS:
        sql = re.sub(r"\bLIMIT\s+\d+\b", f"LIMIT {MAX_SQL_ROWS}", sql, flags=re.IGNORECASE)

    return sql

class MetricsSqlToolService:

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def query_metrics_db(self, sql: str) -> dict[str, Any]:
        try:
            safe_sql = validate_and_rewrite_sql(sql)
        except ValueError as exc:
            # 校验不通过不抛 HTTP 500，返回结构化错误让 Agent 自主改写 SQL
            return {"ok": False, "error_type": "VALIDATION_ERROR", "message": str(exc)}

        # 开启独立 Session（不污染 ChatService.chat 的主事务！）
        async with self._session_factory() as ro_session:
            try:
                async with ro_session.begin():
                    # 数据库内核级三重锁：当前事务只读 + 3秒慢查询熔断
                    await ro_session.execute(text("SET LOCAL TRANSACTION READ ONLY"))
                    await ro_session.execute(text("SET LOCAL statement_timeout = '3000ms'"))

                    result = await ro_session.execute(text(safe_sql))
                    rows = [dict(row) for row in result.mappings().all()]

                return {
                    "ok": True,
                    "executed_sql": safe_sql,
                    "row_count": len(rows),
                    "rows": rows,
                }
            except SQLAlchemyError as exc:
                # 捕获字段名写错、GROUP BY 漏字段等 PG 语法错误，原样喂回给大模型自反思修正
                orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
                return {
                    "ok": False,
                    "error_type": "POSTGRES_EXECUTION_ERROR",
                    "executed_sql": safe_sql,
                    "message": orig_msg,
                    "hint": "请核对 Tool 描述中的表结构字段名与 PostgreSQL 聚合/日期函数语法后重写 SQL。",
                }