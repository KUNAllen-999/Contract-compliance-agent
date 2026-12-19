"""RAG 共用模组：chunk、format_context、Pinecone/Gemini 初始化、embed、BM25 Hybrid。

供 rag_graph、rag_ingest、streamlit_app 使用，避免重复实作。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from google import genai
from google.genai import types
from pinecone import Pinecone


from llm_client import _normalize_ollama_base_url

# 模组载入时 load 一次；后续 os.getenv 直接读 process env，避免每次呼叫重跑 dotenv。
load_dotenv()


class _EmbeddingItem:
    def __init__(self, values: list[float]):
        self.values = values


class _EmbeddingResponse:
    def __init__(self, embeddings: list[_EmbeddingItem]):
        self.embeddings = embeddings


class OllamaEmbeddingAdapter:
    """Adapter that mimics Gemini embed response shape via Ollama OpenAI API."""

    _is_ollama_embedding_adapter = True

    def __init__(self, *, base_url: str, api_key: str = "ollama", timeout_sec: float = 240.0):
        from openai import OpenAI

        self._client = OpenAI(
            base_url=_normalize_ollama_base_url(base_url),
            api_key=api_key,
            timeout=timeout_sec,
        )

    @property
    def models(self) -> Any:
        return self

    def embed_content(self, *, model: str, contents: str | list[str], config: Any = None) -> _EmbeddingResponse:
        inputs = contents if isinstance(contents, list) else [contents]
        resp = self._client.embeddings.create(model=model, input=inputs)
        return _EmbeddingResponse([_EmbeddingItem(list(item.embedding or [])) for item in resp.data])


_HEADING_PATTERN = re.compile(
    r"^(?:#+\s+|[一二三四五六七八九十百]+、|第\s*[0-9一二三四五六七八九十百]+\s*条)"
)

# 合约条文条号正则：支援中文数字及阿拉伯数字
_ARTICLE_NUM_RE = r"[一二三四五六七八九十百千万\d]+"
_ARTICLE_SPLIT_RE = re.compile(
    rf"(?m)^第\s*{_ARTICLE_NUM_RE}\s*条",
    re.UNICODE,
)
_ARTICLE_HEADER_RE = re.compile(
    rf"第\s*({_ARTICLE_NUM_RE})\s*条\s*([^\n]*)",
    re.UNICODE,
)


def chunk_contract_by_article(
    text: str,
    max_article_chars: int = 3000,
    sub_overlap: int = 200,
) -> list[str]:
    """合约专用切片：每条条款为一个完整 chunk。

    - 依「第X条」边界切分，保证条文内容不被拦腰截断
    - 前言、附件、签署栏等非条文部分各自成 chunk
    - 超长条款（> max_article_chars）再做子切片，但每段保留条款首行标题
    - 若文件不含条文结构（如纯文字合约）则自动退回 chunk_text()

    Args:
        text: 合约全文
        max_article_chars: 单一条款 chunk 字元上限（预设 3000）
        sub_overlap: 子切片 overlap（预设 200）

    Returns:
        每个元素为一个完整条款（或条款片段）的字串列表
    """
    splits = list(_ARTICLE_SPLIT_RE.finditer(text))
    if len(splits) < 2:
        # 条文数量不足，退回通用切法（如纯文字备忘录）
        return chunk_text(text)

    result: list[str] = []

    # 前言（第一条之前的文字）
    preamble = text[: splits[0].start()].strip()
    if preamble:
        # 前言可能包含合约基本资讯，一律完整保留
        result.append(preamble)

    # 逐条处理
    for i, match in enumerate(splits):
        start = match.start()
        end = splits[i + 1].start() if i + 1 < len(splits) else len(text)
        article_text = text[start:end].strip()
        if not article_text:
            continue

        if len(article_text) <= max_article_chars:
            result.append(article_text)
        else:
            # 超长条款：子切片，每段都带条款标题
            hm = _ARTICLE_HEADER_RE.match(article_text)
            header = hm.group(0).strip() if hm else article_text.splitlines()[0].strip()

            pos = 0
            first_piece = True
            while pos < len(article_text):
                end_pos = min(len(article_text), pos + max_article_chars)
                piece = article_text[pos:end_pos].strip()
                if piece:
                    if not first_piece:
                        piece = f"{header}（续）\n{piece}"
                    result.append(piece)
                    first_piece = False
                if end_pos >= len(article_text):
                    break
                pos = max(0, end_pos - sub_overlap)

    return [r for r in result if r.strip()]


def is_contract_text(text: str, min_articles: int = 3) -> bool:
    """判断文字是否为合约格式（含足够数量的条文标号）。"""
    return len(_ARTICLE_SPLIT_RE.findall(text)) >= min_articles


def chunk_text(text: str, *, chunk_size: int = 1500, overlap: int = 200) -> list[str]:
    """先依段落/标题/合约条款切大区块，再在区块内做长度切片。

    针对合约文件：`第X条`、`## 一、`、`一、` 皆视为区块边界，
    避免条款内容跨越 chunk 被拆散；若条款长度超过 chunk_size，
    续段会补上条款首行让语意脉络不遗失。
    """
    cleaned = "\n".join(line.rstrip() for line in text.splitlines()).strip()
    if not cleaned:
        return []
    if chunk_size <= overlap:
        raise ValueError("chunk_size 必须大于 overlap")

    # 条款标记若出现在段落中间（没有空行），强制在其前方插入空行以独立成段
    normalized = re.sub(
        r"(?<=\n)(?=\s*(?:第\s*[0-9一二三四五六七八九十百]+\s*条|[一二三四五六七八九十百]+、|#+\s+))",
        "\n",
        cleaned,
    )

    raw_blocks = re.split(r"\n\s*\n+", normalized)
    blocks: list[str] = []
    current: list[str] = []

    for block in raw_blocks:
        block = block.strip()
        if not block:
            continue
        lines = block.splitlines()
        first_line = lines[0].strip() if lines else ""
        if _HEADING_PATTERN.match(first_line) and current:
            blocks.append("\n".join(current).strip())
            current = [block]
        else:
            current.append(block)
    if current:
        blocks.append("\n".join(current).strip())

    chunks_out: list[str] = []
    for blk in blocks:
        if len(blk) <= chunk_size:
            chunks_out.append(blk)
            continue
        first_line = blk.splitlines()[0].strip()
        has_header = bool(_HEADING_PATTERN.match(first_line))
        start = 0
        first_piece = True
        while start < len(blk):
            end = min(len(blk), start + chunk_size)
            piece = blk[start:end].strip()
            if piece:
                if has_header and not first_piece:
                    piece = f"{first_line}（续）\n{piece}"
                chunks_out.append(piece)
                first_piece = False
            if end >= len(blk):
                break
            start = max(0, end - overlap)

    return chunks_out


def stable_id(source: str, chunk_index: int, text: str) -> str:
    """产生稳定的 chunk id（同 source+index+text 必得同 id）。"""
    h = hashlib.sha256()
    h.update(source.encode("utf-8"))
    h.update(b"\n")
    h.update(str(chunk_index).encode("utf-8"))
    h.update(b"\n")
    h.update(text.encode("utf-8"))
    return h.hexdigest()[:32]


def format_context(matches: list[dict[str, Any]]) -> tuple[str, list[str], list[dict[str, Any]]]:
    """将 Pinecone 检索结果转成 context 字串、sources 列表、cleaned chunks。"""
    blocks: list[str] = []
    sources: list[str] = []
    cleaned: list[dict[str, Any]] = []

    for m in matches:
        md = m.get("metadata") or {}
        source = md.get("source", "unknown")
        chunk_index = md.get("chunk_index", "?")
        text = (md.get("text") or "").strip()
        if not text:
            continue
        tag = f"{source}#chunk{chunk_index}"
        sources.append(tag)
        blocks.append(f"[{tag}]\n{text}")
        cleaned.append({"tag": tag, "text": text})

    return ("\n\n---\n\n".join(blocks), sources, cleaned)


def get_clients_and_index() -> tuple[Any, Any, Any, int, str, str, str]:
    """初始化 chat client + embed client + Pinecone index。
    回传 (chat_client, embed_client, index, dim, llm_model, embed_model, index_name)。
    embed_client 可由 EMBEDDING_PROVIDER 切换（gemini / ollama）。
    """
    from llm_client import get_chat_client_and_model

    pinecone_api_key = os.getenv("PINECONE_API_KEY")
    index_name = os.getenv("PINECONE_INDEX", "agent-index")
    embedding_provider = os.getenv("EMBEDDING_PROVIDER", "gemini").strip().lower() or "gemini"
    google_api_key = os.getenv("GOOGLE_API_KEY")
    dim_env = os.getenv("EMBED_DIM")

    if not pinecone_api_key:
        raise RuntimeError("缺少环境变数 PINECONE_API_KEY（请放在 .env）")

    chat_client, llm_model = get_chat_client_and_model()

    if embedding_provider == "ollama":
        embed_model = os.getenv("OLLAMA_EMBED_MODEL", "snowflake-arctic-embed2:568m")
        ollama_base_url = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
        ollama_api_key = os.getenv("OLLAMA_API_KEY", "ollama")
        timeout_sec = float(os.getenv("OLLAMA_TIMEOUT_SEC", "240").strip() or "240")
        embed_client = OllamaEmbeddingAdapter(
            base_url=ollama_base_url,
            api_key=ollama_api_key,
            timeout_sec=timeout_sec,
        )
    else:
        if not google_api_key:
            raise RuntimeError("缺少环境变数 GOOGLE_API_KEY（请放在 .env）")
        embed_model = os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-001")
        # 以 httpx_options.timeout 绑定 embed 呼叫逾时，避免 Gemini API hang 拖死整个 RAG 流程
        try:
            gemini_timeout_sec = float(os.getenv("GEMINI_EMBED_TIMEOUT_SEC", "60") or "60")
        except ValueError:
            gemini_timeout_sec = 60.0
        try:
            embed_client = genai.Client(
                api_key=google_api_key,
                http_options=types.HttpOptions(timeout=int(gemini_timeout_sec * 1000)),  # ms
            )
        except Exception:
            # 某些 genai 版本 HttpOptions 栏位不同；退回不带 timeout，并留 log
            import logging as _logging
            _logging.getLogger(__name__).warning(
                "genai.Client 不支援 HttpOptions.timeout，fallback 无 timeout；"
                "建议升级 google-genai 以启用 embedding timeout",
            )
            embed_client = genai.Client(api_key=google_api_key)

    pc = Pinecone(api_key=pinecone_api_key)

    existing = {i["name"] for i in pc.list_indexes().get("indexes", [])}
    if index_name not in existing:
        raise RuntimeError(f'Pinecone index "{index_name}" 不存在（请先建立 index 或改 PINECONE_INDEX）')

    index_info: dict[str, Any] = pc.describe_index(index_name)  # type: ignore[assignment]
    raw_dim = index_info.get("dimension")
    if raw_dim is None:
        raise RuntimeError("Pinecone index 描述中没有 dimension 栏位")
    index_dim = int(raw_dim)
    if dim_env:
        dim = int(dim_env)
        if dim != index_dim:
            raise RuntimeError(f"EMBED_DIM={dim} 与 Pinecone index 维度 {index_dim} 不一致，请修正后再执行。")
    else:
        dim = index_dim

    if embedding_provider == "ollama":
        probe_res = embed_client.models.embed_content(model=embed_model, contents="dimension probe", config=None)
        probe_embeddings = getattr(probe_res, "embeddings", None) or []
        probe_dim = len(getattr(probe_embeddings[0], "values", []) or []) if probe_embeddings else 0
        if probe_dim != dim:
            raise RuntimeError(
                f"Ollama embedding model '{embed_model}' 维度为 {probe_dim}，与 Pinecone index 维度 {dim} 不一致。"
                " 请改用相同维度模型或重建 Pinecone index。"
            )

    index = pc.Index(index_name)
    return chat_client, embed_client, index, dim, llm_model, embed_model, index_name


def embed_query(
    client: Any,
    text: str,
    *,
    model: str,
    output_dimensionality: int,
) -> list[float]:
    """单一查询的 embedding。"""
    cfg = None
    if not getattr(client, "_is_ollama_embedding_adapter", False):
        cfg = types.EmbedContentConfig(output_dimensionality=output_dimensionality)
    res = client.models.embed_content(model=model, contents=text, config=cfg)
    embeddings = getattr(res, "embeddings", None)
    if not embeddings:
        raise RuntimeError("Embedding API 回传的 embeddings 为空")
    vec = getattr(embeddings[0], "values", None)
    if vec is None:
        raise RuntimeError("Embedding API 回传的向量为空")
    return list(vec)


def embed_texts(
    client: Any,
    texts: list[str],
    *,
    model: str,
    output_dimensionality: int,
    batch_size: int = 16,
    batch_delay_sec: float | None = None,
    rate_limit_retry_sec: float = 60.0,
    rate_limit_max_retries: int = 5,
) -> list[list[float]]:
    """批次 embedding，适合 ingest 与上传灌入。

    若遇 Gemini 429 限流会自动重试（等待 rate_limit_retry_sec 秒后重试，最多 rate_limit_max_retries 次）。
    可设 batch_delay_sec 或环境变数 EMBED_BATCH_DELAY_SEC 在每批之间延迟，避免触发限流。
    """
    if not texts:
        return []
    delay = batch_delay_sec
    if delay is None:
        try:
            delay = float(os.getenv("EMBED_BATCH_DELAY_SEC", "0"))
        except (TypeError, ValueError):
            delay = 0.0
    vectors: list[list[float]] = []
    cfg = None
    if not getattr(client, "_is_ollama_embedding_adapter", False):
        cfg = types.EmbedContentConfig(output_dimensionality=output_dimensionality)
    for i in range(0, len(texts), batch_size):
        batch = texts[i : i + batch_size]
        for attempt in range(rate_limit_max_retries):
            try:
                res = client.models.embed_content(model=model, contents=batch, config=cfg)
                vectors.extend([list(e.values) for e in res.embeddings])
                break
            except Exception as e:
                err_str = str(e).upper()
                if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                    if attempt < rate_limit_max_retries - 1:
                        time.sleep(rate_limit_retry_sec)
                        continue
                raise
        if delay > 0 and i + batch_size < len(texts):
            time.sleep(delay)
    return vectors


# ---------- BM25 Hybrid（向量 + 关键字检索）---------

def get_bm25_corpus_path() -> Path:
    """BM25 语料档路径，可由环境变数 BM25_CORPUS_PATH 覆写。"""
    p = os.getenv("BM25_CORPUS_PATH", "bm25_corpus.json")
    return Path(p)


def _char_tokenize(text: str) -> list[str]:
    """旧版后援：中文逐字、英文/数字成词。"""
    tokens: list[str] = []
    buf = ""
    for c in text:
        if c.isalnum() or c in "._-":
            buf += c
        else:
            if buf:
                tokens.append(buf)
                buf = ""
            if c.strip():
                tokens.append(c)
    if buf:
        tokens.append(buf)
    return tokens


_JIEBA_MODULE: Any = None
_JIEBA_IMPORT_FAILED = False

# 合约／法条常见多字术语，避免 jieba 预设辞典把它们拆碎
# （jieba 的通用辞典不含许多台湾法律专业词汇）
_LEGAL_TERMS: tuple[str, ...] = (
    # 契约常见条款词
    "保密义务", "保密期间", "机密资讯", "营业秘密", "智慧财产权",
    "着作财产权", "专利权", "商标权", "着作权",
    "违约责任", "违约金", "惩罚性违约金", "损害赔偿", "损害赔偿责任",
    "履约保证金", "押标金", "权利金", "授权金",
    "连带责任", "连带保证", "瑕疵担保", "瑕疵责任",
    "不可抗力", "解除契约", "终止契约", "解除条件",
    "管辖法院", "准据法", "仲裁条款", "争议解决",
    "付款条件", "交货期限", "验收标准", "验收程序",
    "退款机制", "退货机制",
    # 法律／法规
    "政府采购法", "消费者保护法", "个人资料保护法", "个资法",
    "公平交易法", "公司法", "劳动基准法", "劳基法",
    "民事诉讼法", "强制执行法", "仲裁法",
    "着作权法", "专利法", "商标法",
    # 争议／救济
    "违反契约", "契约终止", "定型化契约", "第三人利益契约",
    "债务不履行", "给付不能", "给付迟延", "不完全给付",
    "情事变更", "诚实信用原则",
)


def _apply_legal_userdict(jieba_mod: Any) -> None:
    """将合约／法律术语加入 jieba 辞典，避免被切碎。

    额外可由 `BM25_JIEBA_USERDICT` 指向使用者自订 dict 档（每行一个词，格式见 jieba docs）。
    """
    for term in _LEGAL_TERMS:
        try:
            jieba_mod.add_word(term)
        except Exception:  # pragma: no cover
            pass
    user_dict = os.getenv("BM25_JIEBA_USERDICT", "").strip()
    if user_dict:
        try:
            jieba_mod.load_userdict(user_dict)
        except Exception as e:  # pragma: no cover
            import logging as _logging

            _logging.getLogger(__name__).warning(
                "Failed to load BM25_JIEBA_USERDICT=%r: %s", user_dict, e
            )


def _get_jieba() -> Any | None:
    """Lazy 载入 jieba；若未安装回传 None（只警告一次）。"""
    global _JIEBA_MODULE, _JIEBA_IMPORT_FAILED
    if _JIEBA_MODULE is not None:
        return _JIEBA_MODULE
    if _JIEBA_IMPORT_FAILED:
        return None
    try:
        import jieba  # type: ignore

        # 关闭 jieba 初始化讯息，避免 Streamlit/测试输出污染
        jieba.setLogLevel(40)  # logging.ERROR
        _apply_legal_userdict(jieba)
        _JIEBA_MODULE = jieba
        return jieba
    except Exception as e:  # pragma: no cover - 仅在缺套件时触发
        _JIEBA_IMPORT_FAILED = True
        import logging as _logging

        _logging.getLogger(__name__).warning(
            "jieba not available, BM25 fall back to char tokenizer: %s", e
        )
        return None


def _bm25_tokenize(text: str) -> list[str]:
    """BM25 用分词：预设 jieba（中文词级匹配），`BM25_TOKENIZER=char` 可切回逐字模式。

    词级分词比逐字好的情境：
    - 「管辖法院」「违约责任」「智慧财产权」等多字术语可整词命中
    - 避免高频单字（的/之/与）稀释相关性
    """
    if not text or not text.strip():
        return []

    mode = os.getenv("BM25_TOKENIZER", "jieba").strip().lower()
    if mode == "char":
        return _char_tokenize(text)

    jieba = _get_jieba()
    if jieba is None:
        return _char_tokenize(text)

    tokens: list[str] = []
    for tok in jieba.lcut(text, cut_all=False, HMM=True):
        tok = tok.strip()
        if not tok:
            continue
        # 跳过纯标点
        if not any(c.isalnum() or _is_cjk(c) for c in tok):
            continue
        tokens.append(tok.lower() if tok.isascii() else tok)
    return tokens


def _is_cjk(c: str) -> bool:
    return "\u4e00" <= c <= "\u9fff"


def _bm25_lock_path() -> Path:
    """BM25 语料的 lock file 路径（同目录，后缀 .lock）。"""
    p = get_bm25_corpus_path()
    return p.with_suffix(p.suffix + ".lock") if p.suffix else p.with_name(p.name + ".lock")


class _BM25CorpusLock:
    """跨进程档案锁。Linux 用 fcntl.flock；Windows 退化为无锁（只印 warning）。

    append/save 都应在此 lock 内操作，避免并发写入互相覆盖。
    """

    def __init__(self) -> None:
        self._fd = None

    def __enter__(self):
        try:
            import fcntl  # POSIX-only
        except ImportError:
            import logging
            logging.getLogger(__name__).warning(
                "fcntl unavailable (non-POSIX); BM25 corpus write is NOT atomic across processes"
            )
            return self
        lock_path = _bm25_lock_path()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        # 以 append 模式开档，避免 truncate lock file（它只是 lock holder）
        self._fd = open(lock_path, "a+")
        fcntl.flock(self._fd.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._fd is not None:
            try:
                import fcntl
                fcntl.flock(self._fd.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                self._fd.close()
            except Exception:
                pass
            self._fd = None
        return False


def load_bm25_corpus() -> list[dict[str, Any]]:
    """载入 BM25 语料：每笔为 {id, text, source, chunk_index, chat_id}。无档或空则回传 []。"""
    path = get_bm25_corpus_path()
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return []
    if not isinstance(data, list):
        return []
    return [c for c in data if isinstance(c, dict) and c.get("id") and c.get("text") is not None]


def _atomic_write_json(path: Path, payload: Any) -> None:
    """同目录写 tmp → os.replace，避免读者读到半截档案。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=0)
    os.replace(tmp, path)


def save_bm25_corpus(chunks: list[dict[str, Any]]) -> None:
    """覆写写入 BM25 语料档。每笔应含 id, text, source, chunk_index，可选 chat_id。

    并发安全：以 fcntl.flock 锁同目录的 .lock 档 + atomic replace。
    """
    path = get_bm25_corpus_path()
    out = []
    for c in chunks:
        out.append({
            "id": str(c.get("id", "")),
            "text": str(c.get("text", "")),
            "source": str(c.get("source", "")),
            "chunk_index": int(c.get("chunk_index", 0)),
            "chat_id": c.get("chat_id"),
        })
    with _BM25CorpusLock():
        _atomic_write_json(path, out)


def delete_source_from_bm25(source: str, chat_id: str | None = None) -> list[str]:
    """从 BM25 语料中移除指定 source 的所有 chunks。
    回传被移除的 vector id 列表（供后续从 Pinecone 删除）。"""
    corpus = load_bm25_corpus()
    removed_ids: list[str] = []
    remaining: list[dict[str, Any]] = []
    for c in corpus:
        is_match = (
            c.get("source") == source
            and (chat_id is None or c.get("chat_id") == chat_id)
        )
        if is_match:
            vid = str(c.get("id", ""))
            if vid:
                removed_ids.append(vid)
        else:
            remaining.append(c)
    if removed_ids:
        save_bm25_corpus(remaining)
    return removed_ids


def append_bm25_corpus(chunks: list[dict[str, Any]]) -> None:
    """将新 chunks 追加至 BM25 语料档。并发安全：load→append→save 全部在 flock 内。"""
    with _BM25CorpusLock():
        existing = load_bm25_corpus()
        for c in chunks:
            existing.append({
                "id": str(c.get("id", "")),
                "text": str(c.get("text", "")),
                "source": str(c.get("source", "")),
                "chunk_index": int(c.get("chunk_index", 0)),
                "chat_id": c.get("chat_id"),
            })
        out = [
            {
                "id": str(c.get("id", "")),
                "text": str(c.get("text", "")),
                "source": str(c.get("source", "")),
                "chunk_index": int(c.get("chunk_index", 0)),
                "chat_id": c.get("chat_id"),
            }
            for c in existing
        ]
        _atomic_write_json(get_bm25_corpus_path(), out)


def build_bm25_index(corpus: list[dict[str, Any]]):
    """依语料建 BM25 索引。回传 (bm25, tokenized_corpus, corpus_by_id)。corpus 为空则回传 (None, [], {})。"""
    if not corpus:
        return None, [], {}
    try:
        from rank_bm25 import BM25Okapi
    except ImportError:
        return None, [], {c["id"]: c for c in corpus}
    tokenized = [_bm25_tokenize(c.get("text") or "") for c in corpus]
    bm25 = BM25Okapi(tokenized)
    corpus_by_id = {c["id"]: c for c in corpus}
    return bm25, tokenized, corpus_by_id


def bm25_search(
    bm25,
    corpus: list[dict[str, Any]],
    query: str,
    top_k: int = 20,
    filter_chat_id: str | None = None,
) -> list[tuple[str, float]]:
    """BM25 检索，回传 [(chunk_id, score), ...]。filter_chat_id 若设定则只保留该 chat 的 chunk。"""
    if bm25 is None or not corpus or not (query or "").strip():
        return []
    import numpy as np
    query_tokens = _bm25_tokenize(query.strip())
    if not query_tokens:
        return []
    scores = bm25.get_scores(query_tokens)
    indices = np.argsort(scores)[::-1]
    out: list[tuple[str, float]] = []
    for i in indices:
        if scores[i] <= 0:
            break
        c = corpus[i]
        cid = c.get("id")
        if not cid:
            continue
        if filter_chat_id is not None:
            if c.get("chat_id") != filter_chat_id:
                continue
        out.append((cid, float(scores[i])))
        if len(out) >= top_k:
            break
    return out


def merge_hybrid_rrf(
    vector_matches: list[dict[str, Any]],
    bm25_id_scores: list[tuple[str, float]],
    corpus_by_id: dict[str, dict[str, Any]],
    k: int = 60,
) -> list[dict[str, Any]]:
    """RRF 合并向量与 BM25 结果。回传与 Pinecone 相同结构：{id, score, metadata: {text, source, chunk_index}}。"""
    rrf_scores: dict[str, float] = {}
    for rank, m in enumerate(vector_matches, start=1):
        mid = m.get("id")
        if not mid:
            continue
        rrf_scores[mid] = rrf_scores.get(mid, 0.0) + 1.0 / (k + rank)
    for rank, (cid, _) in enumerate(bm25_id_scores, start=1):
        rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (k + rank)
    # 依 RRF 分数排序
    ordered_ids = sorted(rrf_scores.keys(), key=lambda x: rrf_scores[x], reverse=True)
    vector_by_id = {m["id"]: m for m in vector_matches if m.get("id")}
    result: list[dict[str, Any]] = []
    for cid in ordered_ids:
        rrf = rrf_scores[cid]
        if cid in vector_by_id:
            m = vector_by_id[cid]
            meta = m.get("metadata") or {}
        else:
            meta = (corpus_by_id.get(cid) or {})
            meta = {"text": meta.get("text", ""), "source": meta.get("source", ""), "chunk_index": meta.get("chunk_index", 0)}
        result.append({"id": cid, "score": rrf, "metadata": meta})
    return result
