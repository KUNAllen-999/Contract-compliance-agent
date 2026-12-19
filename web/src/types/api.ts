/**
 * API 型别：由 `contracts/openapi.json` 经 openapi-typescript 产生（`openapi.generated.ts`），
 * 此档仅重新汇出并保留未列入 OpenAPI 的错误本文型别。
 *
 * 更新契约：`npm run openapi:sync`（专案根目录须能执行 `uv run python scripts/export_openapi.py`）。
 */
import type { components } from "@/types/openapi.generated";

type Schemas = components["schemas"];

export type ChatMessage = Schemas["ChatMessage"];
export type ChatRole = ChatMessage["role"];

export type ChatRequest = Schemas["ChatRequest"];
export type ChatResponse = Schemas["ChatResponse"];
export type ChunkItem = Schemas["ChunkItem"];
export type SourceEntry = Schemas["SourceEntry"];
export type IngestUploadResponse = Schemas["IngestUploadResponse"];
export type SourcesListResponse = Schemas["SourcesListResponse"];
export type HealthResponse = Schemas["HealthResponse"];
export type EvalConfigResponse = Schemas["EvalConfigResponse"];
export type EvalRunEntry = Schemas["EvalRunEntry"];
export type EvalRunsResponse = Schemas["EvalRunsResponse"];
export type EvalBatchListResponse = Schemas["EvalBatchListResponse"];
export type EvalBatchDetailResponse = Schemas["EvalBatchDetailResponse"];

/** 后端 ErrorResponse；例外处理器 JSON 未纳入 OpenAPI components，维持手写 */
export interface ErrorDetail {
  code: string;
  message: string;
  details?: unknown;
}

export interface ApiErrorBody {
  error: ErrorDetail;
}
