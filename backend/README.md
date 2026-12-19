# FastAPI 后端（阶段 1 骨架）

与专案根目录的 `streamlit_app.py`、`agent_router.py`、`rag_graph.py` 等**并存**；设定沿用根目录 `.env`（`CHAT_PROVIDER`、`EMBEDDING_PROVIDER`、`PINECONE_*`、`GOOGLE_API_KEY` 或 `OLLAMA_*` 等），另可选 `API_*` 变数控制 API 本身。

## 目录边界

| 路径 | 用途 |
|------|------|
| `backend/main.py` | 建立 `app`、CORS、例外处理、挂载路由 |
| `backend/config.py` | `Settings`（pydantic-settings）+ `get_settings()` |
| `backend/api/deps.py` | `Depends(get_settings)` 型别别名 |
| `backend/api/routes/` | 各功能路由（`health`、`chat`、`ingest`、`stub`） |
| `ingest_service.py`（专案根） | 与 Streamlit 共用：`ingest_file_items`／`ingest_uploaded_files` → Pinecone + `sources_registry` + BM25 |
| `backend/rag_clients.py` | `get_cached_rag_stack()` 快取连线（类 Streamlit cache） |
| `backend/services/ingest_adapter.py` | 大小／数量验证后呼叫 `ingest_service` |
| `chat_service.py`（专案根） | Streamlit 与 API 共用：`answer_with_rag_and_log` → `route_and_answer` |
| `backend/services/chat_adapter.py` | HTTP DTO ↔ `chat_service` 薄转换 |
| `backend/schemas/` | Pydantic 请求／回应与 `ErrorResponse` |
| `backend/exception_handlers.py` | 统一 `{ "error": { code, message, details } }` |

后续新增 `chat`、`ingest` 等路由时，建议：**业务逻辑仍呼叫既有模组**（例如 `agent_router.route_and_answer`），API 层只做验证、对映 DTO、错误转换。

## 启动 FastAPI

在**专案根目录**（`agent-demo-teamA/`）：

```bash
uv sync
uv run uvicorn backend.main:app --reload --host 0.0.0.0 --port 8000
```

- 文件：`http://127.0.0.1:8000/docs`
- 健康检查：`GET http://127.0.0.1:8000/health`
- 范例：`GET http://127.0.0.1:8000/api/v1/info`
- **对话（与 Streamlit 主流程一致）**：`POST http://127.0.0.1:8000/api/v1/chat`（见 OpenAPI `ChatRequest`／`ChatResponse`）
- **上传灌入**：`POST /api/v1/ingest/upload`（multipart）；**来源列表**：`GET /api/v1/sources?chat_id=`

`API_HOST`／`API_PORT` 仅供设定读取；实际 bind 以 uvicorn 为准。

若要做 DGX 常驻部署，repo 已提供：

- `scripts/install_dgx_services.sh`
- `scripts/deploy_contract_agent.sh`
- `deploy/systemd/*.service.template`

## 串流（现况与建议）

目前 **`route_and_answer`／LangGraph 皆为「整段完成后回传」**，与 Streamlit 相同；尚未实作 token 串流。

| 方案 | 说明 |
|------|------|
| **SSE（建议）** | 单向、基于 HTTP、浏览器 `EventSource` 与 Vue 生态成熟；FastAPI 可用 `StreamingResponse` 送 `text/event-stream`。适合**仅伺服器推播**（token、最后一段 metadata）。与现有「整段 JSON」可并存：先上 `POST /chat`，日后加 `POST /chat/stream`。 |
| **WebSocket** | 双向长连线；若只需串流文字与结尾事件，复杂度与布署较高（proxy 逾时、负载均衡 sticky）。较适合**需双向互动**（中断生成、即时传参）时再考虑。 |

若未来实作 SSE，**事件格式范例**（每行一个 `data:` JSON，最后 `event: done`）：

```
event: meta
data: {"tool_name":"rag_search","chat_id":"..."}

event: token
data: {"text":"片段"}

event: result
data: {"answer":"...","sources":[],"chunks":[],"tool_name":"rag_search","extra":null}

event: done
data: {}
```

（实作时需将 `llm_client`／`generate_content` 改为可串流 iterator，或仅对最后一层串流；**图表**仍建议以 `result` 事件一次给 `chart_option`／`chart_image_base64`，与现有 `extra` 相容。）

## 测试

```bash
uv sync --extra dev
uv run python -m pytest tests/test_chat_api.py tests/test_ingest_api.py -v
```

以 **`unittest.mock` patch `chat_service.route_and_answer`** 或 **`backend.services.ingest_adapter.ingest_file_items`**，验证契约，不依赖真实金钥／向量库。

## 上传灌入（阶段 3）

### 与 `rag_ingest.py`／Streamlit 的对齐

| 项目 | `rag_ingest.py`（CLI） | Streamlit／本 API |
|------|------------------------|-------------------|
| 输入 | 扫描 `RAG_DATA_DIR` 目录内档案 | 上传位元组（可多档） |
| `chat_id` | 无（全库） | 可选；metadata 与 source 路径 `uploaded/{chat_id}/{name}` |
| BM25 | `save_bm25_corpus` 全量覆写 | `append_bm25_corpus` 追加（与原 Streamlit 相同） |
| registry | `update_registry_on_ingest` | 相同 |

**同步／非同步**：目前与 Streamlit 相同采 **同步**：请求在 embed + upsert 完成后才回传（大档可能逾时）。环境变数可调单档／总量／档数上限。若未来需 **job id**，可改为：接受上传 → 写入 `INGEST_TEMP_DIR` → 回 `202` + `job_id` → 背景执行 `ingest_file_items`（需 Redis／DB 记 job 状态）。

### 限制与暂存目录

- **允许副档名**：`.txt`、`.md`、`.pdf`、`.docx`（与 Streamlit 一致）。
- **单档／总量／档数**：`INGEST_MAX_FILE_MB`、`INGEST_MAX_TOTAL_MB`、`INGEST_MAX_FILES`（见 `.env.example`）。
- **暂存**：预设 **不写磁碟**，整段位元组在记忆体处理（与 `st.file_uploader` + `getvalue()` 一致）。`INGEST_TEMP_DIR` 保留给未来 spill 或背景 job；若启用，建议每 job 使用子目录 `uuid/`，完成后 **删除整个子目录**（成功或失败皆清）。

### 安全性（设计／可逐步实作）

| 议题 | 建议 |
|------|------|
| 路径穿越 | 仅使用 `Path(name).name` 并拒绝含 `..` 之档名（`ingest_service.sanitize_upload_filename`）。 |
| MIME 与内容 | 可选加 `python-magic`／file 前缀检查（魔数）与宣告副档名交叉验证；**注意**目前仍会完整读入档身以限制大小，极端情境可改为先读少量位元组再决定是否继续读。 |
| 速率限制 | 建议 `slowapi` 或反向代理（nginx）限流：`/api/v1/ingest/upload` 按 IP／API key；另可限制每 `chat_id` 每日上传量。 |
| 认证 | 生产环境应要求登入或 API key，避免公开写入向量库。 |

### OpenAPI 长相（摘要）

- **`POST /api/v1/ingest/upload`**  
  - **Request body**：`multipart/form-data`  
    - `files`：`array` of `File`（多个档案栏位同名 `files`）  
    - `chat_id`：`string`（选填）  
  - **Response**：`application/json` → `IngestUploadResponse`  
    - `mode`：`"sync"`  
    - `chunks_ingested`：`integer`  
    - `sources_updated`：`array` of `{ source, chunk_count, chat_id }`  
    - `skipped_files`：`array` of `string`（副档名或档名不合法而略过的原始档名）

- **`GET /api/v1/sources`**  
  - **Query**：`chat_id`（选填）  
  - **Response**：`{ "entries": [ ... ] }`（与 `list_sources` 一致）

### 前端上传范例

**fetch**

```javascript
const form = new FormData();
form.append("chat_id", "chat-1");
for (const f of fileInput.files) {
  form.append("files", f); // 多档同名栏位
}
const res = await fetch("http://127.0.0.1:8000/api/v1/ingest/upload", {
  method: "POST",
  body: form,
});
const data = await res.json();
// data.chunks_ingested, data.sources_updated, data.skipped_files
```

**axios**

```javascript
const form = new FormData();
form.append("chat_id", "chat-1");
files.forEach((f) => form.append("files", f));

const { data } = await axios.post(
  "http://127.0.0.1:8000/api/v1/ingest/upload",
  form,
  // 勿手动覆写 Content-Type，需由浏览器带入 multipart boundary
);
```

## 与 Streamlit 双轨（过渡期）

1. **终端机 A**：`uv run streamlit run streamlit_app.py`（预设 `:8501`）
2. **终端机 B**：`uv run uvicorn backend.main:app --reload --host 0.0.0.0 --port 8000`

两者共用同一 `.env`、同一 Pinecone 与模型 provider 设定（Gemini 或 Ollama）；仅 UI 入口不同。Vue 开发伺服器预设 `http://localhost:5173`，请在 `.env` 设定 `API_CORS_ORIGINS`（已预设含 5173）。

## 错误格式

非 2xx 时 body 形如：

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "请求参数验证失败",
    "details": []
  }
}
```

## CORS

- 预设允许：`http://localhost:5173`、`http://127.0.0.1:5173`
- 覆写：环境变数 `API_CORS_ORIGINS`（逗号分隔，无空白或 trim 后使用）
- 若需同时容纳区网 IP 与 Tailscale IP，可改设 `API_CORS_ORIGIN_REGEX`
