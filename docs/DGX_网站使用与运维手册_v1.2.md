# DGX Contract Agent 使用与维运手册

**版本：v1.2.0　更新日期：2026-04-17**
适用环境：NVIDIA DGX Spark / NVIDIA AI Workbench / Ollama / Tailscale

本手册整理这个专案目前在 DGX 上的启动方式、团队日常操作、更新部署流程，以及常见维护与排错指令。目标是让组员只要照着这份文件，就能正常使用系统，也能在需要时协助维运。

---

## 一、系统用途与架构

这套系统目前已经部署成 DGX 上的常驻内部网站服务，主要由两个部分组成：

- **后端**：FastAPI，提供健康检查、聊天、档案 ingest、来源查询、管理后台与 EVAL API。
- **前端**：Vue，分成两个网站：
  - 前台网站（给一般使用者）：聊天、上传、来源页
  - 后台网站（给管理者）：管理后台、EVAL
- **模型**：使用 DGX 本机上的 Ollama。
- **向量资料**：目前仍使用 Pinecone。
- **存取方式**：区网 IP 与 Tailscale IP。

---

## 二、目前可使用的网址

| 服务 | 区网 | Tailscale |
|---|---|---|
| 前台网站 | `http://<lan-ip>:4173/chat` | `http://<tailscale-ip>:4173/chat` |
| 后台网站 | `http://<lan-ip>:4174/admin` | `http://<tailscale-ip>:4174/admin` |
| API 健康检查 | `http://<lan-ip>:8000/health` | `http://<tailscale-ip>:8000/health` |

**权限分工：**
- 一般使用者只使用前台网站（4173），看不到 Admin 路由。
- 管理者使用后台网站（4174）查看服务状态、模型、来源、上传 ingest 与 EVAL。

---

## 三、日常使用方式

### 1. 一般使用者

- 开浏览器进入前台网站：`/chat`、`/upload`、`/sources`。
- 如果要问合约问题，使用聊天页。
- 如果要加入新的文件，使用上传页或管理后台的上传区块。
- 如果要确认模型、服务或 EVAL，请使用后台网站。

### 2. 管理后台可以做什么

- 查看 API 与前端服务状态。
- 单独重启 API、前端或预设服务组。
- 查看目前 Ollama 已安装的模型。
- 查看 Docker 容器状态。
- 查看知识来源清单与 chunk 数量。
- 上传文件并触发 ingest。
- 查看 EVAL 线上纪录与批次结果。

---

## 四、第一次安装或重建 DGX 服务

第一次在 DGX 上建立常驻服务时，请在 DGX 终端机执行：

```bash
cd ~/Contract-compliance-agent
bash scripts/install_dgx_services.sh
```

这个脚本会做以下事情：

- 依照目前专案路径与使用者资讯，产生 systemd service。
- 安装 `contract-agent-api.service`
- 安装 `contract-agent-web-frontend.service`
- 安装 `contract-agent-web-admin.service`
- 启用开机自动启动。
- 预设立即重启三个服务。

---

## 五、平常启动、停止、重启

### 1. 查看服务状态

```bash
sudo systemctl status contract-agent-api.service --no-pager -l
sudo systemctl status contract-agent-web-frontend.service --no-pager -l
sudo systemctl status contract-agent-web-admin.service --no-pager -l
```

### 2. 启动服务

```bash
sudo systemctl start contract-agent-api.service contract-agent-web-frontend.service contract-agent-web-admin.service
```

### 3. 停止服务

```bash
sudo systemctl stop contract-agent-api.service contract-agent-web-frontend.service contract-agent-web-admin.service
```

### 4. 重启服务

```bash
sudo systemctl restart contract-agent-api.service contract-agent-web-frontend.service contract-agent-web-admin.service
```

### 5. 确认是否开机自启

```bash
systemctl is-enabled contract-agent-api.service
systemctl is-enabled contract-agent-web-frontend.service
systemctl is-enabled contract-agent-web-admin.service
```

如果回传 `enabled`，表示 DGX 重开机后会自动拉起服务。

---

## 六、正式更新与部署方式

### （一）自动部署（推荐，已设定）

只要有组员将变更合并进 GitHub `main`，GitHub Actions CI 会自动执行：

1. pytest（后端单元测试）
2. web build + TypeScript 检查
3. Playwright E2E 测试

三个检查全部通过后，CI 会透过 Tailscale 自动 SSH 进 DGX，执行部署脚本。**组员不需要手动操作 DGX。**

**确认部署是否成功：**
- 到 GitHub repo → Actions → 最新一笔 CI run，确认「Deploy to DGX」job 为绿色。
- 或直接测试 `http://127.0.0.1:8000/health` 是否回应 ok。

### （二）手动部署（紧急或 CI 有问题时使用）

若需要绕过 CI 直接在 DGX 部署，执行：

```bash
cd ~/Contract-compliance-agent
bash scripts/deploy_contract_agent.sh
```

这个部署脚本会依序完成：

- `git pull --ff-only origin main`
- `uv sync`
- `cd web && npm ci && npm run build`
- `sudo systemctl daemon-reload && restart` 三个 service
- 每秒轮询 `http://127.0.0.1:8000/health`，最多等 30 秒，服务正常才结束
- 部署成功后列出 LAN 与 Tailscale 的各服务连结

> **注意**：执行前请确认帐号已设定 `sudo NOPASSWD` 给 systemctl（安装脚本 `install_dgx_services.sh` 会处理这项设定）。

---

## 七、SSH 连线方式

从管理端电脑连进 DGX（区网）：

```bash
ssh <ssh-user>@<lan-ip>
```

走 Tailscale（不在同一区网时）：

```bash
ssh <ssh-user>@<tailscale-ip>
```

---

## 七之一、自动部署前置设定（一次性，已完成）

> 日常不需要重做。若 DGX 重建或 SSH key 需要轮换时，请依下列步骤重新设定。

### 1. DGX 上产生 deploy 专用 SSH key

```bash
ssh-keygen -t ed25519 -C "github-actions-deploy" \
  -f ~/.ssh/github_actions_deploy -N ""
cat ~/.ssh/github_actions_deploy.pub >> ~/.ssh/authorized_keys
```

### 2. GitHub repo Secrets

前往 `https://github.com/<your-owner>/<your-repo>/settings/secrets/actions`

| Secret 名称 | 内容 |
|---|---|
| `DEPLOY_SSH_PRIVATE_KEY` | `~/.ssh/github_actions_deploy` 私钥全文 |
| `TAILSCALE_OAUTH_CLIENT_ID` | Tailscale OAuth client ID |
| `TAILSCALE_OAUTH_CLIENT_SECRET` | Tailscale OAuth client secret |
| `DGX_TAILSCALE_IP` | `<tailscale-ip>` |
| `DGX_SSH_USER` | `<ssh-user>` |
| `DGX_HOST_KEY` | `ssh-keyscan -t ed25519 <tailscale-ip>` 的 ed25519 输出 |

### 3. Tailscale admin

前往 `https://login.tailscale.com/admin`

- **OAuth client**：Scopes: Devices Write
- **ACL tagOwners**：加入 `"tag:ci": ["autogroup:admin"]`
- **ACL grants**：加入 `{"src": ["tag:ci"], "dst": ["<tailscale-ip>"], "ip": ["22"]}`

---

## 八、Tailscale 连线方式

如果组员不在同一个区网，而是要从外部网路使用 DGX 上的网站或 SSH，请改走 Tailscale。

### 1. 组员端要先完成的事

- 在自己的电脑安装 Tailscale
- 登入和 DGX 同一个 tailnet / team
- 确认自己的 Tailscale 状态是已连线

**团队邀请连结：**
`<your-tailscale-invite-url>`

建议流程：
1. 先开启上方邀请连结加入团队
2. 再安装并登入 Tailscale
3. 确认可以看到 DGX 所在的 tailnet 装置

```bash
tailscale status
tailscale ip -4
```

### 2. 使用 Tailscale 存取网站

DGX 的 Tailscale IPv4：`<tailscale-ip>`

- 前台网站：`http://<tailscale-ip>:4173/chat`
- 后台网站：`http://<tailscale-ip>:4174/admin`
- API 健康检查：`http://<tailscale-ip>:8000/health`

### 3. 使用 Tailscale 连 SSH

```bash
ssh <ssh-user>@<tailscale-ip>
```

### 4. 在 DGX 上确认 Tailscale 是否正常

```bash
tailscale status
tailscale ip -4
sudo systemctl status tailscaled --no-pager -l
```

### 5. Tailscale 连不上时先检查什么

- 确认组员端已登入同一个 Tailscale 网路
- 确认 DGX 上 `tailscaled` 正常运作
- 确认 DGX 的 SSH 服务有启动
- 确认使用的是 Tailscale IP，不是区网 IP
- 若网站打不开，先测 `http://<tailscale-ip>:8000/health`

```bash
tailscale status
tailscale ip -4
sudo systemctl status tailscaled --no-pager -l
sudo systemctl status ssh --no-pager -l
curl -sS http://<tailscale-ip>:8000/health
```

---

## 九、常用维护指令

```bash
# API 健康检查
curl -sS http://127.0.0.1:8000/health

# SSH 状态
sudo systemctl status ssh --no-pager -l

# Ollama 模型列表
ollama list

# Docker 状态
sudo docker ps

# API journal
sudo journalctl -u contract-agent-api.service -n 200 --no-pager

# Web journal
sudo journalctl -u contract-agent-web-frontend.service -n 200 --no-pager
sudo journalctl -u contract-agent-web-admin.service -n 200 --no-pager
```

---

## 十、环境设定重点

目前部署使用的核心设定在 `.env`，至少要确认以下栏位正确：

```
CHAT_PROVIDER=ollama
OLLAMA_CHAT_MODEL=gemma3:27b
EMBEDDING_PROVIDER=ollama
OLLAMA_EMBED_MODEL=snowflake-arctic-embed2:568m
PINECONE_API_KEY=（Pinecone Key）
PINECONE_INDEX=your_pinecone_index
API_CORS_ORIGIN_REGEX=^https?://(localhost|127\.0\.0\.1|192\.168\.[0-9]+\.[0-9]+|100\.[0-9]+\.[0-9]+\.[0-9]+)(:[0-9]+)?$
```

如果 `.env` 缺值或 Pinecone 金钥错误，服务可能能启动，但聊天或 ingest 会失败。

### 共用环境保护规范（避免误改）

1. DGX 共用环境的 `PINECONE_INDEX` 需保持一致，只能由运维人员修改。
2. 组员若要做个人测试，只能在自己的本机 `.env` 做，不可改 DGX 共用 `.env` 基准。
3. 禁止把个人/临时 Pinecone index 名称提交到 `main`。

### 多模型自动分流（已支援）

使用者不需要在前端选模型，后端会依阶段自动分配。建议在 `.env` 加上：

```
# 轻量快速（路由、改写、重排）
OLLAMA_ROUTER_MODEL=gemma3:4b-it-qat
OLLAMA_RAG_REWRITE_MODEL=gemma3:4b-it-qat
OLLAMA_RAG_RERANK_MODEL=gemma3:4b-it-qat

# 高品质生成
OLLAMA_RAG_GENERATE_MODEL=gemma3:27b
OLLAMA_RESEARCH_GENERATE_MODEL=gemma3:27b
OLLAMA_ANALYSIS_MODEL=gemma3:27b

# 合约风险验证（最强模型）
OLLAMA_CONTRACT_RISK_VERIFY_MODEL=gpt-oss:120b
```

### Timeout 建议

```
OLLAMA_TIMEOUT_SEC=120
OLLAMA_ROUTER_TIMEOUT_SEC=20
OLLAMA_RAG_REWRITE_TIMEOUT_SEC=20
OLLAMA_RAG_RERANK_TIMEOUT_SEC=25
OLLAMA_RAG_GENERATE_TIMEOUT_SEC=120
```

若优先速度，可加：

```
RAG_MMR_LAMBDA=0.6
```

---

## 十一、常见情境与处理方式

### 1. 网站打不开

- 先确认前台与后台服务是否为 `active (running)`。
- 前台看 `4173`，后台看 `4174`。
- 若前端有更新过但页面没变，先重新整理浏览器快取，再重跑部署脚本。

### 2. `/health` 失败或 API 500

- 先看 `contract-agent-api.service` 状态。
- 再看 `journalctl -u contract-agent-api.service`。
- 同时检查 `.env` 是否存在，Ollama 是否正常，Pinecone Key 是否有效。

### 3. 管理后台看不到模型

- 确认 `ollama list` 是否有输出。
- 确认 `ollama.service` 有启动。
- 若模型尚未安装，先在 DGX 手动 `ollama pull`。

### 4. 上传文件成功，但查不到来源

- 检查 ingest 是否成功完成。
- 检查 Pinecone 是否可连线。
- 检查资料是否被写入指定的 index。

### 5. DGX 重开机后网站没起来

- 检查 `systemctl is-enabled` 是否仍为 `enabled`。
- 重新执行 `bash scripts/install_dgx_services.sh` 重新安装 service。

### 6. 自动部署没有触发

- 确认 push 的是 `main` 分支，不是其他分支。
- 到 GitHub Actions 确认 CI 是否全部通过（pytest、web、playwright 都要绿）。
- 若 CI 有 job 失败，修复后重新 push 即可触发。

### 7. Tailscale 网址打不开，但区网可正常使用

- 先在 DGX 执行 `tailscale ip -4`，确认 Tailscale IP 没有变。
- 若 IP 改了，要同步更新手册与公告。
- 再确认 `tailscale status` 是否正常。
- 最后确认组员端是否已加入同一个 tailnet。

---

## 十二、建议的团队分工方式

**一般组员：**
- 只使用网站，不直接改 DGX 系统设定。
- 如需更新功能，先 push 到 GitHub，CI 通过后自动部署。

**维运人员：**
- 确认 GitHub Actions 的「Deploy to DGX」job 有正常完成。
- CI 或自动部署失败时，手动在 DGX 执行部署脚本排查。
- 检查 service 状态与 journal。
- 维护 `.env`、Ollama 模型、Tailscale 与 SSH。

**开发者：**
- 所有程式修改以 GitHub repo 为主，不直接把 DGX 当唯一版本来源。
- 若在 DGX 临时 hotfix，之后也要补回 commit。

---

## 十三、快速操作清单

### 确认自动部署状态

GitHub repo → Actions → 最新 CI run → Deploy to DGX

### 手动部署（紧急备用）

```bash
ssh <ssh-user>@<lan-ip>
cd ~/Contract-compliance-agent
bash scripts/deploy_contract_agent.sh
```

### Tailscale 外部连线

```bash
ssh <ssh-user>@<tailscale-ip>
```

### 查服务

```bash
sudo systemctl status contract-agent-api.service --no-pager -l
sudo systemctl status contract-agent-web-frontend.service --no-pager -l
sudo systemctl status contract-agent-web-admin.service --no-pager -l
```

### 查模型

```bash
ollama list
```

### 查 API

```bash
curl -sS http://127.0.0.1:8000/health
```

### 网站入口

| | LAN | Tailscale |
|---|---|---|
| 前台 | `http://<lan-ip>:4173/chat` | `http://<tailscale-ip>:4173/chat` |
| 后台 | `http://<lan-ip>:4174/admin` | `http://<tailscale-ip>:4174/admin` |
| Health | `http://<lan-ip>:8000/health` | `http://<tailscale-ip>:8000/health` |

---

## 十四、文件维护方式

这份手册的原稿与版本：

- **手册原稿**：`Contract-compliance-agent/docs/DGX_网站使用与运维手册_v1.2.md`

未来如果网址、服务名称、部署流程或版本有变动，请优先更新 Markdown 原稿，再重新产生 PDF。

### 版本历史

| 版本 | 日期 | 主要变更 |
|---|---|---|
| v1.0.0 | 2026-04-15 | 初版 |
| v1.1.0 | 2026-04-16 | 多模型分流、Timeout 建议 |
| v1.2.0 | 2026-04-17 | 自动部署（GitHub Actions + Tailscale）、.gitignore 修正 |
