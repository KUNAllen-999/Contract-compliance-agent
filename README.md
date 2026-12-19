# Contract Compliance Agent

> 企业级 AI 合约审阅系统：RAG + 多专家代理 + 法条查询，支援 Streamlit Demo 与 FastAPI + Vue 内部部署。

[![Python](https://img.shields.io/badge/python-3.13%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![Vue](https://img.shields.io/badge/vue-3-42b883?logo=vue.js&logoColor=white)](https://vuejs.org/)

这是一个面向企业法务、采购、内控与内部 AI 专案团队的合约审阅系统。它把「合约风险辨识、法条查询、知识库问答、评测验证」整合成单一入口，让使用者能在几分钟内完成第一轮合约审阅，并保留引用来源与可追溯性。

英文版文件请见 [README.en.md](README.en.md)。

---

## 为什么这个专案值得看

- ⚡ 把合约初审从人工逐条阅读，缩短成「上传文件后直接问答或一键审阅」。
- ⚖️ 不只做摘要，还能结合法条查询与风险条款说明，帮助使用者快速聚焦高风险段落。
- 🔎 回答以 RAG 检索结果为基础，支援引用来源、片段检视与严格模式，降低幻觉风险。
- 🧭 同时提供 `Streamlit` 与 `FastAPI + Vue` 两种介面路径，从 Demo 到内部部署都能落地。
- 📊 内建 Eval 题集与批次验证流程，不只生成答案，也能衡量路由准确率与工具成功率。

## 适用对象

| 对象 | 适合的使用方式 |
|------|----------------|
| 法务 / 合规团队 | 快速找出高风险条款、比对法条，5 分钟内完成合约初审 |
| 内部 AI 团队 | 以现成 RAG + Agent 架构为基础，扩充更多合约类型与工具链 |
| PoC / 竞赛团队 | 展示「可上传文件、可检索、可审阅、可验证」的完整作品 |
| 平台 / IT 团队 | 以 `FastAPI + Vue` 接入内网，部署到 DGX 或其他 Linux 主机 |

---

## 典型使用情境

### 情境 A：采购合约快速审阅

> 采购主管收到厂商寄来的 15 页 IT 服务采购合约。

1. 上传合约（PDF / DOCX），系统自动向量化
2. 输入「请审阅这份合约的高风险条款」
3. 系统在 **20–40 秒** 内回传：
   - 结构化风险卡片（违约责任、服务水准、保密义务…）
   - 每张卡附 **风险等级（高/中/低）**、**法条依据**（连结司法院）、**修改建议**
4. 对照右侧文件预览，直接点卡片跳到原文条款

**效益：** 人工逐页阅读通常需要 60–90 分钟，AI 辅助初审缩短至 5 分钟，法务人员聚焦于高风险条款深度判断。

### 情境 B：法条查询 + 合约交叉比对

> 合约中出现「连带保证人责任」条款，想确认是否符合民法规定。

```text
这份合约第 12 条的连带保证人条款是否符合民法规定？请引用相关法条。
```

系统自动：(1) 查询 Tavily + 司法院 (2) 撷取民法相关条文 (3) 与合约原文交叉比对

### 情境 C：NDA 保密期限风险评估

> 确认保密义务条款的年限是否过长、是否逾越合理范围。

```text
这份 NDA 的保密义务持续 5 年，在台湾法律实务上是否合理？有无判例可参考？
```

---

## 系统架构

### 请求处理流程

```mermaid
flowchart TD
    U([使用者输入]) --> AR[Agent Router\nagent_router.py]
    %% 意图侦测层：规则优先（intent_detector.py），无命中才交给 LLM 决策
    AR --> ID{意图侦测\nintent_detector.py}
    ID -->|规则：合约+法条| CRL[合约+法条分析\ncontract_risk_with_law_search]
    ID -->|规则：合约审阅| CRA[合约风险代理\nContractRiskAgent]
    ID -->|规则：司法院查询| TLW[tw_law_web_search\nTavily + judicial.gov.tw]
    ID -->|规则无命中| LLMD{LLM 决策\nrouter}

    LLMD -->|RAG 知识库| RG[LangGraph RAG\nrag_graph.py]
    LLMD -->|研究模式| RES[research\nRAG + Web]
    LLMD -->|财报 / ESG / 资料| EA[专家代理\nexpert_agents.py]
    LLMD -->|纯网路搜寻\n不需知识库语境| WS[web_search\nTavily]
    LLMD -->|图表分析\n不需知识库语境| CH[analyze_and_chart\nECharts MCP]
    LLMD -->|闲聊| ST[small_talk\n直接 LLM]

    %% RAG 是所有知识库查询的共用基础设施（非平行独立路径）
    CRL -->|retrieve_only| RG
    CRA -->|retrieve_only| RG
    EA  -->|领域前处理后\n财报格式化／ESG指标抽取| RG
    RES --> RG

    %% 法条查询是合约+法条流程的子步骤，三阶段推送 SSE 进度
    CRL -.子流程.-> LS[法条搜寻\nTavily → judicial.gov.tw\n并行查询（最多 4 条）]
    CRL -.progress.-> PG[SSE status\ncontract_retrieve → law_search → contract_generate]

    %% RAG 核心流程
    RG --> Q[Query 重写 + Multi-query\n（aux 并行 embedding+search）]
    Q --> RET[Hybrid 检索\nPinecone + BM25（jieba）]
    RET --> RK[重排序\nMMR 预设 / LLM / none]
    RK --> PKG[Investigator 打包证据]
    PKG --> GEN[Judge 评估风险]

    %% 备援路径
    RG -->|检索无结果或信心值低| FB[备援\n提示补充资讯]
    FB --> OUT

    %% AI 自检（合约+法条模式，CONTRACT_RISK_SELF_CHECK_ENABLED=1 时）
    GEN --> CHK[AI 自检\n验证答案与来源一致性]
    CHK --> OUT

    %% 纯工具直接输出
    LS --> OUT
    WS --> OUT
    TLW --> OUT
    CH --> OUT
    ST --> OUT

    OUT([回答 + 引用来源 + 风险标注])
```

### LangGraph RAG 状态机

```mermaid
stateDiagram-v2
    [*] --> retrieve : 使用者问题
    retrieve --> rewrite : RAG_MULTI_QUERY=1
    retrieve --> rerank : 直接重排
    rewrite --> aux_parallel : 产生 aux queries
    aux_parallel --> rerank : ThreadPool\n（RAG_AUX_QUERY_CONCURRENCY=4）
    rerank --> package : Investigator 整理证据\n（RAG_RERANK_METHOD=mmr|llm|none）
    package --> generate : Judge 评估风险
    generate --> [*] : 回答 + 来源 + 风险标注
```

### 部署架构

```mermaid
flowchart LR
    subgraph 使用者端
        B1[浏览器\n前台 :4173]
        B2[浏览器\n后台 :4174]
    end

    subgraph DGX["DGX Spark (spark-98e3)"]
        FE[Vue Frontend\n:4173]
        AD[Vue Admin\n:4174]
        API[FastAPI\n:8000]
        OL[Ollama\ngemma3:27b]
    end

    subgraph Cloud[云端服务]
        PC[(Pinecone\n向量资料库)]
        TV[Tavily\n法条查询]
    end

    B1 <--> FE
    B2 <--> AD
    FE <--> API
    AD <--> API
    API <--> OL
    API <--> PC
    API <--> TV
```

### CI / 自动部署流程

```mermaid
flowchart LR
    P[git push\nto main] --> CI[GitHub Actions]
    CI --> T1[pytest]
    CI --> T2[web build\n+ TS check]
    CI --> T3[Playwright E2E]
    T1 & T2 & T3 -->|全部通过| D[Deploy Job]
    D -->|Tailscale SSH| DGX2[DGX\ndeploy script]
    DGX2 --> DONE([服务自动更新 ✓])
```

---

## 功能特色

- 📄 支援合约与文件上传，接受 `.txt`、`.md`、`.pdf`、`.docx`
- 🧠 使用 LangGraph 驱动的 RAG 流程，支援多轮对话与知识库问答
- 🔀 透过 Agent Router 自动选择 RAG、合约审阅、法条查询、专家代理等工具
- ⚖️ 提供「合约风险评估 + 法条查询」流程，整合法条搜寻与 AI 自检
- 🔍 支援 Hybrid Retrieval，结合向量检索与 BM25 精准匹配
- 🧪 内建 Eval 题集、批次执行与结果输出，方便追踪品质与回归测试
- 🚀 提供 Streamlit Demo 介面与 Vue Web MVP，可按场景切换
- 🖥️ 支援 Ollama 本地模型与 DGX 常驻部署
- 🤖 CI 通过后自动部署到 DGX（GitHub Actions + Tailscale）

---

## 快速开始

### 先决条件

| 项目 | 说明 |
|------|------|
| Python | `3.13+` |
| `uv` | Python 套件与执行环境管理工具 |
| Pinecone | 需先建立 index，供向量检索使用 |
| LLM Provider | 二选一：Google Gemini 或 Ollama |
| Tavily | 若要启用法条 / 网路查询功能则需要 |
| Node.js | 若要启动 Vue 前端，建议使用 LTS 版本 |

### 1. 建立环境变数

```bash
cp .env.example .env
# 编辑 .env，填入必要栏位
```

### 2. 必填与常用设定

| 变数 | 是否必填 | 用途 |
|------|----------|------|
| `PINECONE_API_KEY` | 必填 | Pinecone API 金钥 |
| `PINECONE_INDEX` | 必填 | Pinecone index 名称 |
| `CHAT_PROVIDER` | 必填 | `gemini` 或 `ollama` |
| `GOOGLE_API_KEY` | Gemini 时必填 | 云端聊天模型 |
| `EMBEDDING_PROVIDER` | 建议填写 | `gemini` 或 `ollama` |
| `OLLAMA_CHAT_MODEL` | Ollama 时必填 | 本地聊天模型名称 |
| `OLLAMA_EMBED_MODEL` | Ollama 时建议填写 | 本地 embedding 模型名称 |
| `TAVILY_API_KEY` | 选填 | 启用法条 / 网路搜寻 |

推荐本地模型设定：

```env
PINECONE_INDEX=your_pinecone_index
CHAT_PROVIDER=ollama
OLLAMA_CHAT_MODEL=gemma3:27b
EMBEDDING_PROVIDER=ollama
OLLAMA_EMBED_MODEL=snowflake-arctic-embed2:568m
```

### 团队共用 `.env` 规范

1. `PINECONE_INDEX` 在共用环境需保持与部署配置一致，未经运维人员同意不得随意修改。
2. 需要做个人实验时，只能改自己本机未追踪的 `.env`，不能改 `.env.example`。
3. 不得把个人 / 临时 index 名称提交到 `main`。

### 多模型分流（选填）

```env
# 低成本阶段（路由 / rewrite / rerank）
OLLAMA_ROUTER_MODEL=gemma3:4b-it-qat
OLLAMA_RAG_REWRITE_MODEL=gemma3:4b-it-qat
OLLAMA_RAG_RERANK_MODEL=gemma3:4b-it-qat

# 主回答阶段
OLLAMA_RAG_GENERATE_MODEL=gemma3:27b

# 合约高品质复核（可选）
OLLAMA_CONTRACT_RISK_VERIFY_MODEL=gpt-oss:120b
```

### 轻量化部署模式

复制 `.env.lightweight` 取代预设 `.env`，可在资源受限环境（笔电、低显存 GPU）全程本地推论，无需任何云端 API：

```bash
cp .env.lightweight .env
# 预拉所需模型
ollama pull gemma3:4b-it-qat   # 路由 / rewrite / rerank（~2.5 GB VRAM）
ollama pull gemma3:12b          # 主生成（~7 GB VRAM）
ollama pull snowflake-arctic-embed2:568m  # Embedding（568M 参数）
```

**标准部署 vs 轻量化部署对比：**

| 项目 | 标准部署（Gemini/27B） | 轻量化部署（4B + 12B） |
|------|----------------------|----------------------|
| 路由 / rewrite / rerank 模型 | Gemini flash-lite / gemma3:27b | gemma3:4b-it-qat |
| 主生成模型 | gemma3:27b | gemma3:12b |
| Embedding 模型 | gemini-embedding-001（云端） | snowflake-arctic-embed2:568m（本地） |
| 每次查询 LLM 呼叫数 | 最多 12 次（预算上限） | 最多 6 次（轻量上限） |
| Multi-query | 开启（+3 次 LLM 呼叫） | 关闭 |
| Rerank 策略 | MMR（预设）/ LLM rerank（选配） | MMR 固定 |
| 路由决策 LLM 用量 | 0（规则优先，无命中才呼叫 LLM） | 0（同左，规则覆盖 80%+ 情境） |
| 云端 API 依赖 | Google / Gemini | **零依赖**（全本地） |
| 建议 VRAM | 24 GB（A5000+） | **10 GB+**（消费级 GPU 可用） |

> **设计理念：** 轻量化模式的关键在「轻任务用 4B 量化模型（路由/改写/重排），重任务才用 12B（生成）」，
> 而非把所有阶段都降到最小模型。路由与改写的品质影响较小，生成品质才是使用者直接感知的。

### Timeout 设定

```env
OLLAMA_TIMEOUT_SEC=120
OLLAMA_ROUTER_TIMEOUT_SEC=20
OLLAMA_RAG_REWRITE_TIMEOUT_SEC=20
OLLAMA_RAG_RERANK_TIMEOUT_SEC=25
OLLAMA_RAG_GENERATE_TIMEOUT_SEC=120
```

### 3. 安装依赖

```bash
uv sync
```

### 4. 灌入范例资料

```bash
uv run rag_ingest.py
```

### 5. 启动 Streamlit Demo

```bash
uv run streamlit run streamlit_app.py
# http://localhost:8501
```

---

## Web 模式：FastAPI + Vue

### 后端 API

```bash
uv run uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
# API 文件：http://127.0.0.1:8000/docs
```

### 前端

```bash
cd web && npm ci && npm run dev
# 前台：http://localhost:5173/chat
# 后台：http://localhost:5173/admin
```

---

## 部署方式

### DGX / Linux 内部部署

```bash
bash scripts/install_dgx_services.sh   # 初次安装
bash scripts/deploy_contract_agent.sh  # 手动更新
```

| 服务 | Port | 路由 |
|------|------|------|
| `contract-agent-api` | `8000` | FastAPI 后端 |
| `contract-agent-web-frontend` | `4173` | 前台（chat / upload / sources） |
| `contract-agent-web-admin` | `4174` | 后台（admin / eval） |

### 自动部署（已设定）

push 到 `main` 且 CI 全部通过后，GitHub Actions 透过 Tailscale SSH 自动执行部署脚本，组员无需手动操作 DGX。

确认部署状态：GitHub repo → Actions → 最新 run → **Deploy to DGX** job。

详细运维说明请参考 [`docs/DGX_网站使用与运维手册_v1.2.md`](docs/DGX_网站使用与运维手册_v1.2.md)。

---

## 使用说明

### 合约审阅

```text
请审阅这份合约的风险条款
```

```text
请整理高风险条款，并列出相对应的法律依据
```

### 知识库问答

```text
这份 NDA 的保密义务持续多久？
```

```text
列出目前知识库有哪些文件
```

### 严格模式

在介面中开启严格模式，回答只根据知识库内容，不混入模型推测。适用法遵或内部审核场景。

---

## 技术栈

| 类别 | 技术 |
|------|------|
| 语言 | Python 3.13+、TypeScript |
| 后端 | FastAPI、Pydantic Settings、Uvicorn |
| 前端 | Vue 3、Vite、Pinia、Vue Router |
| Demo UI | Streamlit |
| AI / RAG | LangGraph、Pinecone、BM25（jieba）、Ollama、Google Gemini |
| 外部工具 | Tavily（法条 / 网路搜寻）、Groq、Firecrawl（选配，网页撷取） |
| 测试 | pytest、Playwright |
| CI/CD | GitHub Actions + Tailscale SSH |

---

## 技术架构创新点

### 1. 规则优先意图路由（零 LLM 路由成本）

`intent_detector.py` 以纯 regex/字串比对处理 80%+ 的路由决策（合约审阅、台湾法条查询、Firecrawl 爬取），**不消耗任何 LLM 呼叫**。只有无法被规则覆盖的模糊意图才走 LLM router，最大化整体效率。

| 方案 | 路由方式 | 路由成本 |
|------|---------|---------|
| 纯 LLM 路由（如 ReAct / function-calling） | 每次都调 LLM | 1 次 LLM / query |
| 本系统 | 规则优先 → LLM 后备 | **0 次 LLM（规则命中）** |

### 2. 阶段化模型分配（Tiered Model Routing）

不同推论难度使用不同大小的模型，而非一律套用最大模型：

```
路由 / 改写 / rerank：gemma3:4b-it-qat（量化，<3 GB VRAM，快）
主生成 / 合约审阅：gemma3:27b（标准）/ gemma3:12b（轻量）
合约复核（选配）：gpt-oss:120b（开源大模型）
Embedding：snowflake-arctic-embed2:568m（568M，本地，零 API 费用）
```

### 3. 混合检索 + 中文法律术语 BM25（Hybrid RAG）

Pinecone 语意向量 + BM25 关键字检索 + RRF Fusion，jieba 词级分词并内建约 50 个台湾合约术语辞典（「违约金」「政府采购法」「智慧财产权」等），确保法律术语精准命中。

### 4. Investigator / Judge 双 Prompt 架构

合约审阅分两阶段：(1) **Investigator** 负责搜集相关条款证据并交叉比对，(2) **Judge** 根据证据给出最终风险评估与建议。分离「资讯搜集」与「判断推理」提升准确率与可解释性。

### 5. ContextVar-based SSE 进度串流

合约＋法条查询流程（20–40s）透过 `progress.py` 的 ContextVar 介面，把进度事件从 `ThreadPoolExecutor` 内部安全传递到 SSE 串流端，前端即时显示「检索合约 → 搜寻法条 → 产出评估」三阶段 stepper。

---

## API 端点

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/health` | 服务健康检查 |
| POST | `/api/v1/chat` | 主要问答（RAG / 代理路由）|
| POST | `/api/v1/ingest/upload` | 多档上传与向量化 |
| GET | `/api/v1/sources` | 列出已上传来源 |
| GET | `/api/v1/sources/preview` | 预览来源 chunk |
| GET | `/api/v1/eval/runs` | 线上评测纪录 |
| GET | `/api/v1/eval/batch/{run_id}` | 批次评测详情 |
| GET | `/api/v1/admin/services` | systemd 服务状态 |
| POST | `/api/v1/admin/services/restart` | 重启指定服务 |
| GET | `/api/v1/admin/ollama/models` | Ollama 已载入模型 |

完整 Schema：`http://127.0.0.1:8000/docs`

---

## Eval 与品质验证

```bash
# 执行 API 测试
uv sync --extra dev
uv run pytest tests/test_chat_api.py tests/test_ingest_api.py -v

# 执行通用评测集
uv run python eval/run_eval.py

# 执行合约评测集
uv run python eval/run_eval.py --eval-set eval/eval_set_contract.json

# 使用 Groq 加速
uv run python eval/run_eval.py --groq
```

Eval 输出至 `eval/runs/run_<timestamp>_metrics.json`，追踪：路由准确率、工具成功率、延迟 P50/P95。

---

## 专案结构

```text
Contract-compliance-agent/
├── agent_router.py          # 意图路由核心
├── rag_graph.py             # LangGraph RAG 状态机
├── rag_common.py            # Pinecone、Embedding、BM25 共用
├── chat_service.py          # 对话入口与 Eval 日志
├── expert_agents.py         # 财务、ESG、风险专家代理
├── ingest_service.py        # 文件灌入与来源管理
├── llm_client.py            # LLM 客户端与多模型路由
├── streamlit_app.py         # Demo UI
│
├── backend/
│   ├── main.py              # FastAPI 应用入口
│   ├── config.py            # Pydantic Settings
│   └── api/routes/          # chat / ingest / eval / admin / health
│
├── web/                     # Vue 3 前端
│   └── src/
│       ├── views/           # 页面
│       ├── components/      # UI 元件
│       └── stores/          # Pinia 状态
│
├── eval/                    # 评测集与批次执行器
├── data/                    # 范例知识库文件
├── deploy/systemd/          # systemd 服务模板
├── scripts/                 # 安装与部署脚本
├── docs/                    # 维运手册与更新纪录
└── tests/                   # pytest 测试
```

---

## 常见问题

| 问题 | 排查方向 |
|------|---------|
| 无检索结果 | 确认 Pinecone API Key、Index 名称正确，且资料已灌入 |
| 模型找不到 | 确认 `ollama list` 有对应模型，或 `GOOGLE_API_KEY` 有效 |
| 回应 Timeout | 调高 `OLLAMA_*_TIMEOUT_SEC`，或降低 `TOP_K` |
| 档案上传失败 | 确认档案 < 32MB，格式为 `.txt` `.md` `.pdf` `.docx` |
| CORS 错误 | 确认 `API_CORS_ORIGINS` 或 `API_CORS_ORIGIN_REGEX` 包含前端 URL |
| 自动部署未触发 | 确认 push 到 `main`，且 CI 三个 job 全部通过 |

---

## 限制与免责声明

本专案是「合约第一轮审阅辅助工具」，不是法律意见系统。

- 本系统输出内容不构成法律意见或正式法律建议
- AI 可能误判、漏判或误引，所有结果应由合格法律专业人士复核
- 法条查询依赖外部搜寻结果，仍需人工确认最新版本与适用性
---

## 贡献指南

欢迎 issue 与 pull request，特别是以下方向：

- 合约风险规则与提示词优化
- 法条查询流程与引用品质改善
- Eval 题集扩充与回归测试补强
- DGX / Linux 部署与维运流程改善
- Vue 管理后台与使用者体验优化

送出变更前，建议至少完成：

1. 若修改 API 或资料结构，执行前后端契约检查
2. 若修改 chat / ingest 流程，执行对应 pytest
3. 若修改前端互动，至少手动验证 `/chat`、`/upload`、`/admin`
4. 若修改启动或部署流程，请同步更新 `README` 或 `docs/`

---

## License

本专案采用 [MIT License](LICENSE)。
