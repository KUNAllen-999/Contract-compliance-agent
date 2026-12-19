/**
 * SSE streaming chat client.
 *
 * 使用 POST + EventSource pattern 呼叫 `/api/v1/chat/stream`，
 * 透过回呼即时收到每个 token fragment，让 UI 呈现打字机效果。
 */
import type { ChatRequest, ChatResponse } from "@/types/api";

/** resolveApiBaseUrl 与 client.ts 共用逻辑 */
function resolveApiBaseUrl(): string {
  const explicit = (import.meta.env.VITE_API_BASE_URL || "").trim();
  if (explicit) {
    return explicit.replace(/\/+$/, "");
  }
  if (import.meta.env.DEV) {
    return "";
  }
  if (typeof window === "undefined") {
    return "";
  }
  const apiPort = (import.meta.env.VITE_API_PORT || "8000").trim() || "8000";
  return `${window.location.protocol}//${window.location.hostname}:${apiPort}`;
}

export interface StreamStatusPayload {
  /** 阶段代码，例如 contract_retrieve / law_search / contract_generate / routing / streaming */
  stage: string;
  /** 人类可读讯息 */
  message: string;
}

export interface StreamChatCallbacks {
  /** 收到 status 事件（路由/检索/生成等阶段提示） */
  onStatus?: (payload: StreamStatusPayload) => void;
  /** 收到 token fragment（增量文字片段，持续累加出完整回答） */
  onToken?: (fragment: string) => void;
  /** 收到 meta 事件（sources, chunks, tool_name 等最终资料） */
  onMeta?: (meta: Partial<ChatResponse>) => void;
  /** stream 结束 */
  onDone?: () => void;
  /** 发生错误 */
  onError?: (message: string) => void;
  /** 使用者主动中断（不视为错误） */
  onAbort?: () => void;
}

/**
 * 使用 fetch + ReadableStream 读取 SSE。
 * 比原生 EventSource 更灵活（支援 POST body）。
 * 传入 signal 可由外部 AbortController 中断 stream。
 */
export async function postChatStream(
  body: ChatRequest,
  callbacks: StreamChatCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  const baseUrl = resolveApiBaseUrl();
  const url = `${baseUrl}/api/v1/chat/stream`;

  let response: Response;
  try {
    response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      callbacks.onAbort?.();
      return;
    }
    callbacks.onError?.(`无法连接后端：${err instanceof Error ? err.message : String(err)}`);
    return;
  }

  if (!response.ok) {
    callbacks.onError?.(`HTTP ${response.status}: ${response.statusText}`);
    return;
  }

  const reader = response.body?.getReader();
  if (!reader) {
    callbacks.onError?.("无法读取 response stream");
    return;
  }

  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (signal?.aborted) break;

      buffer += decoder.decode(value, { stream: true });
      // 支援 \n\n 与 \r\n\r\n 两种 SSE 事件分隔
      const normalized = buffer.replace(/\r\n/g, "\n");

      // 解析 SSE：每个事件以空白行分隔
      const parts = normalized.split("\n\n");
      // 最后一部分可能不完整，保留在 buffer
      buffer = parts.pop() ?? "";

      for (const part of parts) {
        if (!part.trim()) continue;

        let eventType = "";
        const dataLines: string[] = [];

        for (const line of part.split("\n")) {
          if (line.startsWith("event:")) {
            eventType = line.slice(6).trim();
          } else if (line.startsWith("data:")) {
            dataLines.push(line.slice(5).trimStart());
          }
        }

        const dataStr = dataLines.join("\n");
        if (!eventType || !dataStr) continue;

        try {
          const data = JSON.parse(dataStr);

          switch (eventType) {
            case "status":
              callbacks.onStatus?.({
                stage: String(data.stage || ""),
                message: String(data.message || ""),
              });
              break;
            case "token":
              callbacks.onToken?.(data.t || "");
              break;
            case "meta":
              callbacks.onMeta?.(data);
              break;
            case "done":
              callbacks.onDone?.();
              break;
            case "error":
              callbacks.onError?.(data.message || "Unknown error");
              break;
          }
        } catch {
          // JSON parse error, skip this event
        }
      }
    }
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      callbacks.onAbort?.();
    } else {
      callbacks.onError?.(`Stream 中断：${err instanceof Error ? err.message : String(err)}`);
    }
  } finally {
    reader.releaseLock();
  }
}
