from __future__ import annotations

from dataclasses import dataclass
from difflib import HtmlDiff, SequenceMatcher
import re


@dataclass(frozen=True)
class TemplateField:
    key: str
    label: str
    default: str = ""
    required: bool = True


@dataclass(frozen=True)
class ContractTemplate:
    template_id: str
    name: str
    description: str
    fields: tuple[TemplateField, ...]
    body: str


@dataclass(frozen=True)
class RedlineBlock:
    change_type: str
    title: str
    before_text: str
    after_text: str


@dataclass(frozen=True)
class RedlineSummary:
    html: str
    changed_lines: int
    added_lines: int
    removed_lines: int
    blocks: tuple[RedlineBlock, ...] = ()


TEMPLATES: dict[str, ContractTemplate] = {
    "nda": ContractTemplate(
        template_id="nda",
        name="双方保密协议（NDA）",
        description="正式版双方保密协议模板，包含保密义务、例外、强制揭露、权利保留、违约责任与管辖条款。",
        fields=(
            TemplateField("party_a", "甲方名称", "甲方股份有限公司"),
            TemplateField("party_b", "乙方名称", "乙方股份有限公司"),
            TemplateField("effective_date", "签署日期", "2026年4月12日"),
            TemplateField("purpose", "合作目的", "双方就潜在合作、商业往来及技术评估进行讨论"),
            TemplateField("term_years", "保密年限", "5"),
            TemplateField("governing_law", "准据法", "中华民国法律"),
            TemplateField("jurisdiction", "管辖法院", "台湾台北地方法院"),
        ),
        body="""# 双方保密协议

本双方保密协议（以下称「本协议」）由下列当事人于 {effective_date} 签署：

甲方：{party_a}
乙方：{party_b}

甲乙双方为推动下列事项：{purpose}（以下称「合作目的」），预期将相互揭露部分非公开资讯。为明确双方权利义务，特订立本协议，以资共同遵循。

## 第一条 定义
一、「揭露方」系指提供保密资讯之一方；「受领方」系指接受保密资讯之一方。
二、「保密资讯」系指揭露方以书面、口头、电子、影像、样品、模型、数据或其他任何形式向受领方揭露之资讯，且依其性质或揭露情境足认属非公开、机密或具商业价值之资讯。

## 第二条 保密义务
一、受领方应就保密资讯尽善良管理人之注意义务，并采取不低于保护其自身同类重要资讯之保护措施。
二、除为合作目的所必要者外，受领方不得使用、复制、揭露、散布、摘要或以其他方式处分保密资讯。

## 第三条 保密资讯之例外
下列资讯不属于保密资讯：
一、于揭露时已为公众所知，或其后非因受领方违反本协议而成为公众所知之资讯。
二、受领方于揭露前已合法持有，且得提出合理证明者。
三、受领方自第三人合法取得，且该第三人对揭露方不负保密义务者。

## 第四条 强制揭露
受领方如因法令、法院、主管机关或其他有权机关之要求，必须揭露保密资讯者，应于法律许可范围内，尽速事先通知揭露方，并配合揭露方采取适当保护措施。

## 第五条 权利保留
本协议之签署及保密资讯之揭露，不应解释为揭露方授与受领方任何明示或默示之专利、着作权、商标、营业秘密或其他智慧财产权之授权。

## 第六条 返还与销毁
揭露方得随时以书面要求受领方返还、删除或销毁全部或一部保密资讯及其复本、摘要、备份与衍生资料。

## 第七条 保密期间
本协议自签署日起生效。双方保密义务自各次保密资讯揭露日起，持续有效 {term_years} 年。

## 第八条 违约责任
受领方如违反本协议，应赔偿揭露方因此所受之一切损害，包括但不限于诉讼费用、律师费及合理支出。

## 第九条 准据法与管辖
本协议之解释、效力、履行及相关争议，均以 {governing_law} 为准据法。如因本协议所生争议，双方同意以 {jurisdiction} 为第一审管辖法院。
""",
    ),
    "service_agreement": ContractTemplate(
        template_id="service_agreement",
        name="服务契约",
        description="正式版服务契约模板，适用委外、顾问或专案服务，涵盖验收、责任限制、终止与智慧财产权条款。",
        fields=(
            TemplateField("client_name", "委托方名称", "甲方股份有限公司"),
            TemplateField("vendor_name", "服务方名称", "乙方股份有限公司"),
            TemplateField("effective_date", "签署日期", "2026年4月12日"),
            TemplateField("service_scope", "服务内容", "依双方确认之工作说明书、报价单或需求文件提供服务"),
            TemplateField("service_term", "服务期间", "自签署日起一年"),
            TemplateField("fee_terms", "费用与付款条件", "服务总价为新台币 1,200,000 元，按月开立发票并于发票日起三十日内付款"),
            TemplateField("acceptance_terms", "验收标准", "以双方书面确认之交付规格、功能需求或里程碑文件为准"),
            TemplateField("liability_cap", "责任上限", "乙方于本契约项下之累积损害赔偿责任总额，以甲方于争议发生日前十二个月内已实际支付之服务费总额为上限"),
            TemplateField("governing_law", "准据法", "中华民国法律"),
            TemplateField("jurisdiction", "管辖法院", "台湾台北地方法院"),
        ),
        body="""# 服务契约

本服务契约（以下称「本契约」）由下列当事人于 {effective_date} 签署：

委托方（甲方）：{client_name}
服务方（乙方）：{vendor_name}

## 第一条 服务内容
乙方应依本契约及双方另行确认之相关文件，向甲方提供下列服务：
{service_scope}

## 第二条 契约期间
本契约之有效期间为 {service_term}。契约期间届满前，如双方同意续约，应另以书面为之。

## 第三条 验收
甲方应依下列验收标准进行审核：
{acceptance_terms}

## 第四条 费用与付款
甲方应依下列条件向乙方支付对价：
{fee_terms}

## 第五条 智慧财产权
除双方另有书面约定外，乙方于履约前已持有之技术、方法、工具、模板及背景智慧财产权，仍归乙方所有。

## 第六条 保密义务
双方对于因本契约而知悉之他方非公开资讯，均应负保密义务，除为履约必要、依法令规定或经他方事前书面同意外，不得揭露予第三人。

## 第七条 责任限制
除因故意、重大过失、违反保密义务或依法不得限制责任之情形外，{liability_cap}。

## 第八条 契约终止
一方重大违反本契约，经他方书面催告后于合理期间内仍未改善者，他方得终止本契约。

## 第九条 准据法与管辖
本契约之解释、效力、履行及相关争议，均以 {governing_law} 为准据法，并以 {jurisdiction} 为第一审管辖法院。
""",
    ),
    "employment": ContractTemplate(
        template_id="employment",
        name="劳动契约",
        description="正式版一般聘雇劳动契约模板，涵盖职务、工时、薪资、保密与终止条款。",
        fields=(
            TemplateField("employer_name", "雇主名称", "甲方股份有限公司"),
            TemplateField("employee_name", "劳工姓名", "王小明"),
            TemplateField("effective_date", "到职日期", "2026年4月12日"),
            TemplateField("job_title", "职称", "法务专员"),
            TemplateField("work_location", "工作地点", "台北市信义区"),
            TemplateField("work_hours", "工时安排", "依公司正常工时制度及排班规定办理"),
            TemplateField("salary", "薪资条件", "每月工资为新台币 60,000 元，按月于次月五日前发放"),
            TemplateField("probation_terms", "试用约定", "试用期间为三个月，试用期间之工作表现、考核与待遇依公司制度及法令办理"),
        ),
        body="""# 劳动契约

本劳动契约（以下称「本契约」）由下列当事人于 {effective_date} 订立：

雇主（甲方）：{employer_name}
劳工（乙方）：{employee_name}

## 第一条 聘雇与职务
甲方聘雇乙方担任 {job_title}，乙方同意依甲方合法合理之指挥监督提供劳务。

## 第二条 到职日期与试用
乙方自 {effective_date} 起到职。关于试用安排，双方约定如下：
{probation_terms}

## 第三条 工作地点
乙方之主要工作地点为 {work_location}。甲方基于业务需要，得于符合法令之前提下为合理调整。

## 第四条 工作时间
乙方之工作时间及出勤规则如下：
{work_hours}

## 第五条 工资与给付
甲方应依下列条件给付乙方工资：
{salary}

## 第六条 保密义务
乙方对任职期间知悉之营业秘密、客户资讯、技术资料及其他非公开资讯，应负保密义务。

## 第七条 契约终止
本契约之终止、资遣、离职预告及相关权利义务，依劳动基准法及相关法令办理。
""",
    ),
}


def list_templates() -> list[ContractTemplate]:
    return list(TEMPLATES.values())


def get_template(template_id: str) -> ContractTemplate:
    return TEMPLATES[template_id]


def render_template(template_id: str, values: dict[str, str]) -> str:
    template = get_template(template_id)
    rendered = template.body
    for field in template.fields:
        value = (values.get(field.key) or field.default).strip()
        rendered = rendered.replace(f"{{{field.key}}}", value)
    return rendered


def _split_update_requests(clause_updates: str) -> list[str]:
    parts = re.split(r"[\n,，；;]+", clause_updates)
    return [part.strip() for part in parts if part.strip()]


def _generate_formal_clause(request: str) -> tuple[str, str]:
    text = request.strip()
    if "台湾法律" in text or "台湾法律" in text or "准据法" in text:
        return (
            "准据法",
            "## 准据法\n本契约之解释、效力、履行及相关争议，应以中华民国法律为准据法。",
        )
    if "违约金" in text or "违约金" in text:
        return (
            "违约责任条款",
            "## 违约责任\n任一方违反本契约约定，致他方受有损害者，应负损害赔偿责任。"
            "如双方另有约定违约金者，违约方并应依约给付违约金；违约金不足填补损害时，守约方仍得请求其差额。",
        )
    if "保密" in text:
        return (
            "保密条款",
            "## 保密义务\n除本契约另有约定外，任一方对于因缔约、履约或合作关系所知悉之他方非公开资讯，"
            "均应尽保密义务，非经他方事前书面同意，不得揭露予第三人或挪作他用。",
        )
    if "付款" in text:
        return (
            "付款条款",
            "## 付款安排\n除双方另有书面约定外，付款义务人应于收到合法请款文件后三十日内完成付款；"
            "逾期者，收款方得催告限期给付。",
        )
    if "终止" in text or "解除" in text:
        return (
            "终止条款",
            "## 契约终止\n任一方如有重大违约情事，经他方书面催告后于合理期间内仍未改善者，"
            "他方得终止或解除本契约，并得依法请求损害赔偿。",
        )
    return ("其他修订事项", f"## 其他修订事项\n{text}")


def apply_clause_updates(base_text: str, clause_updates: str) -> str:
    if not clause_updates.strip():
        return base_text
    requests = _split_update_requests(clause_updates)
    clauses: list[str] = []
    for request in requests:
        _title, clause = _generate_formal_clause(request)
        clauses.append(clause)
    return base_text.rstrip() + "\n\n" + "\n\n".join(clauses) + "\n"


def _infer_block_title(change_type: str, before_text: str, after_text: str, counter: int) -> str:
    source = after_text or before_text
    for line in source.splitlines():
        stripped = line.strip().lstrip("#").strip()
        if stripped:
            return f"{change_type}{stripped}"
    return f"{change_type}条款 {counter}"


def _build_redline_blocks(original_lines: list[str], revised_lines: list[str]) -> tuple[RedlineBlock, ...]:
    matcher = SequenceMatcher(None, original_lines, revised_lines)
    blocks: list[RedlineBlock] = []
    counter = 1
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        before_text = "\n".join(original_lines[i1:i2]).strip()
        after_text = "\n".join(revised_lines[j1:j2]).strip()
        if tag == "insert":
            change_type = "新增"
        elif tag == "delete":
            change_type = "删除"
        else:
            change_type = "修改"
        blocks.append(
            RedlineBlock(
                change_type=change_type,
                title=_infer_block_title(change_type, before_text, after_text, counter),
                before_text=before_text,
                after_text=after_text,
            )
        )
        counter += 1
    return tuple(blocks)


def summarize_redline(
    original_text: str,
    revised_text: str,
    *,
    original_name: str = "原始版本",
    revised_name: str = "修订版本",
) -> RedlineSummary:
    original_lines = original_text.splitlines()
    revised_lines = revised_text.splitlines()
    changed_lines = 0
    added_lines = 0
    removed_lines = 0
    max_len = max(len(original_lines), len(revised_lines))
    for idx in range(max_len):
        left = original_lines[idx] if idx < len(original_lines) else ""
        right = revised_lines[idx] if idx < len(revised_lines) else ""
        if left == right:
            continue
        changed_lines += 1
        if left and not right:
            removed_lines += 1
        elif right and not left:
            added_lines += 1
        else:
            added_lines += 1
            removed_lines += 1
    html = HtmlDiff(wrapcolumn=90).make_table(
        original_lines,
        revised_lines,
        fromdesc=original_name,
        todesc=revised_name,
        context=True,
        numlines=2,
    )
    blocks = _build_redline_blocks(original_lines, revised_lines)
    return RedlineSummary(
        html=html,
        changed_lines=changed_lines,
        added_lines=added_lines,
        removed_lines=removed_lines,
        blocks=blocks,
    )


def extract_placeholders(text: str) -> list[str]:
    return sorted(set(re.findall(r"\{([a-zA-Z0-9_]+)\}", text)))
