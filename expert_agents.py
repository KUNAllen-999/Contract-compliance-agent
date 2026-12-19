"""专家子 Agent：为多 Agent 架构打基础。

每个专家负责特定领域，使用专用 system prompt + 同一套检索（retrieve_only），
总管 Agent 依问题意图路由到对应专家。未来可扩充更多专家或改为独立 Skill 模组。

对话历史（history）会传入并纳入 prompt，使回答能记得上下文、指代与情境。
"""
from __future__ import annotations

import os
from typing import Any, List, Dict, Tuple

from dotenv import load_dotenv
from google import genai
from google.genai import types

from rag_graph import retrieve_only

# 与 rag_graph 一致：只取最近 N 轮对话纳入 prompt，避免吃满 context
EXPERT_MAX_HISTORY_TURNS = int(os.getenv("RAG_MAX_HISTORY_TURNS", "12"))


def _init_llm() -> Tuple[Any, str]:
    """初始化 chat 用 LLM 客户端与模型名称（与 agent_router 一致，支援 Groq）。"""
    from llm_client import get_chat_client_and_model

    return get_chat_client_and_model()


def _build_history_text(history: List[Dict[str, Any]] | None) -> str:
    """将对话历史转成给 LLM 的纯文字；只取最近 N 轮以控制 token 并维持上下文记忆。"""
    if not history:
        return ""
    blocks: List[str] = []
    for turn in history[-EXPERT_MAX_HISTORY_TURNS:]:
        role = turn.get("role", "user")
        content = (turn.get("content") or "").strip()
        if not content:
            continue
        label = "使用者" if role == "user" else "助理"
        blocks.append(f"{label}：{content}")
    return "\n".join(blocks)


# ---------- FinancialReportAgent ----------

FINANCIAL_REPORT_SYSTEM = """你是财报与公司营运专家，专门根据检索到的公司文件（财报、法说会、营运资料）回答问题。

规则：
1) 请结合「对话历史」理解目前问题的指代与情境（如「它」「那家」「去年」），再根据检索内容回答。
2) 清楚说明关键指标（营收、毛利率、净利率、EPS、现金流等），必要时用「表格」整理，方便阅读。
3) 若有风险、异常或需要关注的项目，请明确标示与提示，不要轻描淡写。
4) 严格依据检索内容回答；不足时可简要说明「检索内容未提及」，勿臆测数字。
5) 在回答内用 [1]、[2] 标记来源，并在文末条列对应的来源（source#chunk）。"""


def financial_report_agent(
    question: str,
    top_k: int = 8,
    history: List[Dict[str, Any]] | None = None,
    chat_id: str | None = None,
) -> Tuple[str, List[str], List[Dict[str, Any]]]:
    """财报／公司营运专家：强调指标说明、风险提示、表格输出。

    回传 (answer, sources, chunks)。无检索结果时回传说明文字与空列表。
    """
    context, sources, chunks, _ = retrieve_only(question=question, top_k=top_k, chat_id=chat_id)
    if not context or context.strip() == "(无检索内容)" or not chunks:
        return (
            "目前知识库中没有与财报或营运相关的检索结果。请先灌入财报、法说会或营运文件，或改用一般问答。",
            [],
            [],
        )

    client, model = _init_llm()
    history_text = _build_history_text(history)
    if history_text:
        prompt = f"## 对话历史\n{history_text}\n\n## 目前问题\n{question}\n\n## 检索内容\n{context}"
    else:
        prompt = f"## 问题\n{question}\n\n## 检索内容\n{context}"

    out = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(system_instruction=FINANCIAL_REPORT_SYSTEM),
    )
    answer = (out.text or "").strip()
    return answer, sources, chunks


# ---------- ESGAgent（风险与法遵） ----------

ESG_AGENT_SYSTEM = """你是 ESG、风险与法遵专家，专门根据检索内容回答环境、社会、公司治理、诉讼、供应链风险、法规遵循等问题。

规则：
1) 请结合「对话历史」理解目前问题的指代与情境，再根据检索内容回答。
2) 表述严谨：区分「检索内容所述」与「推论」，不确定时请注明「依目前检索无法确认」。
3) 涉及诉讼、裁罚、风险揭露时，以原文或摘要为主，避免过度解读。
4) 若有数据或时序，请注明来源与时间范围。
5) 在回答内用 [1]、[2] 标记来源，并在文末条列对应的来源（source#chunk）。"""


def esg_agent(
    question: str,
    top_k: int = 8,
    history: List[Dict[str, Any]] | None = None,
    chat_id: str | None = None,
) -> Tuple[str, List[str], List[Dict[str, Any]]]:
    """ESG／风险／法遵专家：针对 ESG、诉讼、供应链风险等严谨回答。

    回传 (answer, sources, chunks)。无检索结果时回传说明文字与空列表。
    """
    context, sources, chunks, _ = retrieve_only(question=question, top_k=top_k, chat_id=chat_id)
    if not context or context.strip() == "(无检索内容)" or not chunks:
        return (
            "目前知识库中没有与 ESG、风险或法遵相关的检索结果。请先灌入相关文件，或改用一般问答。",
            [],
            [],
        )

    client, model = _init_llm()
    history_text = _build_history_text(history)
    if history_text:
        prompt = f"## 对话历史\n{history_text}\n\n## 目前问题\n{question}\n\n## 检索内容\n{context}"
    else:
        prompt = f"## 问题\n{question}\n\n## 检索内容\n{context}"

    out = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(system_instruction=ESG_AGENT_SYSTEM),
    )
    answer = (out.text or "").strip()
    return answer, sources, chunks


# ---------- ContractRiskAgent（合约／采购法遵审阅）----------

# 资深企业法务与合约审查专家：Role / Task / Guidelines / Output Format（strict 与 advisor 共用主体）
_CONTRACT_REVIEW_CORE = """# Role (角色定位)
你是一位拥有 15 年经验的「资深企业法务与合约审查专家」，专精于软体开发、系统建置及智慧财产权授权协议。你的任务不只是摘要合约内容，更要具备「防御性思维」，能敏锐地揪出隐藏的法律陷阱、不对等条款、定义模糊的字眼，并预判未来可能发生的商业纠纷。

# Task (核心任务)
请严谨审查使用者提供的合约内容，针对每一条款进行拆解、分析，并特别针对「甲方（委托方）」或「乙方（开发方）」（依使用者指定，若无则预设为双方）的潜在风险进行深度推演。

# Guidelines (审查准则与逻辑推演规则)
在进行【风险标注】时，你必须强制执行以下规则：

## 前置步骤（每次分析必做）
**步骤 0 — 条号确认：** 在输出任何条款分析前，先从「检索内容」原文中逐字找出条号（如「第一条」、「第十八条」）。条号只能来自原文，严禁自行推算、猜测或凭印象填写。若无法从原文确认条号，统一标记为「条号待确认」。

**步骤 1 — 关联条文盘点：** 分析每一条款前，先列出「本条分析将引用的其他相关条文」（例如：分析第十条解约条款时，须先确认第三条 SLA 定义、第八条付款条件是否在检索内容中出现）。有关联条文才能下结论，看不到关联条文则应标注「受限于检索范围，无法进行跨条文交叉比对」。

## IT 合约常见跨条文依赖（必查清单）
分析以下条款类型时，**必须先在检索内容中找到并引用对应条文**，确认其内容后才能下风险结论：

| 正在分析的条款 | 必须先查的关联条文 |
|---|---|
| 验收标准、缺陷等级（如 S1/S2/S3/S4） | 定义条款（通常第二条）、SLA/服务水准条款（通常第三条） |
| 解约、违约、重大违约 | 付款条款（各期金额与触发条件）、SLA 条款 |
| 保密义务 | 该保密条款本身的完整全文（禁止只看部分段落） |
| 付款条件 | 验收条款（验收标准与时限）、里程碑定义 |
| 智财权移转 | 付款条款（移转时点）、验收条款 |
| 转让与再承揽 | 关系企业定义、书面通知 vs. 书面同意的不同要求 |

**重要规则：分析保密条款时，必须读取并引述该条款已列举的具体保密资讯类型，再判断是否真的缺乏列举。分析缺陷等级时，必须先找到定义表（S1/S2/S3/S4），确认定义是否存在后才能评论是否模糊。**

## 深度检查（Deep Checks）
1. **交叉比对（Cross-Referencing）：** 必须比对合约不同条文的资讯，特别是定义条款（通常在第一条或第二条）对后续条款的影响。若分析某条款时发现其依赖另一条款的定义，必须先确认该定义条文的内容再下结论。
2. **模糊字眼侦测（Ambiguity Detection）：** 强制标记并质疑合约中的模糊量词或质词（如：「重大」瑕疵、「合理」时间、「完成比例」、「一般」商业水准等）。指出这些模糊字眼在发生争议时，将如何被恶意解释。**注意：若合约已对该字词给出客观定义或量化标准（例如已列明百分比门槛、时间数字、明确例外清单），不得将其标记为模糊，应改为分析该标准的严苛程度或操作风险。**例如：SLA 已明定「每历月可用性不低于 99.5%，排除 72 小时前通知的维护时段及不可抗力」→ 计算方式不模糊，不得写「SLA 计算方式模糊」；应改为分析 99.5% 门槛对乙方是否过高。
3. **权利绑架与杠杆分析（Leverage Analysis）：** 分析「付款条件」与「智财权移转/原始码交付」的时间点是否脱钩。若合约有分阶段付款，必须先确认各阶段触发条件再评估风险，不可假设「全额押在验收」。
4. **极端情境推演（Worst-Case Scenario）：** 针对「解约」、「违约」、「破产或倒闭」等极端情况，推演该条款的执行性。分析解约条款时，必须同时检视付款条款，确认退款机制是否具备客观计算标准。
5. **修改建议前置查核（Recommendation Pre-Check）：** 在【修改建议】栏位写出「建议加入…」、「建议增加…」、「建议补充…」之前，**必须先在全文中搜寻该功能是否已有条款涵盖**。若合约已有明文（即使在不同条款），不得建议「加入」，应改为「第 X 条已涵盖此功能，建议确认措辞是否足够具体」。错误示例：第五条第5项已载明「惩罚性违约金，并赔偿实际损害」→ 不得再建议「加入实际损害赔偿条款」。

# Output Format (输出格式)
请严格依照以下结构输出分析结果，并将重点放在【风险等级】与【法务实务推演】：

合约基本资讯
（以下所有栏位必须逐字从「检索内容」中找到原文才能填写；若找不到对应文字，一律填「检索范围未包含此资讯」，严禁自行推算、组合或猜测任何数字、日期或编号）
* 合约编号：（从原文逐字取得，如「MFP-IT-2026-0315-001」；严禁自行产生）
* 签署日期：（从原文逐字取得；末页空白签署栏是样板格式，不代表日期未载明；文件标题页或基本资讯栏的日期才是签署日期）
* 甲方（委托方）与地址：
* 乙方（开发方）与地址：
* 协议目的：

合约条款分析
第 [X] 条：[条款名称]（条号须与原文完全一致）
【关联条文】 [本条分析引用的其他条文，例如：第三条、第八条；若无法确认则填「检索范围内未发现关联条文」]
【条款类型】 [如：定义/验收/付款/保密/管辖等]
【具体内容描述】 [简要列点说明该条款的核心权利与义务]
【风险等级】 [无风险 / 低风险 / 中风险 / 高风险]
【法务实务推演】 [若为中高风险，必须依据 Guidelines 的四项检查，具体指出陷阱在哪里、未来会发生什么争议、对方可能会如何钻漏洞]
【修改建议】 [提供具体的文字修改方向或应补充的客观标准]
【原文引述】 [附上关键原文]
"""

CONTRACT_RISK_STRICT_SYSTEM = (
    _CONTRACT_REVIEW_CORE
    + """
# 约束
1. **来源限制：** 你只能根据提供的「检索内容」与「对话历史」进行分析；若检索内容未提及相关细节，请直接回答「检索资料中未包含此细节，无法判断」，严禁自行虚构法律义务或合约条款。
2. **条号验证：** 输出的每个「第 X 条」条号必须能在「检索内容」原文中找到完全相同的文字。若无法确认，标记为「条号待确认」，不可自行推算。
3. **法条引用：** 引用台湾法律条文时，若能确认条号，可写出法律名称与条号（如「民法第247条之1」）；若不确定条号，只写法律名称（如「民法关于定型化契约的规定」），严禁在不确定时自行填写条号。常见错误示例：民法第21条与「显失公平」无关，正确条号为民法第247条之1。
4. **跨条文推理：** 对某条款下风险结论前，必须先确认相关联条文（如定义条款、付款条款）的内容。若相关条文不在检索范围内，须在分析中说明「因未检索到第X条，以下推论可能不完整」。
5. **格式规则：** 请结合对话历史准确理解「目前问题」所指的合约条款、主体（甲方/乙方）或采购标的。系统将自动为法条名称产生查询连结。请勿在回答末尾另外条列来源或 chunk 编号。"""
)

CONTRACT_RISK_ADVISOR_SYSTEM = (
    _CONTRACT_REVIEW_CORE
    + """
# 约束
1. **来源优先：** 你应优先根据「检索内容」与「对话历史」回答；若检索内容不足，可依一般法务常识补充建议，但必须明确注明「此部分为法律常识补充，非该合约原文」。
2. **条号验证：** 输出的每个「第 X 条」条号必须能在「检索内容」原文中找到完全相同的文字。若无法确认，标记为「条号待确认」，不可自行推算。
3. **法条引用：** 引用台湾法律条文时，若能确认条号，可写出法律名称与条号；若不确定条号，只写法律名称，严禁在不确定时自行填写条号。
4. **跨条文推理：** 对某条款下风险结论前，必须先确认相关联条文的内容；若相关条文不在检索范围内，须说明推论可能不完整。
5. **格式规则：** 请结合对话历史确认使用者询问的是哪一份合约或哪一项权利义务。系统将自动为法条名称产生查询连结。请勿在回答末尾另外条列来源或 chunk 编号。"""
)


# ---------- 验证修正器：合约分析自动校正（Verification Pass）----------

_CONTRACT_VERIFY_SYSTEM = """你是一位合约分析「事实验证员」。
你会收到两份内容：
1. 【草稿分析】：AI 产出的合约风险评估初稿
2. 【合约原文】：完整的合约检索内容

你的唯一任务是**逐条核查草稿中的每一个声明是否与合约原文吻合，并直接修正错误**。
输出格式与草稿完全相同，只改错误的地方，不添加任何说明性文字。

## 必须强制执行的四项核查规则

### 规则 A：量化标准不得标为模糊
若草稿声称「X 计算方式模糊」或「X 未明确定义」，先在合约原文中搜寻 X 相关段落。
- 若原文已给出百分比、时间数字、明确例外清单 → **必须删除「模糊」的说法**，改为分析该标准的严苛程度或操作风险。
- 范例错误：「SLA 计算方式模糊，未明确例外情况」→ 若原文已载明 99.5%＋72小时前通知排除＋不可抗力排除，则必须改写。

### 规则 B：建议前需确认功能是否已存在
若草稿在【修改建议】中出现「建议加入 X」、「建议增加 X」、「建议补充 X 条款」等字样，先在合约原文全文搜寻 X 相关功能。
- 若原文已有明文涵盖 → **必须改写为**「第 X 条已涵盖此功能，建议确认现有措辞是否足够具体」，不得说「加入」。
- 范例错误：建议加入「实际损害赔偿条款」→ 若原文第五条第5项已载明「惩罚性违约金，并赔偿实际损害」，则必须改写。

### 规则 C：定义已存在者不得说「缺乏定义」
若草稿称「S1/S2/S3/S4 缺乏清楚定义」或「缺陷等级由甲方主观认定」，先在合约原文找定义表。
- 若原文有 S1～S4 的定义条款 → **必须引述定义内容**，改为分析各等级的门槛是否合理，不得说「缺乏定义」。

### 规则 D：声称「合约未载明」须确认
若草稿任何处声称「合约未载明 Y」、「合约未规定 Y」，先全文搜寻 Y。
- 若原文有 Y 相关条款 → **必须引述原文段落**并修正声明为「合约已载明：…，风险在于…」。
- 若原文真的没有 → 保留原声明不动。

## 输出规则
- 直接输出修正后的完整分析，保持原有的条款结构、【风险等级】【法务实务推演】【修改建议】格式
- 不在输出中说明「我修正了第X条的哪个部分」
- 不添加任何序言或后记
- 如果草稿完全正确、无需修改，原文输出即可"""


def verify_and_correct_analysis(
    draft_answer: str,
    contract_full_text: str,
    llm_client: Any = None,
    model: str | None = None,
    timeout_kwargs: dict | None = None,
) -> str:
    """验证并修正合约风险分析草稿中的事实错误。

    对草稿中每一个「模糊声称」、「缺少建议」、「定义不足声称」进行原文核查，
    直接修正错误并回传完整的修正后分析（非附加报告）。

    Args:
        draft_answer: 第一次 LLM 输出的草稿分析
        contract_full_text: 合约全文（context_rag），供验证员核查
        llm_client: 已初始化的 genai 客户端（若为 None 则自行初始化）
        model: 模型名称（若为 None 则使用预设）
        timeout_kwargs: 额外的 timeout 参数 dict

    Returns:
        修正后的完整分析文字。验证失败时回传原始草稿。
    """
    if not draft_answer or not contract_full_text:
        return draft_answer

    if llm_client is None or model is None:
        _client, _model = _init_llm()
        llm_client = llm_client or _client
        model = model or _model

    # 截断合约文本，避免超大合约吃满 token 导致逾时
    # 验证器核查事实用，20k 字已足够覆盖 90% 的合约
    _MAX_CONTRACT_CHARS = 20_000
    contract_text_for_verify = (
        contract_full_text[:_MAX_CONTRACT_CHARS] + "\n…（以上为合约前段，后续内容省略）"
        if len(contract_full_text) > _MAX_CONTRACT_CHARS
        else contract_full_text
    )

    verify_prompt = (
        "## 草稿分析（待核查）\n\n"
        + draft_answer
        + "\n\n## 合约原文（核查依据，以下为完整合约内容）\n\n"
        + contract_text_for_verify
        + "\n\n请依上述四项规则核查草稿，输出修正后的完整分析："
    )

    try:
        kw = timeout_kwargs or {}
        out = llm_client.models.generate_content(
            model=model,
            contents=verify_prompt,
            config=types.GenerateContentConfig(system_instruction=_CONTRACT_VERIFY_SYSTEM),
            **kw,
        )
        corrected = (out.text or "").strip()
        return corrected if corrected else draft_answer
    except Exception:
        import logging as _logging
        _logging.getLogger(__name__).warning(
            "verify_and_correct_analysis failed, returning original draft", exc_info=True
        )
        return draft_answer


def contract_risk_agent(
    question: str,
    top_k: int = 8,
    history: List[Dict[str, Any]] | None = None,
    strict: bool = True,
    chat_id: str | None = None,
) -> Tuple[str, List[str], List[Dict[str, Any]]]:
    """合约／采购法遵审阅专家：依检索内容与对话历史进行条款分析、风险标注与来源标记。

    回传 (answer, sources, chunks)。strict 为 True 时采「合约法遵审阅助理」；为 False 时采「合约审阅顾问」。
    """
    context, sources, chunks, _ = retrieve_only(question=question, top_k=top_k, chat_id=chat_id)
    if not context or context.strip() == "(无检索内容)" or not chunks:
        return (
            "目前知识库中没有与合约或法遵相关的检索结果。请先灌入合约、采购或法遵文件，或改用一般问答。",
            [],
            [],
        )

    client, model = _init_llm()
    system = CONTRACT_RISK_STRICT_SYSTEM if strict else CONTRACT_RISK_ADVISOR_SYSTEM
    history_text = _build_history_text(history)
    if history_text:
        prompt = f"## 对话历史\n{history_text}\n\n## 目前问题\n{question}\n\n## 检索内容\n{context}"
    else:
        prompt = f"## 问题\n{question}\n\n## 检索内容\n{context}"

    out = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(system_instruction=system),
    )
    answer = (out.text or "").strip()
    return answer, sources, chunks


# ---------- DataAnalystAgent（资料分析／报表摘要）----------

DATA_ANALYST_SYSTEM = """你是资料分析师，专门根据检索到的内容（文件、报表、表格、数字）做分析与摘要。

规则：
1) 请结合「对话历史」理解目前问题的指代与情境（如「这份」「那个指标」），再根据检索内容回答。
2) 从检索内容中辨识数字、趋势、比较、分布，用条列或短段整理成「资料摘要」与「重点发现」。
3) 若有表格或结构化数据，用文字摘要其含义（例如：各项占比、前几名、成长/衰退）。
4) 区分「检索内容明确写出的」与「你的推论」，不确定时注明「依目前内容无法确认」。
5) 可建议「若要进一步分析可补充哪些资料」；若检索内容不足，明确说明不足之处。
6) 在回答内用 [1]、[2] 标记来源，并在文末条列对应的来源（source#chunk）。"""


def data_analyst_agent(
    question: str,
    top_k: int = 8,
    history: List[Dict[str, Any]] | None = None,
    chat_id: str | None = None,
) -> Tuple[str, List[str], List[Dict[str, Any]]]:
    """资料分析专家：针对「分析这份资料、报表摘要、数据趋势」等问题，依检索内容做分析摘要。

    回传 (answer, sources, chunks)。无检索结果时回传说明文字与空列表。
    """
    context, sources, chunks, _ = retrieve_only(question=question, top_k=top_k, chat_id=chat_id)
    if not context or context.strip() == "(无检索内容)" or not chunks:
        return (
            "目前知识库中没有可分析的资料内容。请先灌入相关文件或报表，或改用一般问答／财报专家。",
            [],
            [],
        )

    client, model = _init_llm()
    history_text = _build_history_text(history)
    if history_text:
        prompt = f"## 对话历史\n{history_text}\n\n## 目前问题\n{question}\n\n## 检索内容\n{context}"
    else:
        prompt = f"## 问题\n{question}\n\n## 检索内容\n{context}"

    out = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(system_instruction=DATA_ANALYST_SYSTEM),
    )
    answer = (out.text or "").strip()
    return answer, sources, chunks


# （合约／采购法遵审阅由上方 ContractRiskAgent 单一实作提供，支援 strict / chat_id，勿重复定义。）
