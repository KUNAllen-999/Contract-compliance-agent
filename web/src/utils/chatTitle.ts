/** 对齐 streamlit_app：第一则使用者问题时，标题为问题前 20 字，超长加 … */
export const NEW_CONVERSATION_TITLE = "新对话";

export function titleFromFirstUserMessage(question: string): string {
  const q = (question || "").trim();
  if (!q) {
    return NEW_CONVERSATION_TITLE;
  }
  return q.length > 20 ? `${q.slice(0, 20)}…` : q;
}
