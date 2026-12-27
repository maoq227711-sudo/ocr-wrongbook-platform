"""双模式 AI 错题助教服务：离线 113 类结构化考点-解法规则引擎 + BYOK 自定义 API Key（支持多模态看图解题）。"""

import base64
import json
import logging
import re
from urllib.parse import urlparse

import httpx
import jieba

from app.core.config import get_settings
from app.services.knowledge_rules import (
    KnowledgeMethodRule,
    OFFLINE_KNOWLEDGE_RULES,
    get_covered_subjects,
    get_rule_count,
    normalize_subject_name,
)

logger = logging.getLogger(__name__)
jieba.setLogLevel(20)


def _validate_api_base(api_base: str) -> str:
    """基础 SSRF 防护：仅允许 https:// 公网接口或本机 Ollama/vLLM 调试地址。"""
    clean = api_base.strip().rstrip("/")
    parsed = urlparse(clean)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and host and not host.startswith(("169.254.", "10.", "192.168.", "172.16.")):
        return clean
    if parsed.scheme == "http" and host in {"127.0.0.1", "localhost"}:
        return clean
    raise ValueError("API 接口地址仅支持安全的 https:// 服务或本机 localhost 服务")


def _extract_json_block(text: str) -> dict:
    """兼容模型输出包含 Markdown ```json 代码块包裹的情况，稳健解析 JSON。"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _match_tag_ids(
    available_tags: list[dict],
    stem_text: str,
    hint_names: list[str],
) -> list[int]:
    """结合模型/规则推荐名称与题干分词，精准匹配数据库中的知识点标签 ID。"""
    lower_stem = stem_text.lower()
    scored: dict[int, int] = {}

    hint_set = {h.strip().lower() for h in hint_names if h and h.strip()}
    for tag in available_tags:
        tid = int(tag["id"])
        name = str(tag["name"])
        low_name = name.lower()
        score = 0

        if low_name in hint_set or any(low_name in h or h in low_name for h in hint_set):
            score += 8
        if low_name in lower_stem:
            score += 5
        for tok in jieba.lcut(name):
            t = tok.strip().lower()
            if len(t) >= 2 and t in lower_stem:
                score += 2
        if score > 0:
            scored[tid] = score

    ordered = sorted(scored.items(), key=lambda x: x[1], reverse=True)
    return [tid for tid, _ in ordered[:3]]


def _score_offline_rule(rule: KnowledgeMethodRule, subject: str, stem_text: str) -> float:
    """对离线知识库中单条规则计算加权匹配分（学科规范化匹配 + 强正则 + 关键词命中）。"""
    low_stem = stem_text.lower()
    canonical_subj = normalize_subject_name(subject)
    score = 0.0

    # 学科匹配加成
    if canonical_subj and rule.subject == canonical_subj:
        score += 1.5

    for pat in rule.strong_patterns:
        try:
            if re.search(pat, stem_text, flags=re.IGNORECASE | re.DOTALL):
                score += 6.0
        except re.error:
            continue

    hit_kw = 0
    for kw in rule.keywords:
        if kw.lower() in low_stem:
            hit_kw += 1
            score += 2.5 if len(kw) >= 3 else 1.6

    # 若既未命中任何强模式也未命中关键词，则不视为有效匹配
    if hit_kw == 0 and score <= 1.5:
        return 0.0
    return score


def _run_offline_rule_engine(
    subject: str,
    stem_text: str,
    available_tags: list[dict],
) -> dict:
    """运行离线结构化「考点—解法—最优策略」推理引擎（同科硬隔离，断网 100% 可用）。"""
    canonical_subj = normalize_subject_name(subject)
    display_subj = canonical_subj or (subject or "").strip() or "综合学科"
    covered_subjects = get_covered_subjects()
    # 目标学科在规则库覆盖范围内时执行严格同学科过滤，杜绝高数错配大学物理/英语
    candidate_rules = (
        [r for r in OFFLINE_KNOWLEDGE_RULES if r.subject == canonical_subj]
        if canonical_subj and canonical_subj in covered_subjects
        else OFFLINE_KNOWLEDGE_RULES
    )

    ranked = sorted(
        ((_score_offline_rule(r, canonical_subj, stem_text), r) for r in candidate_rules),
        key=lambda item: item[0],
        reverse=True,
    )
    best_score, best_rule = ranked[0] if ranked else (0.0, None)

    if best_rule is not None and best_score >= 2.0:
        methods = [
            {"name": m.name, "when_to_use": m.when_to_use, "steps": m.steps}
            for m in best_rule.available_methods
        ]
        method_lines = "\n".join(
            f"{idx}. **{m['name']}**（适用：{m['when_to_use']}）：{m['steps']}"
            for idx, m in enumerate(methods, start=1)
        )
        answer_draft = (
            f"【核心考点】{'、'.join(best_rule.associated_knowledge)}\n\n"
            f"【⭐ 最推荐解法：{best_rule.best_method_name}】\n"
            f"推荐理由：{best_rule.best_method_reason}\n"
            f"关键步骤：{best_rule.best_method_steps}\n\n"
            f"【其他可行思路】\n{method_lines}"
        )
        tag_ids = _match_tag_ids(available_tags, stem_text, list(best_rule.tag_hints))
        return {
            "mode": "offline_rule",
            "matched_rule_title": f"{best_rule.subject} · {best_rule.title}",
            "associated_knowledge": list(best_rule.associated_knowledge),
            "available_methods": methods,
            "best_method": {
                "name": best_rule.best_method_name,
                "reason": best_rule.best_method_reason,
                "steps": best_rule.best_method_steps,
            },
            "error_diagnosis": best_rule.error_diagnosis,
            "transfer_tip": f"做完本题后，建议自检是否能不看提示独立复述「{best_rule.best_method_name}」的适用前提与第一步转化。",
            "answer_suggestion": answer_draft,
            "recommended_tag_ids": tag_ids,
            "kb_total_rules": get_rule_count(),
        }

    # 未命中具体细分规则时，诚实说明离线规则库边界并引导补充关键词或切换视觉大模型看图推导
    total_rules = get_rule_count()
    tag_ids = _match_tag_ids(available_tags, stem_text, [])
    fallback_knowledge = [f"{display_subj}（离线 {total_rules} 类题型规则库暂未命中本题细分模板）"]
    fallback_methods = [
        {
            "name": "切换自定义 API Key 看原题图逐行推导（最推荐）",
            "when_to_use": "题干以复杂公式、几何图形或 OCR 残缺截图为主",
            "steps": "在上方切换「使用我自己的 API Key」（支持免费 Gemini 2.5 Flash / 智谱 GLM-4V-Flash），直接读取高清原图生成完整 LaTeX 解答",
        },
        {
            "name": "补充题干核心考点关键词后重新离线匹配",
            "when_to_use": "断网离线使用，且题干仅保留少量截图字符",
            "steps": "在错题题干中补全关键考点词（如「洛必达」「分部积分」「格林公式」「二叉树」「高斯定理」等）后重新点击分析",
        },
    ]
    return {
        "mode": "offline_rule",
        "matched_rule_title": f"{display_subj} · 离线规则库暂未命中细分题型",
        "associated_knowledge": fallback_knowledge,
        "available_methods": fallback_methods,
        "best_method": {
            "name": "诚实提示：当前题干未命中离线细分模板",
            "reason": (
                f"离线模式基于本地 {total_rules} 类结构化规则运行（已严格锁定【{display_subj}】同学科范围，避免跨科误配），"
                "不会在缺乏题干特征时编造具体推导步骤。"
            ),
            "steps": "① 若本题为公式/图形截图导致 OCR 文本不全，推荐切至「使用我自己的 API Key」看高清原图获取逐行推导；② 若需纯离线匹配，可先在题干补全核心公式/考点关键词再试。",
        },
        "error_diagnosis": "未命中细分规则通常是由于题干公式被 OCR 截断、文本特征过少，或题型属于超纲冷门变式。",
        "transfer_tip": "填入免费视觉模型 API Key（仅存本机浏览器，不入库）即可直接看原图输出精准解题步骤。",
        "answer_suggestion": (
            f"【离线规则暂未命中】当前【{display_subj}】离线规则库（共 {total_rules} 类题型）未能从现有题干文本中匹配到确切细分题型，系统拒绝输出无关跨科结论或空泛套话。\n\n"
            "建议操作：\n"
            "1. 在上方切换「使用我自己的 API Key」（如免费 Gemini / 智谱 GLM-4V-Flash），让视觉大模型直接看原题高清图写出逐行解答；\n"
            "2. 或补充题干中的核心定理/公式关键词后再执行离线规则匹配。"
        ),
        "recommended_tag_ids": tag_ids,
        "kb_total_rules": total_rules,
    }


def _build_tutor_prompt(subject: str, stem_text: str, tag_names: list[str], has_image: bool) -> str:
    """构造 5 维学霸级 AI 错题助教结构化 JSON 提示词。"""
    img_hint = "（我已附上本题的高清裁剪原图，请以图片中的完整公式与题目内容为最高准绳，忽略 OCR 识别文本里的公式乱码！）" if has_image else ""
    return (
        f"你是一位精通【{subject}】的资深高校考研与期末辅导名师。{img_hint}\n"
        "请严格按照以下 JSON 格式输出对这道错题的深度教学分析（不要输出多余解释文字）：\n"
        "{\n"
        '  "matched_rule_title": "用12字以内概括本题题型名称",\n'
        '  "associated_knowledge": ["看到这题应第一时间联想到的核心知识点1", "知识点2", "知识点3"],\n'
        '  "available_methods": [\n'
        '    {"name": "可行解法名称1", "when_to_use": "适用场景", "steps": "核心思路简述"},\n'
        '    {"name": "可行解法名称2", "when_to_use": "适用场景", "steps": "核心思路简述"}\n'
        "  ],\n"
        '  "best_method": {\n'
        '    "name": "本题最适合/最省事的最优解法名称",\n'
        '    "reason": "明确解释为什么该方法最适合这道题（对比其他解法的优势）",\n'
        '    "steps": "给出清晰的保姆级分步推导过程（数学公式请用 $...$ LaTeX 语法）"\n'
        "  },\n"
        '  "error_diagnosis": "指出80%学生做错这道题的高频陷阱或审题/计算雷区",\n'
        '  "transfer_tip": "举一反三：给出一句考前自检口诀或同类变式题的应对思路",\n'
        f'  "recommended_tag_names": ["从候选标签中选择最匹配的1-2个，候选：{tag_names}"]\n'
        "}\n\n"
        f"题干参考文本（可能含 OCR 误差）：\n{stem_text}"
    )


def _call_openai_compatible_llm(
    api_base: str,
    api_key: str,
    model: str,
    prompt: str,
    image_bytes: bytes | None = None,
) -> dict:
    """调用任意 OpenAI 兼容接口（Gemini / DeepSeek / 智谱 / 通义千问 / OpenAI），自动兼容纯文本回退。"""
    safe_base = _validate_api_base(api_base)
    url = f"{safe_base}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key.strip()}",
        "Content-Type": "application/json",
    }

    def _send(with_image: bool) -> dict:
        if with_image and image_bytes:
            b64 = base64.b64encode(image_bytes).decode("ascii")
            user_content: str | list = [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ]
        else:
            user_content = prompt

        payload = {
            "model": model.strip(),
            "messages": [{"role": "user", "content": user_content}],
            "temperature": 0.2,
        }
        with httpx.Client(timeout=45.0) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            return _extract_json_block(str(content))

    # 优先多模态看图解题；若用户所选为纯文本模型（如 deepseek-chat）返回 400/422 则自动降级纯文本重试
    if image_bytes:
        try:
            return _send(with_image=True)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {400, 404, 415, 422}:
                logger.info("当前模型不支持多模态图片输入，自动回退纯文本请求")
                return _send(with_image=False)
            raise
    return _send(with_image=False)


def suggest_question_diagnosis(
    subject: str,
    stem_text: str,
    available_tags: list[dict],
    mode: str = "auto",
    custom_api_key: str | None = None,
    custom_api_base: str | None = None,
    custom_model: str | None = None,
    image_bytes: bytes | None = None,
) -> dict:
    """双模式 AI 错题分析入口：
    - mode="offline"：强制走本地结构化考点-解法知识库（100% 离线零费用）；
    - mode="custom_api"：使用前端传入的自定义 API Key 调真实大模型（含多模态看图解题）；
    - mode="auto"：若服务端 .env 开启了 LLM 则优先走 LLM，否则走离线规则库。
    """
    settings = get_settings()
    use_custom = mode == "custom_api" and bool((custom_api_key or "").strip())
    use_server_llm = mode == "auto" and bool(settings.ENABLE_LLM_HELPER and settings.LLM_API_KEY)

    if use_custom or use_server_llm:
        api_key = (custom_api_key or "").strip() if use_custom else settings.LLM_API_KEY
        api_base = (custom_api_base or "").strip() or settings.LLM_API_BASE
        model = (custom_model or "").strip() or settings.LLM_MODEL
        tag_names = [str(t["name"]) for t in available_tags]
        prompt = _build_tutor_prompt(subject, stem_text, tag_names, has_image=bool(image_bytes))

        try:
            parsed = _call_openai_compatible_llm(
                api_base=api_base,
                api_key=api_key,
                model=model,
                prompt=prompt,
                image_bytes=image_bytes,
            )
            knowledge = [str(x) for x in (parsed.get("associated_knowledge") or []) if str(x).strip()]
            raw_methods = parsed.get("available_methods") or []
            methods = [
                {
                    "name": str(m.get("name") or "常规解法"),
                    "when_to_use": str(m.get("when_to_use") or ""),
                    "steps": str(m.get("steps") or ""),
                }
                for m in raw_methods
                if isinstance(m, dict)
            ]
            bm = parsed.get("best_method") if isinstance(parsed.get("best_method"), dict) else {}
            best_method = {
                "name": str(bm.get("name") or (methods[0]["name"] if methods else "推荐最优解法")),
                "reason": str(bm.get("reason") or ""),
                "steps": str(bm.get("steps") or ""),
            }
            error_diag = str(parsed.get("error_diagnosis") or "")
            transfer_tip = str(parsed.get("transfer_tip") or "")
            rec_names = [str(x) for x in (parsed.get("recommended_tag_names") or [])]
            matched_ids = _match_tag_ids(available_tags, stem_text, [*rec_names, *knowledge])

            answer_draft = (
                f"【核心考点】{'、'.join(knowledge)}\n\n"
                f"【⭐ 最推荐解法：{best_method['name']}】\n"
                f"推荐理由：{best_method['reason']}\n"
                f"分步解析：\n{best_method['steps']}"
            )
            return {
                "mode": "llm",
                "matched_rule_title": str(parsed.get("matched_rule_title") or f"{subject} · 大模型智能诊断"),
                "associated_knowledge": knowledge,
                "available_methods": methods,
                "best_method": best_method,
                "error_diagnosis": error_diag,
                "transfer_tip": transfer_tip,
                "answer_suggestion": answer_draft,
                "recommended_tag_ids": matched_ids,
                "kb_total_rules": get_rule_count(),
                "used_model": model,
                "used_vision": bool(image_bytes),
            }
        except Exception as exc:
            # 切到自定义 API 模式若调用报错（如 Key 无效/网络不通），明确抛出可读提示而不是静默吞错
            if use_custom:
                raise RuntimeError(f"自定义 API Key 调用失败（请核对 Key、接口地址与模型名）：{exc}") from exc
            logger.warning("服务端 LLM 调用失败，自动降级至离线知识规则库: %s", exc)

    return _run_offline_rule_engine(subject=subject, stem_text=stem_text, available_tags=available_tags)


def stream_ai_followup_chat(
    subject: str,
    stem_text: str,
    user_question: str,
    history: list[dict] | None = None,
    mode: str = "offline",
    custom_api_key: str | None = None,
    custom_api_base: str | None = None,
    custom_model: str | None = None,
    image_bytes: bytes | None = None,
):
    """SSE 流式多轮 AI 追问生成器：在线模式直连 OpenAI 兼容 stream=True，离线模式流式输出结构化辅导答疑。"""
    import time

    def _sse(payload: dict) -> str:
        return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

    settings = get_settings()
    use_custom = mode == "custom_api" and bool((custom_api_key or "").strip())
    use_server_llm = mode == "auto" and bool(settings.ENABLE_LLM_HELPER and settings.LLM_API_KEY)

    if use_custom or use_server_llm:
        api_key = (custom_api_key or "").strip() if use_custom else settings.LLM_API_KEY
        api_base = (custom_api_base or "").strip() or settings.LLM_API_BASE
        model = (custom_model or "").strip() or settings.LLM_MODEL
        try:
            safe_base = _validate_api_base(api_base)
            url = f"{safe_base}/chat/completions"
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            system_msg = (
                f"你是一位精通【{subject}】的高校辅导老师，正在针对一道错题为学生答疑。"
                "请用简洁清晰、循循善诱的中文回答学生的追问，数学公式使用 $...$ LaTeX 语法。"
            )
            messages: list[dict] = [{"role": "system", "content": system_msg}]

            # 首条上下文注入原题（支持视觉看图）
            first_text = f"当前错题题干参考：\n{stem_text}"
            if image_bytes:
                b64 = base64.b64encode(image_bytes).decode("ascii")
                messages.append(
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": first_text},
                            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                        ],
                    }
                )
            else:
                messages.append({"role": "user", "content": first_text})

            for h in (history or [])[-6:]:
                role = "assistant" if h.get("role") == "assistant" else "user"
                content = str(h.get("content") or "").strip()
                if content:
                    messages.append({"role": role, "content": content})

            messages.append({"role": "user", "content": user_question.strip()})

            def _stream_req(msg_list: list[dict]):
                payload = {"model": model, "messages": msg_list, "temperature": 0.3, "stream": True}
                with httpx.Client(timeout=60.0) as client:
                    with client.stream("POST", url, headers=headers, json=payload) as resp:
                        resp.raise_for_status()
                        for line in resp.iter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            raw_chunk = line[len("data:") :].strip()
                            if raw_chunk == "[DONE]":
                                break
                            try:
                                obj = json.loads(raw_chunk)
                                delta = obj.get("choices", [{}])[0].get("delta", {}).get("content")
                                if delta:
                                    yield _sse({"delta": str(delta)})
                            except Exception:
                                continue

            try:
                yield from _stream_req(messages)
            except httpx.HTTPStatusError as exc:
                if image_bytes and exc.response.status_code in {400, 404, 415, 422}:
                    # 纯文本模型自动降级去掉图片块重试
                    messages[1] = {"role": "user", "content": first_text}
                    yield from _stream_req(messages)
                else:
                    raise
            yield _sse({"done": True, "mode": "llm"})
            return
        except Exception as exc:
            yield _sse({"error": f"在线流式调用失败：{exc}"})
            yield _sse({"done": True, "mode": "error"})
            return

    # 离线模式流式答疑：结合离线知识规则库与用户追问关键词生成精准分步响应并模拟 SSE 分块推送
    diag = _run_offline_rule_engine(subject=subject, stem_text=stem_text, available_tags=[])
    q_low = user_question.lower()
    if any(k in q_low for k in ("为什么", "原因", "区别", "比较", "哪个好")):
        reply = (
            f"针对你的追问，结合【{diag['matched_rule_title']}】：\n\n"
            f"1. **为什么优先选「{diag['best_method']['name']}」**：{diag['best_method']['reason']}\n\n"
            f"2. **常见混淆与易错陷阱**：{diag['error_diagnosis']}\n\n"
            f"3. **对比其他思路**："
            + "；".join(f"「{m['name']}」适用于{m['when_to_use']}" for m in diag["available_methods"])
        )
    elif any(k in q_low for k in ("步骤", "怎么算", "详细", "怎么做", "推导")):
        reply = (
            f"【{diag['matched_rule_title']} · 分步拆解】\n\n"
            f"{diag['best_method']['steps']}\n\n"
            f"⚠️ 关键避坑点：{diag['error_diagnosis']}"
        )
    elif any(k in q_low for k in ("口诀", "记", "背", "考点", "复习")):
        reply = (
            f"【考前速记与知识点关联】\n\n"
            f"- 必背核心考点：{'、'.join(diag['associated_knowledge'])}\n"
            f"- 自检口诀：{diag['transfer_tip']}\n"
            f"- 避坑提醒：{diag['error_diagnosis']}"
        )
    else:
        reply = (
            f"【离线知识库追问回复 · {diag['matched_rule_title']}】\n\n"
            f"建议先沿最优路径「{diag['best_method']['name']}」切入：{diag['best_method']['steps']}\n\n"
            f"易错提醒：{diag['error_diagnosis']}\n\n"
            "（提示：若需针对某一行具体代数变形进行自由问答，可在上方切换「使用我自己的 API Key」开启真视觉大模型流式对话。）"
        )

    chunk_size = 14
    for i in range(0, len(reply), chunk_size):
        yield _sse({"delta": reply[i : i + chunk_size]})
        time.sleep(0.015)
    yield _sse({"done": True, "mode": "offline_rule"})


async def astream_ai_followup_chat(
    subject: str,
    stem_text: str,
    user_question: str,
    history: list[dict] | None = None,
    mode: str = "offline",
    custom_api_key: str | None = None,
    custom_api_base: str | None = None,
    custom_model: str | None = None,
    image_bytes: bytes | None = None,
):
    """异步 SSE 流式多轮 AI 追问生成器：采用 httpx.AsyncClient 非阻塞推送，避免占满 FastAPI 同步线程池。"""
    import asyncio

    def _sse(payload: dict) -> str:
        return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

    settings = get_settings()
    use_custom = mode == "custom_api" and bool((custom_api_key or "").strip())
    use_server_llm = mode == "auto" and bool(settings.ENABLE_LLM_HELPER and settings.LLM_API_KEY)

    if use_custom or use_server_llm:
        api_key = (custom_api_key or "").strip() if use_custom else settings.LLM_API_KEY
        api_base = (custom_api_base or "").strip() or settings.LLM_API_BASE
        model = (custom_model or "").strip() or settings.LLM_MODEL
        try:
            safe_base = _validate_api_base(api_base)
            url = f"{safe_base}/chat/completions"
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            system_msg = (
                f"你是一位精通【{subject}】的高校辅导老师，正在针对一道错题为学生答疑。"
                "请用简洁清晰、循循善诱的中文回答学生的追问，数学公式使用 $...$ LaTeX 语法。"
            )
            messages: list[dict] = [{"role": "system", "content": system_msg}]
            first_text = f"当前错题题干参考：\n{stem_text}"
            if image_bytes:
                b64 = base64.b64encode(image_bytes).decode("ascii")
                messages.append(
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": first_text},
                            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                        ],
                    }
                )
            else:
                messages.append({"role": "user", "content": first_text})

            for h in (history or [])[-6:]:
                role = "assistant" if h.get("role") == "assistant" else "user"
                content = str(h.get("content") or "").strip()
                if content:
                    messages.append({"role": role, "content": content})
            messages.append({"role": "user", "content": user_question.strip()})

            async def _astream_req(msg_list: list[dict]):
                payload = {"model": model, "messages": msg_list, "temperature": 0.3, "stream": True}
                async with httpx.AsyncClient(timeout=60.0) as client:
                    async with client.stream("POST", url, headers=headers, json=payload) as resp:
                        resp.raise_for_status()
                        async for line in resp.aiter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            raw_chunk = line[len("data:") :].strip()
                            if raw_chunk == "[DONE]":
                                break
                            try:
                                obj = json.loads(raw_chunk)
                                delta = obj.get("choices", [{}])[0].get("delta", {}).get("content")
                                if delta:
                                    yield _sse({"delta": str(delta)})
                            except Exception:
                                continue

            try:
                async for item in _astream_req(messages):
                    yield item
            except httpx.HTTPStatusError as exc:
                if image_bytes and exc.response.status_code in {400, 404, 415, 422}:
                    messages[1] = {"role": "user", "content": first_text}
                    async for item in _astream_req(messages):
                        yield item
                else:
                    raise
            yield _sse({"done": True, "mode": "llm"})
            return
        except Exception as exc:
            yield _sse({"error": f"在线流式调用失败：{exc}"})
            yield _sse({"done": True, "mode": "error"})
            return

    diag = _run_offline_rule_engine(subject=subject, stem_text=stem_text, available_tags=[])
    q_low = user_question.lower()
    if any(k in q_low for k in ("为什么", "原因", "区别", "比较", "哪个好")):
        reply = (
            f"针对你的追问，结合【{diag['matched_rule_title']}】：\n\n"
            f"1. **为什么优先选「{diag['best_method']['name']}」**：{diag['best_method']['reason']}\n\n"
            f"2. **常见混淆与易错陷阱**：{diag['error_diagnosis']}\n\n"
            f"3. **对比其他思路**："
            + "；".join(f"「{m['name']}」适用于{m['when_to_use']}" for m in diag["available_methods"])
        )
    elif any(k in q_low for k in ("步骤", "怎么算", "详细", "怎么做", "推导")):
        reply = (
            f"【{diag['matched_rule_title']} · 分步拆解】\n\n"
            f"{diag['best_method']['steps']}\n\n"
            f"⚠️ 关键避坑点：{diag['error_diagnosis']}"
        )
    elif any(k in q_low for k in ("口诀", "记", "背", "考点", "复习")):
        reply = (
            f"【考前速记与知识点关联】\n\n"
            f"- 必背核心考点：{'、'.join(diag['associated_knowledge'])}\n"
            f"- 自检口诀：{diag['transfer_tip']}\n"
            f"- 避坑提醒：{diag['error_diagnosis']}"
        )
    else:
        reply = (
            f"【离线知识库追问回复 · {diag['matched_rule_title']}】\n\n"
            f"建议先沿最优路径「{diag['best_method']['name']}」切入：{diag['best_method']['steps']}\n\n"
            f"易错提醒：{diag['error_diagnosis']}\n\n"
            "（提示：若需针对某一行具体代数变形进行自由问答，可在上方切换「使用我自己的 API Key」开启真视觉大模型流式对话。）"
        )

    chunk_size = 14
    for i in range(0, len(reply), chunk_size):
        yield _sse({"delta": reply[i : i + chunk_size]})
        await asyncio.sleep(0.015)
    yield _sse({"done": True, "mode": "offline_rule"})

