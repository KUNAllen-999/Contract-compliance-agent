import type { ChatMessage } from "@/types/api";
import type { ConversationMessage } from "@/types/conversation";

/** 对齐 Streamlit：仅 role + content 传给后端；history 不含本轮 user message。 */
export function conversationToChatHistory(
  messages: ConversationMessage[],
): ChatMessage[] {
  return messages.map((m) => ({
    role: m.role,
    content: m.content,
  }));
}
