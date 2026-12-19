/**
 * 对齐 streamlit_app._split_answer_and_refs：内文与「**参考连结：**」之后分离。
 */
export function splitAnswerAndRefs(content: string): {
  main: string;
  refs: string | null;
} {
  if (!content || !content.includes("**参考连结：**")) {
    return { main: content || "", refs: null };
  }
  const parts = content.split("**参考连结：**", 2);
  const mainPart = (parts[0] ?? "").trim();
  const refsPart =
    parts.length > 1 ? (parts[1] ?? "").trim() || null : null;
  return { main: mainPart, refs: refsPart };
}
