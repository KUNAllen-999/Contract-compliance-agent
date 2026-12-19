# Vue 前端（Vite）

合约／法遵审阅助理之 **Web MVP**（方案 A）。侧栏已包含 **管理后台**（`/admin`），同页整合服务状态、Ollama 模型、来源清单、上传 ingest、健康检查与 EVAL。

## 同时启动后端与前端

请开 **两个终端机**（或 VS Code 两个终端分页），工作目录皆为专案根目录 `agent-demo-teamA`。

### 终端 1：FastAPI（`uvicorn`）

```powershell
uv run uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
```

- 健康检查：<http://127.0.0.1:8000/health>
- OpenAPI：<http://127.0.0.1:8000/docs>

### 终端 2：Vite 开发伺服器

```powershell
cd web
npm install
npm run dev
```

浏览器开启终端机显示的网址（预设 **<http://localhost:5173>**）。

`vite.config.ts` 已将 `/api`、`/health` **proxy** 到 `http://127.0.0.1:8000`，前端请一律使用相对路径（例如 `/api/v1/chat`），**不要**在前端写死 `:8000`，以免与 CORS／部署环境不一致。

## 环境变数（`VITE_*`）

目前前端支援：

- `VITE_API_BASE_URL`：若设定，production 直接使用这个 API base
- `VITE_API_PORT`：若未设定 `VITE_API_BASE_URL`，production 会改用「目前浏览器主机 + 此 port」（预设 `8000`）
- `import.meta.env.BASE_URL`：给 Vue Router 的 `createWebHistory` 使用

DGX 常驻部署时，通常不必额外设定 `VITE_API_BASE_URL`；前端会自动用目前网址的 host，改连同主机的 `:8000`。

## 设计与 API

- 设计 tokens：`src/assets/direction-a-tokens.css`
- 错误格式与后端一致：`{ error: { code, message, details } }`（见 `src/api/client.ts`、`src/components/ui/ApiErrorBlock.vue`）

## OpenAPI 契约与前端型别

- 固定契约档：`contracts/openapi.json`（由后端汇出，应纳入版本控制）。
- 产生 TypeScript：`web/src/types/openapi.generated.ts`（**勿手改**）。
- 业务汇出：`web/src/types/api.ts` 自 `openapi.generated` 重新汇出 schema，并保留未列入 OpenAPI 的错误本文型别。

在 **`web/`** 目录执行：

| 指令 | 说明 |
|------|------|
| `npm run openapi:export` | 自后端写入 `../contracts/openapi.json`（需已安装 `uv`，于 repo 根执行 `cd ..`） |
| `npm run openapi:gen` | 依契约档产生 `openapi.generated.ts` |
| `npm run openapi:sync` | 上两者依序执行（后端路由有变时请跑并提交） |
| `npm run contract:check` | 产生型别并 `vue-tsc`（与 CI 一致） |

## 本地测试（选修）

```powershell
# 专案根：pytest
uv run pytest

# web：Playwright（会自动启动 uvicorn + vite，见 playwright.config.ts）
cd web
npm run test:e2e
```

## CI（GitHub Actions）

`.github/workflows/ci.yml` 包含：

1. **`pytest`**：`uv sync --extra dev` 后 `uv run pytest`
2. **`web`**：`npm run contract:check` + `npm run build`
3. **`playwright`**：Chromium E2E（`/health` + 对话页 mock `POST /api/v1/chat`）

## 建置

```powershell
cd web
npm run build
```

产出于 `web/dist/`。

## DGX 常驻部署

DGX 上建议不要使用 `npm run dev`，而是：

```bash
cd web
npm run build
npm run preview -- --host 0.0.0.0 --port 4173
```

- 使用者入口：`http://<dgx-ip>:4173`
- 前端会自动呼叫 `http://<dgx-ip>:8000`
- 后端需同步允许该来源，建议在专案根 `.env` 设 `API_CORS_ORIGIN_REGEX`

## MVP 验收自测（建议）

于后端与 `.env` 已正确设定（LLM、Pinecone 等）的前提下，手动依序验证：

| 项目 | 作法 |
|------|------|
| 多对话 | 左侧栏「对话」区：＋新对话、点选切换、✎重新命名、×删除（确认）；重新整理后列表与讯息仍保留（localStorage） |
| Ingest | 「上传灌入」选档 → 灌入 → 检视 `chunks_ingested` / `sources_updated` |
| 问答 | 「对话」输入问题，助理回复与参考连结／检索片段是否正常 |
| `strict` | 侧栏勾选「严格只根据知识库回答」后送问，行为是否符合预期 |
| `rag_scope` | 有上传之对话进入后是否预设「只搜寻本对话上传」；可手动取消 |
| 澄清两轮 | 触发 `ask_web_vs_rag` 时依后续轮次带 `original_question` / `clarification_reply`（见 Pinia pending） |
| 图表其一 | 触发含 `chart_option` 或 `chart_image_base64` 的回复，图表区是否显示 |

**Phase 2（选修）**：后端同步对话标题／删除远端向量等（目前仅前端状态 + localStorage）。
