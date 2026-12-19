import base64
import json
import os
from io import BytesIO
from pathlib import Path
from typing import Any

import streamlit as st
from dotenv import load_dotenv
from google import genai
from streamlit_echarts import st_echarts
from chat_service import answer_with_rag_and_log
from eval_log import is_enabled as eval_log_enabled, load_runs
from llm_client import get_chat_client_and_model
from rag_common import get_clients_and_index
from ingest_service import ingest_uploaded_files
from sources_registry import load_registry, save_registry, list_sources


def _inject_custom_css() -> None:
    """注入自订 CSS：从 assets/custom.css 读取，若无则不注入。"""
    css_path = Path(__file__).resolve().parent / "assets" / "custom.css"
    if css_path.is_file():
        st.markdown(
            f"<style>\n{css_path.read_text(encoding='utf-8')}\n</style>",
            unsafe_allow_html=True,
        )


def _split_answer_and_refs(content: str) -> tuple[str, str | None]:
    """若回答内含「**参考连结：**」区块，拆成主文与参考连结两部分，否则回传 (content, None)。"""
    if not content or "**参考连结：**" not in content:
        return (content or "", None)
    parts = content.split("**参考连结：**", 1)
    main_part = (parts[0] or "").strip()
    refs_part = (parts[1] or "").strip() if len(parts) > 1 else None
    return (main_part, refs_part if refs_part else None)


def _render_sources_expander(sources: list[str]) -> None:
    """将来源／参考连结以折叠区块显示。"""
    if not sources:
        return
    with st.expander("参考连结", expanded=False):
        for s in sources:
            st.markdown(f"- {s}")


def _render_chart_chunks(extra_or_msg: dict[str, Any] | None) -> None:
    """若有图表依据的检索片段，显示可展开区块「图表依据的检索片段（点击展开）」。"""
    if not extra_or_msg:
        return
    chart_chunks = extra_or_msg.get("chart_chunks")
    if not chart_chunks or not isinstance(chart_chunks, list):
        return
    with st.expander("图表依据的检索片段（点击展开）"):
        for c in chart_chunks:
            if isinstance(c, dict) and c.get("tag") is not None:
                st.markdown(f"**{c.get('tag', '')}**\n\n{c.get('text', '')}")
            else:
                st.markdown(str(c))


@st.cache_resource
def _cached_get_clients_and_index():
    """Streamlit 专用：快取 get_clients_and_index，避免每次重连。"""
    return get_clients_and_index()


def _render_eval_view() -> None:
    """Eval 运行记录页：读取 log、筛选、表格、展开看详情。"""
    st.markdown('<p class="eval-dashboard-head">线上验证</p>', unsafe_allow_html=True)
    st.subheader("Eval 运行记录")
    st.caption("启用后，每次问答会记录 Tool、延迟与内容，供检视与除错。")
    if not eval_log_enabled():
        st.info("请在 .env 设定 `EVAL_LOG_ENABLED=1` 并重新执行问答，才会写入记录。日志路径：`EVAL_LOG_PATH`（预设 eval_runs.jsonl）。")
    runs = load_runs(limit=500)
    if not runs:
        st.caption("尚无记录。")
        return
    # 筛选区：用 container + 小标包起来，层级更清楚
    with st.container():
        st.caption("**筛选**")
        col1, col2 = st.columns(2)
        with col1:
            tool_filter = st.selectbox(
                "Tool",
                options=["全部"] + sorted({r.get("tool_name") or "" for r in runs if r.get("tool_name")}),
                key="eval_tool_filter",
            )
        with col2:
            keyword = st.text_input("问题关键字", key="eval_keyword", placeholder="留空不筛选")
        if tool_filter and tool_filter != "全部":
            runs = [r for r in runs if r.get("tool_name") == tool_filter]
        if keyword.strip():
            runs = [r for r in runs if keyword.strip() in (r.get("question") or "")]
        st.caption(f"共 {len(runs)} 笔（显示最近 500 笔）")
    for i, r in enumerate(runs):
        ts = r.get("timestamp", "")[:19] if r.get("timestamp") else ""
        tool_name = r.get("tool_name") or ""
        lat = r.get("latency_sec")
        lat_str = f"{lat:.1f}s" if isinstance(lat, (int, float)) else ""
        q = (r.get("question") or "")[:80] + ("…" if len(r.get("question") or "") > 80 else "")
        with st.expander(f"{ts} | {tool_name} | {lat_str} | {q}"):
            st.markdown("**问题**")
            st.text(r.get("question") or "")
            st.markdown("**回答**")
            st.text_area("", value=(r.get("answer") or "")[:3000], height=120, disabled=True, key=f"eval_ans_{i}")
            st.caption(f"Tool: {tool_name} | 延迟: {lat_str} | top_k: {r.get('top_k')} | 来源数: {r.get('source_count')}")


def _render_eval_batch_view() -> None:
    """Eval 批次结果页：读取 eval/runs/*.jsonl，选 run 后显示每题问题与回答。"""
    st.markdown('<p class="eval-dashboard-head">批次评测</p>', unsafe_allow_html=True)
    st.subheader("Eval 批次结果")
    st.caption("以题集执行 `uv run python eval/run_eval.py` 后，在此选 Run 检视 Routing／Tool／延迟指标与逐题结果。")
    runs_dir = Path(os.getenv("EVAL_RUNS_DIR", "eval/runs"))
    if not runs_dir.is_dir():
        st.info(f"尚无批次结果目录：`{runs_dir}`。请先执行 `uv run python eval/run_eval.py`（可加 `--groq`）产生结果。")
        return

    results_files = sorted(runs_dir.glob("run_*_results.jsonl"), key=lambda p: p.name, reverse=True)
    if not results_files:
        st.info(f"目录 `{runs_dir}` 中没有找到 run_*_results.jsonl 档案。")
        return

    run_options = [f.stem.replace("_results", "") for f in results_files]
    selected = st.selectbox("选择一次 Eval Run", options=run_options, key="eval_batch_run")
    if not selected:
        return

    results_path = runs_dir / f"{selected}_results.jsonl"
    metrics_path = runs_dir / f"{selected}_metrics.json"
    if not results_path.exists():
        st.warning(f"找不到 {results_path}")
        return

    with st.spinner("载入 Run…"):
        results: list[dict[str, Any]] = []
        with results_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    results.append(json.loads(line))
                except json.JSONDecodeError:
                    continue

        metrics: dict[str, Any] = {}
        if metrics_path.exists():
            try:
                metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
            except Exception:
                pass

    if metrics:
        st.markdown('<p class="eval-dashboard-head">核心指标</p>', unsafe_allow_html=True)
        c1, c2, c3, c4 = st.columns(4)
        with c1:
            st.metric("总题数", metrics.get("total", 0))
        with c2:
            acc = metrics.get("routing_accuracy")
            n = metrics.get("routing_accuracy_n", 0)
            st.metric("Routing 准确率", f"{acc}%" if acc is not None else "—", f"n={n}")
        with c3:
            rate = metrics.get("tool_success_rate")
            st.metric("Tool 成功率", f"{rate}%" if rate is not None else "—")
        with c4:
            p95 = metrics.get("latency_p95_sec")
            st.metric("Latency P95", f"{p95}s" if p95 is not None else "—")
        with st.expander("📌 指标说明"):
            st.markdown("""
            - **Routing 准确率**：意图是否被正确路由到预期 Tool（有标注 expected_tool 的题目才计入）。
            - **Tool 成功率**：整次 Run 中无 exception、成功回复的题目比例。
            - **Latency P95**：单次问答延迟的 95 分位（秒），可代表「多数请求」的响应时间；与 AI 轻量化、作品完整性验证相关。
            """)

    st.divider()
    st.caption("各题结果（可展开看问题与回答；✓/✗ 表示该题是否成功，括号内为该题延迟）")
    for idx, r in enumerate(results):
        rid = r.get("id", "")
        q = (r.get("question") or "")[:60] + ("…" if len(r.get("question") or "") > 60 else "")
        pred = r.get("predicted_tool") or "—"
        exp = r.get("expected_tool") or "—"
        ok = "✓" if r.get("success") else "✗"
        lat = r.get("latency_sec")
        lat_str = f"{lat}s" if isinstance(lat, (int, float)) else "—"
        label = f"#{rid} {ok} {pred} ({lat_str}) | {q}"
        with st.expander(label):
            st.markdown("**问题**")
            st.text(r.get("question") or "")
            st.markdown("**预期 Tool / 实际 Tool**")
            st.text(f"{exp} → {pred}")
            st.markdown("**回答**")
            answer_text = r.get("answer")
            if answer_text is None or (isinstance(answer_text, str) and not answer_text.strip()):
                answer_text = "(此 run 未记录答案内容，仅有 answer_len)"
                if r.get("answer_len") is not None:
                    answer_text += f" 字数：{r.get('answer_len')}"
            st.text_area("", value=answer_text, height=180, disabled=True, key=f"batch_ans_{selected}_{idx}")
            if r.get("error"):
                st.caption(f"错误：{str(r.get('error'))[:500]}")


def main() -> None:
    st.set_page_config(
        page_title="合约／法遵审阅助理｜RAG 多工具 Agent",
        page_icon="⚖️",
        layout="centered",
        initial_sidebar_state="expanded",
    )
    _inject_custom_css()

    try:
        chat_client, embed_client, index, index_dim, _cached_llm, embed_model, index_name = _cached_get_clients_and_index()
        # 强制载入专案根目录 .env，确保侧栏与请求使用正确的 GEMINI_CHAT_MODEL
        load_dotenv(Path(__file__).resolve().parent / ".env")
        _, llm_model = get_chat_client_and_model()
    except Exception as e:
        st.error(f"初始化失败：{e}")
        st.stop()

    # 初始化多对话状态
    if "conversations" not in st.session_state:
        st.session_state.conversations = {}
    if "active_conv_id" not in st.session_state or st.session_state.active_conv_id not in st.session_state.conversations:
        first_id = "chat-1"
        st.session_state.conversations[first_id] = {"title": "新对话", "messages": []}
        st.session_state.active_conv_id = first_id

    conversations = st.session_state.conversations
    active_conv_id = st.session_state.active_conv_id
    current_conv = conversations[active_conv_id]

    with st.sidebar:
        st.markdown(
            '<p class="sidebar-brand">合约／法遵助理</p>'
            '<p class="sidebar-section-title">导览</p>',
            unsafe_allow_html=True,
        )
        view = st.radio("画面", ["对话", "Eval 运行记录", "Eval 批次结果"], key="nav_view")
        st.markdown('<p class="sidebar-section-title">连线与检索</p>', unsafe_allow_html=True)
        st.subheader("设定")
        st.caption(f"Pinecone index：`{index_name}`（dim={index_dim}）")
        st.caption(f"Chat model：`{llm_model}`")
        st.caption(f"Embed model：`{embed_model}`")
        top_k = st.slider("TOP_K", min_value=1, max_value=20, value=int(os.getenv("TOP_K", "5")), step=1)
        strict_mode = st.checkbox("严格只根据知识库回答", value=False, help="勾选时一律只依知识库回答、不经合约／法条工具。合约审阅建议不勾选以启用合约专家与法条查询。")
        # 若此对话有上传过档案，预设勾选「只搜寻此对话上传的档案」，避免参考连结／检索片段参杂其他来源
        has_uploads_here = len(list_sources(chat_id=active_conv_id)) > 0
        filter_by_chat = st.checkbox(
            "只搜寻此对话上传的档案",
            value=has_uploads_here,
            help="勾选时，参考连结与检索片段仅来自本对话上传的档案；不勾选则搜寻整个知识库。",
        )
        rag_scope_chat_id = active_conv_id if filter_by_chat else None
        with st.expander("合约审阅提示", expanded=True):
            st.caption("上传合约后可问：「请审阅这份合约的风险条款」「合约风险评估并查相关法条」，或使用下方一键审阅。")
            if st.button("一键审阅（仅知识库）", use_container_width=True, key="one_click_knowledge"):
                st.session_state["one_click_review_question"] = "请根据目前已灌入的文件做合约条款分析与风险标注，仅依文件内容、不查外部法条。"
                st.session_state["one_click_review_chat_id"] = active_conv_id
                st.rerun()
            if st.button("一键审阅（含法条查询）", use_container_width=True, key="one_click_law"):
                st.session_state["one_click_review_question"] = "请审阅这份合约的风险条款并查相关法条。"
                st.session_state["one_click_review_chat_id"] = active_conv_id
                st.rerun()

        st.divider()
        st.markdown('<p class="sidebar-section-title">对话与维护</p>', unsafe_allow_html=True)
        st.subheader("对话")
        conv_ids = list(conversations.keys())
        current_index = conv_ids.index(active_conv_id)
        selected_id = st.radio(
            "选择对话",
            options=conv_ids,
            index=current_index,
            format_func=lambda cid: conversations[cid].get("title") or "未命名对话",
        )
        if selected_id != active_conv_id:
            st.session_state.active_conv_id = selected_id
            st.rerun()

        if st.button("＋ 新对话", use_container_width=True):
            new_id = f"chat-{len(conversations) + 1}"
            conversations[new_id] = {"title": "新对话", "messages": []}
            st.session_state.active_conv_id = new_id
            st.rerun()

        if st.button("清除此对话", use_container_width=True):
            # 删除目前对话栏位本身
            if len(conversations) > 1:
                conversations.pop(active_conv_id, None)
                # 切到剩余的第一个对话
                st.session_state.active_conv_id = next(iter(conversations.keys()))
            else:
                # 若只剩一个，则重置成新的空对话
                conversations[active_conv_id] = {"title": "新对话", "messages": []}
            st.rerun()

        st.divider()
        st.markdown(
            '<div class="sidebar-danger-block">'
            '<p class="sidebar-danger-label">危险操作</p>'
            '<p class="sidebar-danger-hint">将清空向量库与来源注册表，无法复原。</p>'
            "</div>",
            unsafe_allow_html=True,
        )
        if st.button("清空资料库", type="secondary", use_container_width=True, key="btn_clear_db"):
            try:
                index.delete(delete_all=True)
                save_registry([])
                st.success("已清空向量库与来源注册表。")
            except Exception as e:
                st.error(f"清空失败：{e}")
            st.rerun()

    # 主标题；Eval 页改为情境化小标，对话页保留完整副标
    st.title("合约／法遵审阅助理")
    if view == "对话":
        st.markdown(
            '<div class="app-hero-pills" aria-label="功能摘要">'
            "<span>RAG</span><span>合约审阅</span><span>法条</span><span>图表</span><span>多轮</span>"
            "</div>"
            '<p class="app-tagline">上传灌入后提问，或由侧栏一键审阅；支援检索片段与参考连结对照。</p>',
            unsafe_allow_html=True,
        )
    elif view == "Eval 运行记录":
        st.caption("线上单次问答之执行纪录")
    elif view == "Eval 批次结果":
        st.caption("批次题集之指标与逐题结果")

    if view == "Eval 运行记录":
        _render_eval_view()
        return
    if view == "Eval 批次结果":
        _render_eval_batch_view()
        return

    if "messages" not in current_conv:
        current_conv["messages"] = []

    # 空对话时显示引导文案（强调合约审阅流程）
    if not current_conv["messages"]:
        st.info(
            "**开始方式（三步）**  \n"
            "1. 展开下方「为此对话上传并灌入文件」，上传 .pdf／.docx／.txt／.md  \n"
            "2. 按「灌入到向量库」  \n"
            "3. 于侧栏使用「一键审阅」或在下方输入问题（例：审阅合约风险条款）"
        )
        st.markdown("")

    # 整理给模型用的对话历史（只保留 role + content），传入 RAG/专家以记得上下文
    history_for_model: list[dict[str, Any]] = []
    for i, msg in enumerate(current_conv["messages"]):
        role = msg.get("role")
        content = (msg.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            history_for_model.append({"role": role, "content": content})
        with st.chat_message(msg["role"]):
            main_content, refs_content = _split_answer_and_refs(msg.get("content") or "")
            st.markdown(main_content or "(空)")
            if refs_content:
                with st.expander("参考连结", expanded=False):
                    st.markdown(refs_content)
            if msg.get("chart_image_base64"):
                try:
                    st.image(BytesIO(base64.b64decode(msg["chart_image_base64"])), use_container_width=True)
                except Exception:
                    pass
            elif msg.get("chart_option"):
                st_echarts(options=msg["chart_option"], height="400px")
            _render_chart_chunks(msg)
            if msg.get("sources"):
                _render_sources_expander(msg["sources"])
            _is_contract_tool = msg.get("tool_name") in ("contract_risk_agent", "contract_risk_with_law_search")
            if _is_contract_tool and msg.get("chunks"):
                st.caption("以下为合约风险分析，可展开检索片段对照原文。")
            if msg.get("chunks"):
                with st.expander("查看检索片段", expanded=_is_contract_tool):
                    for c in msg["chunks"]:
                        st.markdown(f"**{c['tag']}**\n\n{c['text']}")

    with st.expander("为此对话上传并灌入文件"):
        st.caption("支援 `.txt` / `.md` / `.pdf` / `.docx`。上传后按「灌入到向量库」，即可立刻用来问答。")
        uploads = st.file_uploader(
            "选择档案",
            type=["txt", "md", "pdf", "docx"],
            accept_multiple_files=True,
            key=f"uploads-{active_conv_id}",
        )
        if st.button(
            "灌入到向量库",
            use_container_width=True,
            disabled=not uploads,
            key=f"ingest-{active_conv_id}",
        ):
            try:
                with st.spinner("向量化并写入 Pinecone 中…（档案越大越久）"):
                    n = ingest_uploaded_files(
                        embed_client=embed_client,
                        index=index,
                        index_dim=index_dim,
                        embed_model=embed_model,
                        uploaded_files=list(uploads or []),
                        chat_id=active_conv_id,
                    )
                if n == 0:
                    st.warning("没有可灌入的内容（请确认档案不是空的）。")
                else:
                    st.success(f"已灌入 {n} 个 chunks，可直接在下方问答。")
            except Exception as e:
                st.error(f"灌入失败：{e}")

    question = st.chat_input("输入你的问题…")
    # 一键审阅：侧栏按钮触发后，以预设问题当作本轮使用者输入
    if question is None and st.session_state.get("one_click_review_chat_id") == active_conv_id and st.session_state.get("one_click_review_question"):
        question = st.session_state.pop("one_click_review_question", "")
        st.session_state.pop("one_click_review_chat_id", None)
    if not question:
        return

    current_conv["messages"].append({"role": "user", "content": question})
    # 第一则使用者问题时，将对话标题设为问题前 20 字
    if current_conv.get("title") == "新对话" and len(current_conv["messages"]) == 1:
        q = (question or "").strip()
        current_conv["title"] = (q[:20] + ("…" if len(q) > 20 else "")) or "新对话"
    with st.chat_message("user"):
        st.markdown(question)

    # 若上一轮已问「需要帮我生成图表吗？」，本轮使用者说要 → 直接产图
    pending_chart = current_conv.pop("pending_chart_question", None)
    if pending_chart is not None:
        with st.chat_message("assistant"):
            with st.spinner("正在生成图表…"):
                answer, sources, chunks, tool_name, extra = answer_with_rag_and_log(
                    question=question,
                    top_k=top_k,
                    history=history_for_model,
                    strict=strict_mode,
                    chat_id=active_conv_id,
                    rag_scope_chat_id=rag_scope_chat_id,
                    chart_confirmation_question=pending_chart,
                    chart_confirmation_reply=question,
                )
            main_content, refs_content = _split_answer_and_refs(answer or "")
            st.markdown(main_content or "(空回复)")
            if refs_content:
                with st.expander("参考连结", expanded=False):
                    st.markdown(refs_content)
            if extra and extra.get("chart_image_base64"):
                try:
                    st.image(BytesIO(base64.b64decode(extra["chart_image_base64"])), use_container_width=True)
                except Exception:
                    pass
            elif extra and extra.get("chart_option"):
                st_echarts(options=extra["chart_option"], height="400px")
            _render_chart_chunks(extra)
            if sources:
                _render_sources_expander(sources)
            if chunks:
                with st.expander("查看检索片段"):
                    for c in chunks:
                        st.markdown(f"**{c['tag']}**\n\n{c['text']}")
        current_conv["messages"].append({
            "role": "assistant",
            "content": answer or "(空回复)",
            "sources": sources,
            "chunks": chunks,
            "tool_name": tool_name,
            "chart_option": (extra or {}).get("chart_option"),
            "chart_image_base64": (extra or {}).get("chart_image_base64"),
            "chart_chunks": (extra or {}).get("chart_chunks"),
            "chart_sources": (extra or {}).get("chart_sources"),
        })
        return

    # 若上一轮是「知识库 vs 网路」澄清，本轮使用使用者的回复决定执行哪个 tool
    pending = current_conv.pop("pending_web_vs_rag_question", None)
    if pending is not None:
        with st.chat_message("assistant"):
            with st.spinner("依您的选择执行中…"):
                answer, sources, chunks, tool_name, extra = answer_with_rag_and_log(
                    question=question,
                    top_k=top_k,
                    history=history_for_model,
                    strict=strict_mode,
                    chat_id=active_conv_id,
                    rag_scope_chat_id=rag_scope_chat_id,
                    original_question=pending,
                    clarification_reply=question,
                )
            main_content, refs_content = _split_answer_and_refs(answer or "")
            st.markdown(main_content or "(空回复)")
            if refs_content:
                with st.expander("参考连结", expanded=False):
                    st.markdown(refs_content)
            if extra and extra.get("chart_image_base64"):
                try:
                    st.image(BytesIO(base64.b64decode(extra["chart_image_base64"])), use_container_width=True)
                except Exception:
                    pass
            elif extra and extra.get("chart_option"):
                st_echarts(options=extra["chart_option"], height="400px")
            _render_chart_chunks(extra)
            if sources:
                _render_sources_expander(sources)
            if chunks:
                with st.expander("查看检索片段"):
                    for c in chunks:
                        st.markdown(f"**{c['tag']}**\n\n{c['text']}")
        current_conv["messages"].append({
            "role": "assistant",
            "content": answer or "(空回复)",
            "sources": sources,
            "chunks": chunks,
            "tool_name": tool_name,
            "chart_option": (extra or {}).get("chart_option"),
            "chart_image_base64": (extra or {}).get("chart_image_base64"),
            "chart_chunks": (extra or {}).get("chart_chunks"),
            "chart_sources": (extra or {}).get("chart_sources"),
        })
        return

    with st.chat_message("assistant"):
        with st.spinner("检索并生成答案中…"):
            answer, sources, chunks, tool_name, extra = answer_with_rag_and_log(
                question=question,
                top_k=top_k,
                history=history_for_model,
                strict=strict_mode,
                chat_id=active_conv_id,
                rag_scope_chat_id=rag_scope_chat_id,
            )
        main_content, refs_content = _split_answer_and_refs(answer or "")
        st.markdown(main_content or "(空回复)")
        if refs_content:
            with st.expander("参考连结", expanded=False):
                st.markdown(refs_content)
        if extra and extra.get("chart_image_base64"):
            try:
                st.image(BytesIO(base64.b64decode(extra["chart_image_base64"])), use_container_width=True)
            except Exception:
                pass
        elif extra and extra.get("chart_option"):
            st_echarts(options=extra["chart_option"], height="400px")
        _render_chart_chunks(extra)
        if sources:
            _render_sources_expander(sources)
        _contract_tool = tool_name in ("contract_risk_agent", "contract_risk_with_law_search")
        if _contract_tool and chunks:
            st.caption("以下为合约风险分析，可展开检索片段对照原文。")
        if chunks:
            with st.expander("查看检索片段", expanded=_contract_tool):
                for c in chunks:
                    st.markdown(f"**{c['tag']}**\n\n{c['text']}")

    # 若本轮是「意图模糊」追问，下一轮要带 original_question + clarification_reply
    if tool_name == "ask_web_vs_rag":
        current_conv["pending_web_vs_rag_question"] = question
    # 若本轮是「分析并询问是否产图」，下一轮使用者说「要」时会走 chart_confirmation 产图
    if tool_name == "analyze_and_chart" and extra and extra.get("asked_chart_confirmation"):
        current_conv["pending_chart_question"] = extra.get("chart_query") or question

    current_conv["messages"].append({
        "role": "assistant",
        "content": answer or "(空回复)",
        "sources": sources,
        "chunks": chunks,
        "tool_name": tool_name,
        "chart_option": (extra or {}).get("chart_option"),
        "chart_image_base64": (extra or {}).get("chart_image_base64"),
        "chart_chunks": (extra or {}).get("chart_chunks"),
        "chart_sources": (extra or {}).get("chart_sources"),
    })


if __name__ == "__main__":
    main()

