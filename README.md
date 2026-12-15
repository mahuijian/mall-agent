# mall-agent

基于 FastAPI 的商城智能客服订单 Agent 后端。

项目使用 OpenAI 兼容的 Chat Completions 协议，通过工具调用查询当前用户的订单与物流信息，并实现了滚动摘要 + 滑动窗口的会话记忆、Prompt 前缀缓存布局、统一响应体、全局异常处理和请求链路追踪。

## 功能特性

- **多轮会话管理**：创建会话、发送消息、查看会话摘要与活跃消息。
- **Agent 工具调用**：支持订单状态查询和物流查询，查询范围严格限定为当前用户。
- **会话记忆**：
  - 使用 `tiktoken` 精确统计 Token，词表不可用时自动降级为字符估算。
  - 历史超过阈值后，将较早轮次压缩为滚动摘要，并软归档旧消息。
  - 仍超预算时按滑动窗口裁剪，保证 `tool_calls` 与 `tool` 消息不会被拆散。
  - 摘要失败时自动降级，不影响主对话流程。
- **Prompt 缓存友好**：稳定内容放在消息前部，动态内容放在消息末尾，最大化前缀缓存命中。
- **统一协议与响应**：`ApiResponse` 统一响应体、业务错误码、全局异常处理、`X-Request-Id` 透传。
- **调用可观测**：记录每次 LLM 调用的模型、Token 用量、缓存命中 Token 和耗时到 `t_llm_call_log`。
- **健康检查**：提供 `/healthz` 接口。

## 技术栈

| 分类 | 技术 |
| --- | --- |
| 语言 | Python 3.12 |
| 包管理 | uv |
| Web 框架 | FastAPI + Uvicorn |
| 数据校验 | Pydantic v2 + pydantic-settings |
| 数据库 | PostgreSQL + SQLAlchemy 2.0 Async + asyncpg |
| LLM | OpenAI Python SDK（兼容 OpenAI 协议的服务） |
| Token 计数 | tiktoken |
| 数据库迁移 | Alembic（配置待补齐） |
| 开发工具 | pytest、pytest-asyncio、httpx、ruff、mypy |

## 架构与核心流程

### 目录分层

```text
api        HTTP 层：路由、请求响应 Schema、依赖注入
services   业务编排：Agent 循环、会话事务、记忆调用
agent      提示词、工具 Schema 与工具执行器
memory     Token 计数、消息协议守护、上下文裁剪与滚动摘要
repositories  数据访问层，只做数据库读写，不管理事务
infrastructure  数据库引擎/ORM 模型、LLM 客户端
core       配置、响应体、异常、日志、中间件
```

### 一次对话请求的处理流程

```text
POST /api/v1/chat/sessions/{session_id}/messages
        │
        ▼
X-Request-Id 中间件 → 统一异常处理 → Chat API
        │
        ▼
ChatService（单个数据库事务）
  1. SELECT ... FOR UPDATE 锁定会话，校验归属
  2. 读取未归档消息，交给 ContextTrimmer 裁剪
  3. ensure_tool_protocol 修复 tool_calls/tool 配对关系
  4. 组装 messages：静态 System Prompt → 历史摘要 → 历史消息 → 本轮用户输入 → 运行时信息
  5. 调用 LLM；若返回 tool_calls，则执行工具并把 tool 结果追加到上下文，循环直到最终回答
  6. 整轮新增的 user/assistant/tool 消息一次落库，同时写入 LLM 调用日志
        │
        ▼
ApiResponse { code, message, data, request_id? }
```

### 上下文记忆机制

1. **Token 计数**：`TokenCounter` 优先用 `tiktoken` 精确编码；模型名不识别时使用 `o200k_base`；词表不可用时降级估算。
2. **按轮次切分**：以 `user` 消息开启一个新轮次，后续 `assistant` 和 `tool` 归入同一轮次，整轮保留或整轮裁剪。
3. **滚动摘要**：历史 Token 超过 `context.summary_trigger_tokens` 且轮次数超过 `context.keep_recent_turns` 时，将较早轮次交给摘要模型压缩，写入会话 `summary`，并使 `summary_version + 1`、旧消息 `is_archived = true`。
4. **滑动窗口**：在 `context.max_tokens` 预算内扣除静态前缀和摘要占用后，从最新轮次向前装入；一旦超出预算，按 `trim_low_watermark` 一次裁到较低水位，保持前缀稳定。
5. **协议守护**：`ensure_tool_protocol` 会丢弃孤立的 `tool` 消息，并为缺失结果的 `tool_calls` 补齐占位结果，保证发送给模型的消息序列合法。
6. **摘要容错**：摘要调用失败时记录异常并恢复旧轮次，只做滑动窗口裁剪。

### Prompt 缓存布局

请求消息顺序固定为：

1. 静态 `SYSTEM_PROMPT`（模块级常量，不含时间、用户名等动态信息）
2. 工具 Schema（按名称排序，顺序稳定）
3. 会话摘要
4. 追加式历史消息
5. 本轮用户输入
6. 动态运行时信息（当前时间，放在最后）

> 当前静态 Prompt 较短，启动时如果 Token 数低于 `agent.cache_prefix_min_tokens` 会打印 Prompt Caching 无法生效的告警，这是预期行为；生产环境可补充 FAQ、话术规范等内容扩充静态前缀。

### Agent 工具

| 工具名 | 参数 | 说明 |
| --- | --- | --- |
| `query_logistics` | `order_no: string` | 根据订单号查询物流公司和运单号 |
| `query_order_status` | `order_no: string` | 根据订单号查询订单状态、总金额、创建时间 |

工具执行约束：

- 只允许查询 `user_id = 当前请求用户` 的订单，防止越权查询。
- 工具入参是模型生成的 JSON 字符串，解析失败会转换为错误结果返回给模型。
- 工具输出超过 `context.tool_output_max_chars` 会被截断并包装为带 `truncated` 标记的合法 JSON。
- 单条用户消息最多执行 `agent.max_tool_rounds` 轮工具调用，超限返回错误码 `50001`。

## 项目结构

```text
mall-agent/
├── pyproject.toml                 # 项目元数据、依赖、ruff/pytest 配置
├── uv.lock                        # uv 锁文件
├── .python-version                # Python 3.12
├── .gitignore
├── .env.example                   # 环境变量模板（当前为空占位）
├── alembic.ini                    # Alembic 配置（当前为空占位）
├── docker-compose.yml             # 本地 PostgreSQL（当前为空占位）
├── scripts/
│   └── seed_orders.sql            # 开发种子数据（当前为空占位）
├── docs/postman/
│   └── mall-agent.postman_collection.json  # Postman 集合（当前为空占位）
├── src/mall_agent/
│   ├── __init__.py
│   ├── main.py                    # create_app() + app 对象
│   ├── core/
│   │   ├── config.py              # 分层配置模型与校验
│   │   ├── logging.py             # 日志 + request_id 上下文
│   │   ├── exceptions.py          # 错误码 + AppError
│   │   ├── responses.py           # 统一响应体 ApiResponse
│   │   ├── exception_handlers.py  # 全局异常处理
│   │   └── middleware.py          # X-Request-Id 中间件
│   ├── infrastructure/
│   │   ├── db/
│   │   │   ├── base.py            # Base、命名约定、TimestampMixin
│   │   │   ├── models.py          # 4 张表的 ORM 模型
│   │   │   └── session.py         # 异步引擎、SessionFactory、get_db_session
│   │   └── llm/
│   │       └── client.py          # LLM 客户端与用量/缓存解析
│   ├── memory/
│   │   ├── token_counter.py       # tiktoken 计数与降级估算
│   │   ├── message_protocol.py    # ORM→OpenAI 消息转换 + 工具协议守护
│   │   └── context_trimmer.py     # 滚动摘要 + 滑动窗口
│   ├── repositories/
│   │   ├── chat_repository.py     # 会话/消息/LLM 日志读写
│   │   └── order_repository.py    # 订单查询
│   ├── agent/
│   │   ├── prompts.py             # 静态提示词、摘要提示词、运行时动态块
│   │   └── tools.py               # 工具 Schema + 执行器
│   ├── services/
│   │   └── chat_service.py        # 会话与 Agent 循环编排
│   ├── schemas/
│   │   └── chat.py                # 请求/响应 DTO
│   └── api/
│       ├── deps.py                # 依赖注入装配
│       └── v1/
│           ├── router.py
│           └── chat.py
└── tests/                         # 测试占位文件，待补充用例
    ├── conftest.py
    ├── unit/
    │   ├── test_config.py
    │   ├── test_message_protocol.py
    │   └── test_context_trimmer.py
    └── integration/
        └── test_chat_api.py
```

### 数据表

| 表名 | 说明 |
| --- | --- |
| `t_chat_session` | 会话：用户 ID、渠道、标题、滚动摘要、摘要版本、状态 |
| `t_chat_message` | 消息：角色、内容、`tool_calls`、`tool_call_id`、Token 数、是否归档 |
| `t_llm_call_log` | LLM 调用日志：模型、用途、Token 用量、缓存 Token、耗时 |
| `t_order` | 订单：订单号、用户 ID、状态、金额、物流公司、运单号 |

## 快速开始

### 环境要求

- Python 3.12+
- [uv](https://docs.astral.sh/uv/)
- PostgreSQL（用于实际会话与订单查询）
- 一个 OpenAI 兼容协议的 LLM API Key

### 1. 安装依赖

```bash
uv sync
```

### 2. 配置环境变量

在项目根目录创建 `.env`。配置采用 `环境变量前缀__字段名` 的嵌套格式，区分大小写不敏感：

```dotenv
# 应用
APP__NAME=mall-agent
APP__DISPLAY_NAME=商城客服订单智能体
APP__ENV=local
APP__LOG_LEVEL=INFO

# 数据库（PostgreSQL）
DB__HOST=localhost
DB__PORT=5432
DB__NAME=mall_agent
DB__USER=mall_agent
DB__PASSWORD=replace-me
DB__SSL_MODE=prefer

# LLM（OpenAI 兼容协议）
LLM__API_KEY=replace-me
LLM__BASE_URL=https://api.openai.com/v1
LLM__CHAT_MODEL=deepseek-flash
LLM__SUMMARY_MODEL=gpt-4o-mini
LLM__TOKENIZER_MODEL=gpt-4o

# 上下文预算
CONTEXT__MAX_TOKENS=6000
CONTEXT__SUMMARY_TRIGGER_TOKENS=4000
CONTEXT__KEEP_RECENT_TURNS=4
CONTEXT__MAX_WINDOW_TURNS=20
CONTEXT__TRIM_LOW_WATERMARK=0.7

# Agent
AGENT__MAX_TOOL_ROUNDS=5
```

> `.env` 中包含密钥，不应提交到 Git；请将上面的模板内容补充到 `.env.example` 后再提交模板文件。

### 3. 准备数据库

数据库需要包含 `t_chat_session`、`t_chat_message`、`t_llm_call_log`、`t_order` 四张表，并按需向 `t_order` 写入测试订单数据（`order_no`、`user_id`、`status`、`total_amount`、`logistics_company`、`tracking_no`）。

当前仓库中的 `docker-compose.yml`、`alembic.ini`、`scripts/seed_orders.sql` 还是空占位文件，`migrations/` 尚未创建。补齐本地 PostgreSQL Compose 与 Alembic 迁移后，可按以下方式初始化：

```bash
docker compose up -d postgres
uv run alembic upgrade head
# 导入种子数据，例如：
# docker compose exec -T postgres psql -U mall_agent -d mall_agent < scripts/seed_orders.sql
```

### 4. 启动服务

```bash
uv run uvicorn mall_agent.main:app --reload --host 127.0.0.1 --port 8000
```

启动后访问：

- Swagger UI：`http://127.0.0.1:8000/docs`
- ReDoc：`http://127.0.0.1:8000/redoc`
- 健康检查：`http://127.0.0.1:8000/healthz`

### 在 PyCharm 中运行

1. 先用 `uv sync` 创建 `.venv`。
2. PyCharm 解释器选择项目根目录下的 `.venv/bin/python`。
3. 新建 Python 运行配置：
   - **Target**：`Module name`，填写 `uvicorn`
   - **Parameters**：

     ```text
     mall_agent.main:app --host 127.0.0.1 --port 8000
     ```

   - **Working directory**：项目根目录
   - **Python interpreter**：`.venv/bin/python`
4. 需要热更新时在普通 Run 配置的 Parameters 末尾追加 `--reload`；Debug 模式下建议不加 `--reload`，避免 reload 子进程影响断点。

## API 说明

基础路径：`http://127.0.0.1:8000`，业务接口统一使用 `/api/v1` 前缀。

### 通用约定

- 当前版本从请求头 `X-User-Id` 读取用户 ID，要求为正整数。该方式假定网关已完成鉴权；生产环境应替换为 JWT 解析。
- 响应统一使用 `ApiResponse` 结构：

```json
{
  "code": 0,
  "message": "success",
  "data": {},
  "request_id": null
}
```

- 每个响应都会返回 `X-Request-Id` 响应头：客户端传入则透传，否则由服务生成。
- 错误响应同样使用 `code` / `message`，业务异常、参数校验和未处理异常的响应体中会携带 `request_id`。

### 接口列表

| 方法 | 路径 | 请求头 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/healthz` | 无 | 健康检查 |
| `POST` | `/api/v1/chat/sessions` | `X-User-Id` | 创建会话，成功返回 HTTP 201 |
| `POST` | `/api/v1/chat/sessions/{session_id}/messages` | `X-User-Id` | 发送一条用户消息并获取 Agent 回复 |
| `GET` | `/api/v1/chat/sessions/{session_id}` | `X-User-Id` | 查看会话摘要与最近活跃消息 |

### 创建会话

```bash
curl -X POST 'http://127.0.0.1:8000/api/v1/chat/sessions' \
  -H 'Content-Type: application/json' \
  -H 'X-User-Id: 1001' \
  -d '{"title": "订单咨询"}'
```

响应 `data`：

```json
{
  "session_id": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
}
```

### 发送消息

请求体字段：

- `message`：必填，去除首尾空白后长度 1 ~ 2000。

```bash
curl -X POST 'http://127.0.0.1:8000/api/v1/chat/sessions/{session_id}/messages' \
  -H 'Content-Type: application/json' \
  -H 'X-User-Id: 1001' \
  -d '{"message": "帮我查一下订单 NO202612010001 到哪了？"}'
```

响应 `data`：

```json
{
  "session_id": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
  "reply": "您的订单 NO202612010001 由顺丰速运承运，运单号 SF1234567890。",
  "memory": {
    "summarized": false,
    "dropped_turns": 0,
    "context_tokens_est": 812,
    "cached_tokens": 0
  }
}
```

`memory` 字段：

| 字段 | 说明 |
| --- | --- |
| `summarized` | 本次请求是否触发了滚动摘要 |
| `dropped_turns` | 本次被滑动窗口丢弃的轮次数 |
| `context_tokens_est` | 本次发送给模型的上下文估算 Token 数 |
| `cached_tokens` | 本次 Agent 循环累计命中的缓存输入 Token |

### 查看会话

```bash
curl 'http://127.0.0.1:8000/api/v1/chat/sessions/{session_id}' \
  -H 'X-User-Id: 1001'
```

响应 `data`：

```json
{
  "session_id": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
  "summary": null,
  "summary_version": 0,
  "active_messages": 2,
  "active_tokens_est": 120,
  "recent_messages": []
}
```

会话不存在或不属于当前用户时统一返回 HTTP 404，错误码 `40401`，不暴露会话是否存在。

### 错误码

| 错误码 | HTTP 状态码 | 说明 |
| --- | --- | --- |
| `40001` | 400 / 422 | 参数错误或参数校验失败 |
| `40401` | 404 | 会话不存在或不属于当前用户 |
| `50000` | 500 | 未知内部错误 |
| `50001` | 500 | 工具调用回合超限 |
| `50301` | 503 | 大模型服务不可用 |
| `50201` / `50202` / `50203` / `50204` | 502 / 504 等 | 上游大模型请求异常、超时或鉴权异常（SDK 异常兜底） |

## 配置项说明

`.env` 使用 `__` 表示嵌套层级。主要配置如下：

### 应用 `APP__*`

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP__NAME` | `mall-agent` | 应用名，同时作为 PostgreSQL `application_name` |
| `APP__DISPLAY_NAME` | `商城客服订单智能体` | FastAPI 文档标题 |
| `APP__VERSION` | `0.1.0` | 应用版本 |
| `APP__ENV` | `local` | 运行环境：`local` / `test` / `dev` / `prod` |
| `APP__LOG_LEVEL` | `INFO` | 日志级别 |

### 数据库 `DB__*`

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DB__HOST` | `localhost` | PostgreSQL 主机 |
| `DB__PORT` | `5432` | 端口 |
| `DB__NAME` | `mall_agent` | 数据库名 |
| `DB__USER` | `mall_agent` | 数据库用户 |
| `DB__PASSWORD` | 无（必填） | 数据库密码 |
| `DB__SSL_MODE` | `prefer` | `disable` / `prefer` / `require` / `verify-ca` / `verify-full` |
| `DB__POOL_SIZE` | `10` | 常驻连接池大小 |
| `DB__MAX_OVERFLOW` | `20` | 峰值溢出连接数 |
| `DB__POOL_TIMEOUT_SECONDS` | `30` | 获取连接超时时间 |
| `DB__POOL_RECYCLE_SECONDS` | `1800` | 连接回收时间 |
| `DB__STATEMENT_TIMEOUT_MS` | `5000` | 单条 SQL 超时时间 |
| `DB__ECHO_SQL` | `false` | 是否打印 SQL，`prod` 环境禁止开启 |

### 大模型 `LLM__*`

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LLM__API_KEY` | 无（必填） | OpenAI 兼容接口的 API Key |
| `LLM__BASE_URL` | 未设置 | 兼容接口地址，留空使用 SDK 默认地址 |
| `LLM__CHAT_MODEL` | `deepseek-flash` | 主模型：回答与工具调用 |
| `LLM__SUMMARY_MODEL` | `gpt-4o-mini` | 摘要模型：上下文压缩 |
| `LLM__TOKENIZER_MODEL` | `gpt-4o` | 只用于选择 tiktoken 编码，不发请求 |
| `LLM__TIMEOUT_SECONDS` | `60` | 请求超时时间 |
| `LLM__MAX_RETRIES` | `2` | SDK 网络错误 / 429 / 5xx 重试次数 |
| `LLM__CHAT_TEMPERATURE` | `0.2` | 对话温度 |
| `LLM__SUMMARY_TEMPERATURE` | `0.0` | 摘要温度 |
| `LLM__PROMPT_CACHE_KEY` | `mall-agent-chat-v1` | Prompt 缓存路由键，留空则不发送 |

### 上下文与 Agent `CONTEXT__*` / `AGENT__*`

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `CONTEXT__MAX_TOKENS` | `6000` | 上下文硬上限 |
| `CONTEXT__SUMMARY_TRIGGER_TOKENS` | `4000` | 历史超过此值触发滚动摘要，必须小于 `MAX_TOKENS` |
| `CONTEXT__KEEP_RECENT_TURNS` | `4` | 摘要后保留原文的最近轮数 |
| `CONTEXT__MAX_WINDOW_TURNS` | `20` | 滑动窗口最多保留轮数 |
| `CONTEXT__TRIM_LOW_WATERMARK` | `0.7` | 超预算时裁剪到的水位比例 |
| `CONTEXT__TOOL_OUTPUT_MAX_CHARS` | `2000` | 工具输出截断长度 |
| `AGENT__MAX_TOOL_ROUNDS` | `5` | 单条消息最大工具调用回合数 |
| `AGENT__CACHE_PREFIX_MIN_TOKENS` | `1024` | 静态前缀缓存最小 Token 数，低于时启动告警 |

### 安全 `SECURITY__*`

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `SECURITY__CORS_ORIGINS` | `[]` | CORS 允许的来源列表，例如 `["http://localhost:3000"]` |

## 测试与代码质量

依赖组 `dev` 已配置 pytest、pytest-asyncio、httpx、ruff、mypy：

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src
```

> 当前 `tests/` 下的测试文件仍是空占位，补充测试用例后上述测试命令才会实际执行校验。

## 当前状态与后续待办

已完成：

- FastAPI 应用工厂、路由与健康检查。
- 会话创建、发送消息、会话详情三个接口。
- Agent 工具调用循环与两个订单/物流查询工具。
- 滚动摘要 + 滑动窗口上下文管理、Token 计数、工具协议守护。
- PostgreSQL ORM 模型、异步 Session、Repository、LLM 调用日志。
- 统一响应、错误码、全局异常处理、请求 ID 中间件和日志格式化。

待完善：

- `.env.example` 环境变量模板内容。
- `docker-compose.yml` 本地 PostgreSQL 服务定义。
- `alembic.ini` 与 `migrations/` 迁移脚本。
- `scripts/seed_orders.sql` 开发种子数据。
- `docs/postman/mall-agent.postman_collection.json` 接口集合。
- `tests/` 单元测试与集成测试用例。
- 生产级鉴权（当前 `X-User-Id` 仅适用于网关已鉴权的内网场景）。
