# Day 2：生产级检索 —— 混合检索（Hybrid Search）+ Rerank 精排

> 面向：Java 后端转 Agent 开发
> 场景：mall-agent 商城智能客服（退款、物流、优惠券、错误码、商品型号、商家 SDK）
> 前置：Day 1 已完成「Markdown 父子块切分 → bge-m3 向量化 → Qdrant 入库 → 子块召回返回父块（Small-to-Big）」

---

## 0. 今天学完你能回答的问题

1. 为什么纯向量检索上线后一定会被用户投诉“答非所问”？
2. BM25 为什么能精确命中 `ERR_4002`，而 Embedding 不行？
3. 两路召回的分数量纲不同，怎么合并？为什么 RRF 不看分数只看名次？
4. Rerank 和 Embedding 都是模型，凭什么 Rerank 更准？为什么不能直接用 Rerank 做检索？
5. 怎么用数据证明“我的检索优化确实有效”？

---

## 1. 为什么纯向量检索在生产环境一定会翻车

### 1.1 根本原因：Embedding 是“有损压缩”

Embedding 模型把一段文字压成一个 1024 维向量，它学到的是**语义相似**：

- “钱什么时候回到我卡上” ≈ “退款到账时间” ✅（这就是向量检索的强项）
- “ERR_4002” ≈ “ERR_4003” ≈ “ERR_4001” ❓（在向量空间里几乎是同一个点）

原因有三点：

| 原因 | 说明 |
| --- | --- |
| 分词粒度 | `ERR_4002` 会被 tokenizer 切成 `ERR`、`_`、`400`、`2` 这样的子词，单个子词没有业务含义 |
| 训练目标 | 对比学习优化的是“意思相近的句子靠近”，模型从未被要求区分 4002 和 4003 |
| 信息稀释 | 一个 600 字的块被压成一个向量，块里一个错误码只占很小比例，会被其余正文“淹没” |

### 1.2 电商客服里的典型翻车场景

| 类型 | 用户提问 | 向量检索容易返回 | 后果 |
| --- | --- | --- | --- |
| 错误码 | 支付提示 ERR_4002 | ERR_4003 余额不足 | 让风控拦截的用户“换张卡”，越试越被拦 |
| 版本号 | 升级 v2.3.1 后睡眠数据丢了 | v2.4.0 新功能介绍 | 答非所问 |
| 产品型号 | W3 Pro 能用 W3 的充电座吗 | W3 Pro Max 说明 | 配件买错，引发退货 |
| SKU 编码 | SKU-W3PM-49-TI 支持 eSIM 吗 | 别的型号 | 售前答错，引发客诉 |
| 类名 / 方法名 | RefundClient#applyRefund 部分退款变整单 | 面向用户的“部分退款规则” | 商家技术支持完全答偏 |
| 订单号 / 单号 | NO202612010001 | 任意订单相关文档 | 应该走工具查询，而不是知识库 |

### 1.3 我们项目中的真实输出

在 mall-agent 的语料上实测，查询 `RefundClient#applyRefund 部分退款变成了整单退款`：

```text
=== ① 纯向量 Dense ===
#1 退款规则说明 > 部分退款与优惠分摊        ← 语义相近，但这是面向 C 端用户的规则
#2 退款规则说明 > 退款失败或退回
#3 退款规则说明 > 重复支付处理              ← 正确答案（SDK 章节）在 Top-5 内都没有出现

=== ② 纯关键词 BM25 ===
#1 数码商品型号与固件 FAQ > 商家开放平台 SDK 常见问题   ← 正确！
```

向量模型被“部分退款”“整单退款”这类高频语义词带偏了，完全忽略了 `RefundClient#applyRefund` 这个真正的关键信息。

> **结论：** 向量检索负责“懂意思”，关键词检索负责“认字”。生产环境两者缺一不可。

---

## 2. 生产级检索的黄金三步（总览）

```mermaid
flowchart TD
    Q["用户问题"] --> F["① Metadata 预过滤<br/>tenant / module / doc_type / updated_at"]
    F --> D["② a. Dense 向量召回 Top-20<br/>(bge-m3, 语义)"]
    F --> S["② b. BM25 关键词召回 Top-20<br/>(倒排索引, 精确)"]
    D --> R["RRF 倒数排名融合<br/>候选 Top-20"]
    S --> R
    R --> X["③ Cross-Encoder Rerank<br/>(bge-reranker-v2-m3) 逐对打分"]
    X --> P["父块去重 + 阈值过滤"]
    P --> L["Top-3~5 父块 → LLM"]
```

### 和 Java / 电商搜索的类比

| Agent 检索概念 | Java / 电商世界的对应物 |
| --- | --- |
| Metadata 预过滤 | SQL `WHERE tenant_id=? AND module=?`，ES 的 `bool.filter` |
| BM25 | Lucene `BM25Similarity`，ES 默认打分 |
| 倒排索引 | `Map<String term, List<Long docId>>` |
| Dense 向量召回 | 推荐系统的 “向量召回 / i2i 召回” |
| RRF 融合 | 多路召回结果合并（搜索推荐的“多路召回 merge”） |
| Rerank 精排 | 推荐系统的“精排模型”（召回 → 粗排 → 精排 漏斗） |
| 分词器 + 保护规则 | ES 自定义 Analyzer：`ik_max_word` + `pattern_capture` + 停用词 |

如果你做过电商搜索或推荐，今天学的其实就是 **“多路召回 + 精排”**，只是最后的消费者从“用户”变成了“LLM”。

---

## 3. 第一步：Metadata 预过滤

### 3.1 为什么要“预”过滤，而不是检索完再过滤？

| 方式 | 做法 | 问题 |
| --- | --- | --- |
| 后过滤 | 先取 Top-20，再在应用层剔除不符合条件的 | 20 条可能全是别的租户 / 模块的，过滤完只剩 0 条 |
| **预过滤** | 把条件下推给向量库，在满足条件的子集里检索 Top-20 | 结果数量稳定，且天然保证数据隔离 |

Qdrant、Milvus、ES 都支持在 HNSW 搜索过程中带过滤条件（filterable HNSW），**前提是过滤字段建了 payload 索引**。没有索引就会退化成全量扫描，相当于 MySQL 没加索引的 `WHERE`。

### 3.2 电商知识库的元数据设计

| 字段 | 类型 | 示例 | 用途 |
| --- | --- | --- | --- |
| `tenant_id` | keyword | `8888` | **多租户隔离，必须过滤，属于安全红线** |
| `module` | keyword | `payment` / `order` / `after_sale` / `promotion` / `product` | 按业务域缩小范围 |
| `doc_type` | keyword | `policy` / `faq` / `error_code` / `sdk` | 区分 C 端规则和商家技术文档 |
| `updated_at` | datetime | `2026-12-01T00:00:00Z` | 只检索最新版规则，过滤掉过期活动 |
| `shop_id` | keyword | `S1001` | 店铺级规则（店铺自定义退换政策） |
| `category` | keyword | `digital` / `fresh` | 生鲜、数码的售后规则差异很大 |
| `status` | keyword | `online` / `draft` | 草稿不能被检索到 |

元数据在文档头部用 front matter 声明，入库时写入 payload：

```markdown
---
module: payment
doc_type: error_code
---
# 交易错误码手册
```

### 3.3 过滤条件从哪里来？

| 来源 | 字段 | 说明 |
| --- | --- | --- |
| 登录态 / 网关 | `tenant_id`、`shop_id` | **只能从服务端可信上下文取，绝不能让 LLM 填** |
| 意图识别 / 路由 | `module` | 可以用规则（命中 `ERR_` → payment），也可以让 LLM 在工具参数里选 |
| 业务常量 | `status=online`、`updated_at` | 服务端固定拼接 |

### 3.4 预过滤的坑

- **过度过滤导致零召回**：LLM 把“优惠券退款”判断成 `promotion`，但答案在 `after_sale`。解决办法是零结果时自动放宽过滤（去掉 module，只保留 tenant）再检索一次。
- **忘记给字段建索引**：上线后数据一多，延迟立刻飙升。
- **`tenant_id` 由 LLM 填写**：属于越权漏洞，提示词注入就能读到其他商家的数据。

### 3.5 实测效果

同一个问题“被扣了两次钱”：

```text
不过滤          → 退款规则>重复支付处理 | 支付与发票>重复支付是否会退款 | 错误码>ERR_4005
module=after_sale → 退款规则>重复支付处理 | 退款规则>退款失败或退回 | 退款规则>退款到账时间
tenant=9999     → []   （其他租户的知识完全不可见）
```

---

## 4. 第二步：双路召回（Hybrid Search）+ RRF

### 4.1 BM25：关键词检索的工业标准

BM25 是 Lucene / Elasticsearch 的默认打分算法：

$$
\text{score}(q,d)=\sum_{t\in q}\text{IDF}(t)\cdot\frac{tf(t,d)\cdot(k_1+1)}{tf(t,d)+k_1\cdot\left(1-b+b\cdot\frac{|d|}{avgdl}\right)}
$$

$$
\text{IDF}(t)=\ln\left(1+\frac{N-df(t)+0.5}{df(t)+0.5}\right)
$$

三个直觉就够用了：

| 组成部分 | 直觉 | 电商例子 |
| --- | --- | --- |
| **IDF（逆文档频率）** | 越稀有的词越重要 | “退款”出现在几十个块里，IDF 低；`ERR_4002` 只出现在 1 个块里，IDF 极高。**这就是 BM25 能精确命中错误码的根本原因** |
| **TF 饱和（k1≈1.2）** | 词出现越多越相关，但有上限 | 一个块里“退款”出现 10 次不会比出现 3 次相关 3 倍 |
| **长度归一化（b≈0.75）** | 长文档天然词多，要适当惩罚 | 防止“大而全”的长块霸榜 |

BM25 的弱点也很明显：**完全不懂同义词**。“钱什么时候回到我卡上”和“退款到账时间”没有一个词重合，BM25 召回为 0。所以它只能做“另一路”，不能取代向量。

### 4.2 中文场景的头号坑：分词器

BM25 效果的上限由分词器决定。jieba 默认分词会把专有 token 切碎：

| 原文 | jieba 默认 | 正确做法 |
| --- | --- | --- |
| `ERR_4002` | `ERR` / `_` / `4002` | `err_4002` + `4002` |
| `v2.3.1` | `v2` / `.` / `3` / `.` / `1` | `2.3.1`（去掉 v 前缀统一格式） |
| `SKU-W3P-46-BLK` | 切成多段 | `sku-w3p-46-blk` 整体保留 |
| `RefundClient#applyRefund` | 切成多段 | 整体 + `refundclient` + `applyrefund` |

切碎之后，`4002` 这个碎片可能在价格、订单号里也出现，BM25 的 IDF 优势就没了。

**生产分词器 = 专有 token 保护（正则）+ 中文分词（搜索引擎模式）+ 停用词 + 小写归一化**，等价于 ES 的自定义 Analyzer。

我们项目中的实际效果：

```text
支付时提示 ERR_4002 怎么办           => ['支付', 'err_4002', '4002']
W3 Pro 升级 v2.3.1 后睡眠数据没了     => ['w3', 'pro', '升级', '2.3.1', '睡眠', '数据']
RefundClient#applyRefund 部分退款...  => ['refundclient#applyrefund', 'refundclient', 'applyrefund', '部分', '退款', ...]
SKU-W3PM-49-TI 支持 eSIM 吗          => ['sku-w3pm-49-ti', '支持', 'esim']
```

几条经验：

- 专有 token 同时保留“整体”和“子片段”：用户可能只输入 `4002`，也可能输入 `ERR_4002`。
- 停用词表要按业务定制：“怎么办”“提示”“报错”这类客服高频口语词要加进去。
- **入库和查询必须使用同一个分词器**；分词器一改，必须全量重刷索引（给 pipeline 加版本号）。
- 品牌词、商品名（极光、星耀）加入 jieba 用户词典，避免被拆开。

### 4.3 BM25 放在哪里？技术选型

| 方案 | 适用场景 | 优点 | 缺点 |
| --- | --- | --- | --- |
| 内存 BM25（`rank_bm25` 或手写） | 学习、离线评测、<10 万块 | 简单透明 | 多副本不一致，重启要重建 |
| Elasticsearch / OpenSearch | 已有 ES 集群的 Java 团队 | 分词生态成熟（IK），运维熟悉 | 需要维护两套存储，并做一致性同步 |
| **Qdrant 稀疏向量 + IDF Modifier** | 本项目方案 | 一份数据、一次查询，服务端融合 | 分词在应用侧完成 |
| Milvus 2.5+ BM25 Function | 使用 Milvus 的团队 | 服务端内置分词 | 中文分词要额外配置 |
| PostgreSQL（pg_search / zhparser + pgvector） | 数据量小、想少引入组件 | 一库搞定 | 性能上限较低 |

#### Qdrant 稀疏向量怎么表示 BM25？

把 BM25 公式拆成三部分：

1. **文档侧**（入库时计算）：每个词的 `TF 饱和 × 长度归一化` 权重，存成稀疏向量 `{词ID: 权重}`。
2. **服务端**：collection 开启 `Modifier.IDF`，由 Qdrant 根据全量文档实时计算 IDF。增量入库不需要重算。
3. **查询侧**：每个查询词权重为 1。

三者相乘再求和，就等于 BM25 公式。这也是 Qdrant 官方和 fastembed 的做法。

几个细节：

- 词 ID 用稳定哈希（例如 blake2b 取 4 字节），**不能用 Python 内置的 `hash()`**，因为它每次进程启动都会变。
- `avgdl`（平均文档长度）在增量入库时无法实时获取，取经验常量即可（本项目实测子块平均约 65 个词项）。
- 一个 point 同时存两个命名向量：`dense`（1024 维）和 `bm25`（稀疏），共享同一份 payload。
- schema 变更时**新建 v2 collection**，不要原地改 v1。生产中的标准流程是“新建 → 重刷 → 切别名”，类比数据库的蓝绿迁移。

### 4.4 RRF：只看名次的融合算法

#### 为什么不能直接把分数加权相加？

| 问题 | 说明 |
| --- | --- |
| 量纲不同 | BM25 分数范围 0 ~ 几十（没有上界），余弦相似度在 0 ~ 1 |
| 分布不稳定 | 每个 query 的分数分布都不同，min-max 归一化在 Top-20 这种小样本上抖动很大 |
| 调参困难 | `0.7*dense + 0.3*bm25` 里的权重换一批问题就失效了 |

#### RRF 公式

$$
\text{RRF}(d)=\sum_{r\in\text{召回路}}\frac{w_r}{k+\text{rank}_r(d)}
$$

- `rank` 从 1 开始；某一路没召回 d，这一路就不贡献分数。
- `k` 默认取 60（来自 Cormack 等人 2009 年的论文）。k 越大，头部名次的优势越被抹平。
- `w` 是每一路的权重，默认都是 1。

#### 核心代码（真的只有 10 行）

```python
from collections import defaultdict

def rrf_fuse(rankings, k=60, weights=None):
    weights = weights or [1.0] * len(rankings)
    scores = defaultdict(float)
    for w, ranking in zip(weights, rankings):
        for rank, doc_id in enumerate(ranking, start=1):
            scores[doc_id] += w / (k + rank)
    return sorted(scores.items(), key=lambda x: x[1], reverse=True)
```

Java 等价写法（方便你对照理解）：

```java
Map<String, Double> scores = new HashMap<>();
for (int r = 0; r < rankings.size(); r++) {
    List<String> list = rankings.get(r);
    for (int i = 0; i < list.size(); i++) {
        scores.merge(list.get(i), weights[r] / (k + i + 1), Double::sum);
    }
}
// 再按 value 降序排序
```

#### 手算一遍

用户问“RefundClient#applyRefund 部分退款变成了整单退款”，k=60：

| 文档 | Dense 名次 | BM25 名次 | RRF 分数 |
| --- | --- | --- | --- |
| 部分退款与优惠分摊 | 1 | 2 | 1/61 + 1/62 = **0.0325** |
| 退款失败或退回 | 2 | 7 | 1/62 + 1/67 = 0.0311 |
| SDK 常见问题（正确答案） | 9 | 1 | 1/69 + 1/61 = 0.0309 |

可以看到，**两路都排得比较靠前的文档得分最高**。正确答案从纯向量的“Top-5 之外”被拉回到了第 3 名，进入了候选集，但还没到第 1 名。最后一步要靠 Rerank 完成。

#### 客户端 RRF vs 服务端 RRF

| 方式 | 做法 | 适用 |
| --- | --- | --- |
| 客户端 RRF | 分别发两次查询，在应用层用上面 10 行代码融合 | 学习、需要自定义权重、需要记录每路名次做调试 |
| 服务端 RRF | Qdrant Query API：`prefetch=[dense, bm25]` + `FusionQuery(RRF)`，一次请求完成 | 生产推荐，少一次网络往返 |

实测两种方式结果完全一致。

---

## 5. 第三步：Rerank 精排（Cross-Encoder）

### 5.1 Bi-Encoder vs Cross-Encoder

```mermaid
flowchart LR
    subgraph BI["Bi-Encoder (Embedding 召回)"]
        Q1["query"] --> E1["Encoder"] --> V1["向量 q"]
        D1["doc"] --> E2["Encoder"] --> V2["向量 d"]
        V1 --> C1["cosine(q, d)"]
        V2 --> C1
    end
    subgraph CROSS["Cross-Encoder (Rerank 精排)"]
        P["[CLS] query [SEP] doc"] --> E3["Transformer 全交互"] --> S["相关性分数 0~1"]
    end
```

| 维度 | Bi-Encoder（Embedding） | Cross-Encoder（Reranker） |
| --- | --- | --- |
| 编码方式 | query 和 doc 分别编码 | query 和 doc 拼在一起编码 |
| 词间交互 | 没有交互，只比较最终向量 | 每个词都能和对方的每个词做注意力 |
| 能否预计算 | doc 向量可以离线算好 | 必须在线逐对计算 |
| 速度 | 百万级文档毫秒级返回 | 每个候选都要跑一次模型 |
| 精度 | 中 | 高 |
| 定位 | **召回**（海选） | **精排**（决赛） |

一句话：**Embedding 是“看简历筛人”，Rerank 是“一对一面试”。** 面试很准但很贵，所以只面试海选出来的前 20 名。

### 5.2 Rerank 模型选型

| 模型 / 服务 | 部署方式 | 特点 |
| --- | --- | --- |
| `BAAI/bge-reranker-v2-m3` | 本地 / 自建 GPU | 开源，中英文效果好，最大 8192 token，本项目使用 |
| `BAAI/bge-reranker-base / large` | 本地 | 更小更快，中文效果不错 |
| Jina `jina-reranker-v2-base-multilingual` | API / 本地 | 多语言，有免费额度 |
| Cohere `rerank-v3.5` | API | 英文强，海外业务 |
| 硅基流动 SiliconFlow | 国内 API | 托管 bge-reranker 等开源模型，按量计费，延迟低 |
| 阿里云百炼 `gte-rerank` | 国内 API | 阿里云生态 |

主流 Rerank API 的协议基本一致，换供应商只需要改 URL 和模型名：

```text
POST /v1/rerank
请求: { "model": "...", "query": "...", "documents": ["...", "..."], "top_n": 5 }
响应: { "results": [ { "index": 3, "relevance_score": 0.99 }, ... ] }
```

工程上建议定义一个 `Reranker` 接口，提供本地、HTTP、Noop（透传）三种实现，用配置切换。这和 Java 的 `interface + 多个 @Component + @ConditionalOnProperty` 是同一个思路。

### 5.3 实测：Rerank 如何救回正确答案

```text
=== ③ 混合召回 Dense+BM25 → RRF ===
#1 dense= 1 bm25= 2 rrf=0.0325                | 退款规则说明 > 部分退款与优惠分摊
#2 dense= 2 bm25= 7 rrf=0.0311                | 退款规则说明 > 退款失败或退回
#3 dense= 9 bm25= 1 rrf=0.0309                | 商家开放平台 SDK 常见问题

=== ④ 混合召回 → Rerank 精排（bge-reranker-v2-m3） ===
#1 dense= 9 bm25= 1 rerank=0.993 | 商家开放平台 SDK 常见问题   ← 一跃成为第 1
#2 dense= 1 bm25= 2 rerank=0.079 | 退款规则说明 > 部分退款与优惠分摊
#3 dense= 3 bm25=17 rerank=0.026 | 退款规则说明 > 重复支付处理
```

注意分数的分化：正确答案 0.993，其余都低于 0.1。Cross-Encoder 读懂了“这是商家在问 SDK 方法的 bug”，而不是“用户在问部分退款规则”。

### 5.4 Rerank 的工程细节

| 要点 | 做法 | 原因 |
| --- | --- | --- |
| 精排输入用**子块** | 子块 ≤600 字符，喂给 Cross-Encoder | 文本短而聚焦，速度快、精度高，不会超过 max_length |
| 喂给 LLM 用**父块** | 精排完再取对应父块 | 延续 Day 1 的 Small-to-Big 策略，给 LLM 完整上下文 |
| **父块去重** | 同一父块下多个子块命中时只保留最高分的 | 避免 LLM 上下文中出现重复内容、浪费 token |
| **分数阈值** | 例如 rerank 分数低于 0.3 直接丢弃 | 全部低于阈值时让 Agent 回答“暂未找到相关规定，为您转人工”，**这是防幻觉的关键** |
| **降级** | Rerank 超时或报错时退回 RRF 排序，并打标记 | 精排是锦上添花，挂了不能拖垮主链路 |
| **单例 + 预热** | 模型在应用启动时加载一次 | 加载需要几秒，绝对不能每次请求都新建 |
| 候选数量 | 召回 20 个，精排后取 3~5 个 | 候选太少会漏召回，太多则精排慢 |

### 5.5 延迟预算（实测，MacBook CPU）

```text
recall(两路召回 + RRF): 327 ms
rerank(20 个候选, 本地 CPU): 2885 ms   ← 瓶颈
total: 3212 ms
```

本地 CPU 跑 568M 参数的 Cross-Encoder 只适合开发调试。生产环境的优化方向：

1. 使用 GPU 部署（TEI / Xinference / vLLM），20 个候选通常在几十毫秒内完成。
2. 直接调用托管 API（硅基流动、Jina 等），延迟通常为 100~300ms。
3. 换更小的模型（bge-reranker-base），或缩短 `max_length`，或把候选数减少到 10~15 个。
4. 在 async 服务中用 `asyncio.to_thread` 包装同步推理，避免阻塞事件循环。

---

## 6. 用数据说话：四种方案实测对比

### 6.1 评测方法

**“没有评测的优化都是玄学。”** 这相当于检索链路的 JUnit 回归测试：每次改分词器、调整 k、更换模型，都要跑一遍，看指标涨还是跌。

评测集包含 19 个标注问题：

- **exact（11 个）**：错误码、版本号、SKU、类名方法名等精确匹配类问题
- **semantic（8 个）**：“快递好几天都不动了”“两张券能一起用吗”等口语化问题

每个问题标注可接受的 `(文档, 章节关键字)`，命中任意一个即算正确。

| 指标 | 含义 | 为什么重要 |
| --- | --- | --- |
| Hit@1 | 第 1 条就命中的比例 | 直接决定 LLM 回答的质量 |
| Hit@3 | 前 3 条内命中的比例 | 我们给 LLM 喂 Top-3~5 |
| MRR | 正确答案名次倒数的平均值 | 综合衡量“排得有多靠前” |

### 6.2 实测结果

| 方案 | exact Hit@1 | semantic Hit@1 | 全部 Hit@1 | 全部 Hit@3 | 全部 MRR |
| --- | --- | --- | --- | --- | --- |
| ① 纯向量 Dense | 0.64 | 0.88 | 0.74 | 0.95 | 0.842 |
| ② 纯关键词 BM25 | **1.00** | 0.25 | 0.68 | 0.79 | 0.737 |
| ③ 混合召回 RRF | 0.82 | 0.62 | 0.74 | 0.89 | 0.833 |
| ④ 混合召回 + Rerank | **1.00** | **0.88** | **0.95** | **1.00** | **0.974** |

### 6.3 结果解读（这是今天最重要的一节）

1. **向量和 BM25 能力互补，各有盲区。** 向量在 exact 类问题上 Hit@1 只有 0.64，BM25 在 semantic 类问题上只有 0.25。
2. **只做 RRF，第 1 名的准确率并没有提升**（MRR 0.833，略低于纯向量的 0.842）。原因是 BM25 在口语问题上会召回噪音，RRF 把噪音也融合了进来。比如“快递好几天都不动了”，纯向量排第 1，混合后掉到第 4。
3. **RRF 的价值在于提高召回的覆盖面，而不是排序精度。** 它保证正确答案进入 Top-20 候选池（例如 SDK 问题从“Top-5 之外”回到了第 3），而最终排序交给 Rerank。
4. **混合召回 + Rerank 才是完整的方案**：MRR 从 0.842 提升到 0.974，Hit@3 达到 100%。

> **面试金句：** “Hybrid 解决召回率，Rerank 解决精确率。只做 Hybrid 不做 Rerank，效果可能还不如纯向量。”

### 6.4 如何建立自己的评测集

1. 从客服历史会话中抽取真实用户问题（至少 50~200 条），覆盖高频问题和长尾问题。
2. 人工标注正确答案对应的文档和章节。
3. 专门收集“难例”：错误码、型号、同义口语表达、易混淆问题。
4. 把评测脚本接入 CI，指标下降时阻止合并。
5. 线上记录“检索结果 + 用户反馈（点踩、转人工）”，持续补充评测集。

---

## 7. 接入 Agent：把检索做成一个工具

检索能力最终要作为工具暴露给 LLM，和 Day 1 之前的订单查询、物流查询工具并列：

```json
{
  "type": "function",
  "function": {
    "name": "search_knowledge_base",
    "description": "检索商城规则、错误码、商品型号、商家 SDK 文档。用户询问政策、报错码、型号差异时调用。不要用于查询具体订单（订单请用 query_order）。",
    "parameters": {
      "type": "object",
      "properties": {
        "query": {"type": "string", "description": "检索语句，保留用户原文中的错误码、型号、版本号"},
        "module": {"type": "string", "enum": ["payment", "order", "after_sale", "promotion", "product"]}
      },
      "required": ["query"]
    }
  }
}
```

关键设计点：

- **`tenant_id` 不在参数里**，由服务端从登录态注入。
- 在 description 中提醒 LLM“保留错误码、型号原文”，否则 LLM 改写 query 时可能把 `ERR_4002` 改成“支付失败”，BM25 就失效了。
- `module` 是可选参数，用于缩小范围；零结果时服务端自动放宽。
- 返回给 LLM 的上下文带编号和出处，方便在 Prompt 中要求“引用来源，不在资料中的内容不要编造”：

```text
[1] 来源：交易错误码手册 > 支付类错误码（ERR_40xx） > ERR_4002 支付渠道风控拦截
本次支付被微信支付、支付宝或银行的风控系统拦截……

[2] 来源：……
```

- 检索结果为空，或 Rerank 分数都低于阈值时，返回明确的“未找到”，并引导 LLM 转人工，而不是让它自由发挥。

---

## 8. 生产落地清单

| 类别 | 检查项 |
| --- | --- |
| 安全 | `tenant_id` 预过滤必须存在，且只从服务端获取 |
| 索引 | 所有过滤字段都已建立 payload 索引 |
| 一致性 | 入库和查询使用同一个分词器；pipeline 版本号变化时触发全量重刷 |
| 迁移 | schema 变更时新建 collection，通过别名切换，支持回滚 |
| 性能 | Embedding 和 Reranker 都是单例，启动时预热；推理放在线程池中执行 |
| 容错 | Rerank 失败时降级为 RRF 排序；零结果时放宽过滤条件 |
| 防幻觉 | 设置 Rerank 分数阈值，全部低于阈值时拒答或转人工 |
| 可观测 | 记录每个阶段的耗时、每路召回的名次、Rerank 分数、降级标记、零结果率 |
| 评测 | 有标注评测集，接入 CI，跟踪 Hit@k 和 MRR |
| 成本 | 使用 API Rerank 时统计调用量；高频问题的检索结果可以缓存 |

---

## 9. 常见坑与 FAQ

**Q1：bge-m3 本身支持稀疏向量（lexical weights），还需要 BM25 吗？**
bge-m3 的稀疏输出是模型学出来的词权重，对常见词效果好，但对训练中没见过的错误码、SKU 依然可能不敏感，而且受模型分词影响。BM25 + 自定义分词器对专有 token 是确定性的、可解释的。两者可以并存，组成三路召回。

**Q2：RRF 的 k 取多少？两路权重怎么设？**
先用默认值 k=60、权重 1:1，再用评测集调参。如果业务中精确查询占比很高（如商家技术支持），可以把 BM25 权重调到 1.5 左右。**任何调参都必须以评测集指标为准。**

**Q3：召回 Top-K 取多少？**
一般 20~50。太少会漏掉正确答案，Rerank 也救不回来；太多则 Rerank 变慢。看评测集中“正确答案在召回阶段的名次分布”来定。

**Q4：用户输入“4002”，没写“ERR_”，能命中吗？**
能。分词器对 `ERR_4002` 会额外产生子片段 `4002`，入库和查询都是如此，所以可以匹配。

**Q5：订单号要不要放进知识库检索？**
不要。订单号是实时业务数据，应该走 `query_order` 工具查数据库。知识库只存“规则”，不存“数据”。

**Q6：Rerank 分数阈值怎么定？**
在评测集上画出“正确答案的分数分布”和“错误答案的分数分布”，取两者之间的分界点。bge-reranker 经过 sigmoid 后，相关结果通常在 0.5 以上，无关结果在 0.1 以下，但一定要用自己的数据校准。

**Q7：为什么不直接用 LLM 做 Rerank？**
可以（LLM-as-Reranker），效果也好，但延迟和成本比专用 Cross-Encoder 高一到两个数量级。适合低 QPS、高价值的场景。

---

## 10. 面试高频题

1. 纯向量检索有哪些局限？在你的项目里怎么发现、怎么量化的？
2. BM25 公式中 k1、b、IDF 各自的作用是什么？
3. 为什么混合检索用 RRF，而不是分数加权？RRF 的缺点是什么？（提示：丢失了分数中的置信度信息）
4. Bi-Encoder 和 Cross-Encoder 的区别是什么？为什么不能用 Cross-Encoder 直接检索？
5. 预过滤和后过滤的区别？向量数据库是怎么做带过滤条件的 HNSW 检索的？
6. 中文 BM25 要注意什么？错误码、型号这类 token 怎么处理？
7. 你怎么评估检索效果？用了哪些指标？优化前后的数据是多少？
8. Rerank 服务挂了怎么办？延迟太高怎么优化？
9. 多租户场景下，RAG 如何保证数据隔离？

---

## 11. 课后练习

1. **调参实验**：把 RRF 的 k 分别设为 10、60、100，BM25 权重设为 0.5、1、2，跑评测集，记录 MRR 的变化。
2. **补充难例**：往评测集里加 10 个容易混淆的问题（例如“W3 和 W3 Pro 的充电座通用吗”），看哪种方案会出错。
3. **阈值实验**：对 20 个“知识库中没有答案”的问题（例如“你们支持数字人民币吗”）统计 Rerank 最高分，确定一个合理的拒答阈值。
4. **零结果降级**：设计“module 过滤零结果时自动放宽”的逻辑，并说明为什么不能放宽 `tenant_id`。
5. **对比 API Rerank**：注册硅基流动或 Jina，用 HTTP 方式调用 Rerank，对比本地 CPU 的延迟和效果。
6. **思考题**：如果语料扩大到 100 万个块，内存 BM25、ES、Qdrant 稀疏向量三种方案分别会遇到什么问题？

---

## 附录：本项目中的相关文件

> 注：文档中的实测数据来自一版参考实现，该实现已回退，项目中目前不存在这些文件。下表可作为你自己动手实现时的模块划分参考。

| 文件 | 作用 |
| --- | --- |
| `corpus/error-codes.md`、`corpus/product-faq.md` | 新增的错误码、型号、SDK 语料（用于复现向量检索翻车） |
| `corpus/*.md` 头部 front matter | 为已有文档补充 `module` / `doc_type` 元数据 |
| `src/mall_agent/rag/tokenizer.py` | jieba + 专有 token 保护的分词器 |
| `src/mall_agent/rag/bm25.py` | BM25 原理实现 + Qdrant 稀疏向量编码 |
| `src/mall_agent/rag/fusion.py` | 10 行 RRF |
| `src/mall_agent/rag/reranker.py` | Reranker 接口：本地 / HTTP / Noop |
| `src/mall_agent/rag/hybrid_ingest.py` | 写入 `agent_docs_hybrid_v2`（dense + bm25 + 元数据索引） |
| `src/mall_agent/rag/hybrid_search.py` | 预过滤 → 双路召回 → RRF → Rerank → 父块去重 |
| `src/mall_agent/rag/eval_retrieval.py` | 四种方案的 Hit@k / MRR 评测 |
| `tests/unit/test_hybrid_retrieval.py` | 分词、BM25、RRF、front matter 单元测试（12 个用例全部通过） |

复现命令：

```bash
uv run python -m mall_agent.rag.hybrid_ingest --tenant 8888
uv run python -m mall_agent.rag.hybrid_search -q "RefundClient#applyRefund 部分退款变成了整单退款" --mode compare
uv run python -m mall_agent.rag.eval_retrieval --verbose
uv run pytest tests/unit/test_hybrid_retrieval.py
```
