import type { ChunkItem } from "@/types/api";

export interface UserConversationMessage {
  role: "user";
  content: string;
}

export interface AssistantConversationMessage {
  role: "assistant";
  content: string;
  sources: string[];
  chunks: ChunkItem[];
  tool_name: string;
  extra: Record<string, unknown> | null;
}

export type ConversationMessage =
  | UserConversationMessage
  | AssistantConversationMessage;

/** 多对话分页一则（含前端标题与讯息；updatedAt 供侧栏排序） */
export interface ConversationEntry {
  id: string;
  title: string;
  messages: ConversationMessage[];
  updatedAt: number;
}

export function isAssistantMessage(
  m: ConversationMessage,
): m is AssistantConversationMessage {
  return m.role === "assistant";
}
