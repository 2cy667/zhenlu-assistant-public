from __future__ import annotations

import hashlib
import re

from app.providers.dialogue import ROLE_MARKER, explicit_role


_SENTENCE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?")
_CONTRAST = re.compile(r"(?<=[，,])\s*(?=但是|但|不过|然而|却)")
_UNCERTAIN = re.compile(
    r"[？?]|请问|有没有|是否|有无|是不是|会不会|吗(?=[。！!，,\s]|$)|如果|假如|万一|假设|"
    r"不确定|可能|好像|怀疑|不能排除|待排查|说不清|不清楚|不知道|记不清"
)
_NEGATED = re.compile(r"没(?!法|办法)|否认|并不|并非|不是|不曾|不伴|不觉得|不痛|不疼|未(?!来)|无(?!法|力|意识|反应|呼吸|脉搏)")
_RETRACTION = re.compile(r"说错了|更正一下|改口|其实(?:并)?没")
_OTHER_PERSON = re.compile(r"家属|别人|他(?:自己)?[有没说觉]|她(?:自己)?[有没说觉]|(?:我|患者|病人)(?:的)?(?:妈妈?|爸爸?|母亲|父亲|孩子|儿子|女儿|丈夫|妻子|朋友|同事)")
_PATIENT_SUBJECT = re.compile(r"^(?:患者|病人|您|你)")
_OBSERVATION = re.compile(r"查体|观察到|测得|实测")


def _clue_context(segment: dict, quote: str, inferred_role: str | None) -> tuple[str | None, bool]:
    text = segment["text"]
    sentences = [m.group().strip() for m in _SENTENCE.finditer(text) if quote in m.group()]
    if len(sentences) != 1:
        return None, False
    sentence = sentences[0]
    role = explicit_role(segment.get("speaker", "未知"), text)
    if role is None or _UNCERTAIN.search(sentence) or _RETRACTION.search(text):
        return sentence, False

    clauses = [part.strip() for part in _CONTRAST.split(sentence) if quote in part]
    if len(clauses) != 1:
        return sentence, False
    clause = clauses[0]
    body = ROLE_MARKER.sub("", clause, count=1).strip()
    if _NEGATED.search(body) or _OTHER_PERSON.search(sentence):
        return sentence, False

    patient_subject = bool(_PATIENT_SUBJECT.match(body))
    observed = role == "医生" or (role == "未知" and inferred_role == "医生")
    first_person = role == "患者" or (role == "未知" and inferred_role == "患者" and body.startswith(("我", "本人")))
    return clause, bool(first_person or patient_subject or (observed and _OBSERVATION.search(body)))


def review_red_flag(suggestion: dict, segments: dict, speaker_roles: dict) -> dict:
    evidence = []
    clue_ids = set()
    clear = True
    for ref in suggestion["evidence"]:
        if ref["kind"] != "clue":
            evidence.append(ref)
            continue
        sid, quote = ref["segment_id"], ref["quote"]
        clue_ids.add(sid)
        expanded, supported = _clue_context(segments[sid], quote, speaker_roles.get(sid))
        # Keep the original quote if the full context cannot fit the public evidence field.
        clear = clear and supported and expanded is not None and len(expanded) <= 300
        evidence.append({**ref, "quote": expanded if expanded and len(expanded) <= 300 else quote})
    if clear and clue_ids:
        return {**suggestion, "evidence": evidence}

    digest = hashlib.sha256("\n".join(sorted(clue_ids)).encode()).hexdigest()[:32]
    return {**suggestion, "category": "clarification", "title": "核实会诊线索",
            "suggestion": "请核对所引原话，确认发言人、所指对象及患者是否实际出现所述情况。",
            "rationale": "当前原话尚不足以支持警示。", "limitations": "需结合完整语境和医生评估。",
            "missing_information": ["原话所指对象及实际情况"], "evidence": evidence,
            "topic_key": f"redflag.verify.{digest}", "existing_item_id": None, "history_field_keys": []}
