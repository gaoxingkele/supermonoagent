"""Relay-side multi-agent conversation advice & window-title coordinator service.

Stores sanitized human/assistant conversation turns per (room, window_id) on the
relay server (stripping reasoning/thinking traces and ANSI escape codes), and
runs a 3-agent collaborative pipeline (with optional `fast` mode for background
window-title previews):
  - Agent 1 (对话梳理智能体 / dialogue_analyst):
      Organizes the recent 5-10 human/assistant turns into goal, progress, gaps,
      constraints, and a candidate window title (strictly ignoring internal
      reasoning traces and never using metaRSI templates).
  - Agent 2 (Idea 与论文检索智能体 / research_scout):
      Generates targeted search queries, fetches real arXiv papers in real time
      (bounded timeout with graceful offline degradation), and proposes novel,
      applicable ideas & paper references.
  - Agent 3 (讨论组织与最优决策智能体 / discussion_moderator):
      Moderates a structured discussion between Agent 1's grounded dialogue
      analysis and Agent 2's new ideas/papers, converging onto the optimal
      goal-oriented direction, final window title, and executable next prompt.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote_plus, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
import xml.etree.ElementTree as ET


MAX_BODY_BYTES = 512 * 1024
MAX_TURNS_PER_WINDOW = 100
DEFAULT_MAX_TURNS = 10
MIN_MAX_TURNS = 5
MAX_MAX_TURNS = 20
MAX_TURN_CHARS = 3000
MAX_LAST_OUTPUT_CHARS = 4000
MAX_TITLE_CHARS = 40
DEFAULT_TIMEOUT_SECONDS = 45.0
ARXIV_TIMEOUT_SECONDS = 5.5
DEFAULT_PROVIDER_ORDER = ('deepseek', 'qwen', 'gpt', 'glm')

_ANSI_OSC_RE = re.compile(r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)')
_ANSI_CSI_RE = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]')
_ANSI_ESC_RE = re.compile(r'\x1b[@-Z\\-_]')
_THINK_TAG_RE = re.compile(
    r'<(?:think|thinking|reasoning|thought)\b[^>]*>.*?</(?:think|thinking|reasoning|thought)>',
    re.IGNORECASE | re.DOTALL,
)
_UNCLOSED_THINK_RE = re.compile(
    r'<(?:think|thinking|reasoning|thought)\b[^>]*>.*$',
    re.IGNORECASE | re.DOTALL,
)
_CONTROL_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_SAFE_ID_RE = re.compile(r'^[A-Za-z0-9_.:@/-]{1,128}$')
_FENCED_CODE_RE = re.compile(r'(?:^|\n)[ \t]*(?:```|~~~)[^\n]*\n.*?\n[ \t]*(?:```|~~~)[ \t]*(?=\n|$)', re.DOTALL)
_UNCLOSED_FENCE_RE = re.compile(r'(?:^|\n)[ \t]*(?:```|~~~)[^\n]*\n.*$', re.DOTALL)
_DIFF_HUNK_RE = re.compile(r'^(?:diff --git |index [0-9a-f]+\.\.[0-9a-f]+|@@ -\d|--- [ab]/|\+\+\+ [ab]/)')
_CODE_LINE_PREFIX_RE = re.compile(
    r'^(?:def |class |async def |import |from \S+ import |function |const |let |var |export |return |'
    r'if\s*\(|for\s*\(|while\s*\(|switch\s*\(|try\s*\{|catch\s*\(|public |private |protected |'
    r'package |#include\b|using |struct |enum |impl |fn |pub fn |SELECT |INSERT |UPDATE |DELETE |CREATE TABLE )'
)
_SUGGESTION_HEADER_RE = re.compile(
    r'(?:下一步建议|后续建议|建议下一步|推荐下一步|可选方案|接下来可以|你可以|如果你想|如需继续|需要的话|是否需要|'
    r'next steps?|suggestions?|recommended next|follow[- ]?up|would you like|if you\'?d like|optional next)',
    re.IGNORECASE,
)
_CJK_RE = re.compile(r'[\u4e00-\u9fff]')

FAST_ADVICE_JSON_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['suggested_title', 'goal', 'progress', 'direction', 'next_prompt'],
    'properties': {
        'suggested_title': {'type': 'string'},
        'goal': {'type': 'string'},
        'progress': {'type': 'string'},
        'direction': {'type': 'string'},
        'next_prompt': {'type': 'string'},
    },
}

ANALYST_JSON_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['candidate_title', 'goal', 'progress', 'gaps', 'constraints'],
    'properties': {
        'candidate_title': {'type': 'string'},
        'goal': {'type': 'string'},
        'progress': {'type': 'string'},
        'gaps': {'type': 'array', 'items': {'type': 'string'}},
        'constraints': {'type': 'array', 'items': {'type': 'string'}},
    },
}

SCOUT_QUERY_JSON_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['queries', 'focus'],
    'properties': {
        'queries': {'type': 'array', 'items': {'type': 'string'}},
        'focus': {'type': 'string'},
    },
}

SCOUT_SYNTHESIS_JSON_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['ideas', 'papers'],
    'properties': {
        'ideas': {
            'type': 'array',
            'items': {
                'type': 'object',
                'additionalProperties': False,
                'required': ['title', 'detail', 'reference'],
                'properties': {
                    'title': {'type': 'string'},
                    'detail': {'type': 'string'},
                    'reference': {'type': 'string'},
                },
            },
        },
        'papers': {
            'type': 'array',
            'items': {
                'type': 'object',
                'additionalProperties': False,
                'required': ['title', 'year', 'url', 'relevance'],
                'properties': {
                    'title': {'type': 'string'},
                    'year': {'type': 'string'},
                    'url': {'type': 'string'},
                    'relevance': {'type': 'string'},
                },
            },
        },
    },
}

MODERATOR_JSON_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': [
        'suggested_title',
        'goal',
        'progress',
        'direction',
        'agent_suggestion_review',
        'ideas',
        'papers',
        'discussion',
        'next_prompt',
    ],
    'properties': {
        'suggested_title': {'type': 'string'},
        'goal': {'type': 'string'},
        'progress': {'type': 'string'},
        'direction': {'type': 'string'},
        'agent_suggestion_review': {'type': 'string'},
        'ideas': {
            'type': 'array',
            'items': {
                'type': 'object',
                'additionalProperties': False,
                'required': ['title', 'detail', 'reference'],
                'properties': {
                    'title': {'type': 'string'},
                    'detail': {'type': 'string'},
                    'reference': {'type': 'string'},
                },
            },
        },
        'papers': {
            'type': 'array',
            'items': {
                'type': 'object',
                'additionalProperties': False,
                'required': ['title', 'year', 'url', 'relevance'],
                'properties': {
                    'title': {'type': 'string'},
                    'year': {'type': 'string'},
                    'url': {'type': 'string'},
                    'relevance': {'type': 'string'},
                },
            },
        },
        'discussion': {'type': 'string'},
        'next_prompt': {'type': 'string'},
    },
}

SYSTEM_PROMPT = (
    '你是 SuperMonoAgent 中继协调器，负责根据单个终端窗口最近的人机对话历史与最新输出结果，'
    '生成【窗口名称建议】与【面向目标优化的结构化下一步建议】。\n'
    '严格规则：\n'
    '1. 只依据“用户输入”与“机器最终回复/停下时的最终结果”做判断，完全忽略内部推理/思考过程。\n'
    '2. 绝对不要使用 metaRSI、证伪模板、空泛方法论或脱离当前会话内容的通用套话。\n'
    '3. 从人和机器的历史交互中提炼用户真正的最终目标，识别当前进展与偏差，把执行方向逐步调整到更优目标。\n'
    '4. next_prompt 必须是一段可以直接发送给该窗口 AI/CLI 执行的结构化中文指令：目标明确、重点清晰、'
    '可直接推进下一步（可用简洁分点），不含寒暄，控制在 40~320 字。\n'
    '5. suggested_title 必须是简洁准确的中文窗口名称（4~16 个字为主，最长不超过 40 字符），'
    '能一眼看出该窗口正在做的具体任务；禁止返回“窗口1”“未命名”等泛泛名称。\n'
    '6. 只输出严格 JSON，包含且仅包含以下 5 个字符串字段：'
    'suggested_title, goal, progress, direction, next_prompt。不要输出任何 Markdown 代码块或额外说明。'
)

ANALYST_SYSTEM_PROMPT = (
    '你是多智能体协作中的【1号智能体：对话梳理智能体】。\n'
    '你的职责是精准梳理窗口最近 5~10 条人机纯文本历史（用户提问、机器回复与过程记录，已剥离代码与内部思考）：\n'
    '1. 只关注文本语义、问题、结论、过程记录与目标偏差，严禁使用 metaRSI 套话。\n'
    '2. 如果 Codex / Claude Code / Antigravity 等编程智能体自身给出了后续建议，要一并识别其意图与局限。\n'
    '3. 忠实提炼：用户真正的最终目标（goal）、已经完成的关键进展与当前停下状态（progress）、'
    '距离最优目标的主要卡点/缺口/方向偏差（gaps，1~4条）、已明确的限制条件（constraints，0~4条）、'
    '以及一个简洁准确的候选窗口名称（candidate_title，4~16个中文字符，最多40字符，禁止“窗口1”等泛泛名称）。\n'
    '4. 只输出严格 JSON：candidate_title, goal, progress, gaps, constraints。'
)

SCOUT_QUERY_SYSTEM_PROMPT = (
    '你是多智能体协作中的【2号智能体：Idea 与论文检索智能体（检索规划阶段）】。\n'
    '请根据当前窗口的人机对话内容，提炼 1~2 个最精准的英文学术/工程检索关键词短语（queries，每条 2~5 个英文词），'
    '用于在 arXiv 查找可能启发更优方案的论文与方法，并用一句中文说明检索焦点（focus）。\n'
    '只输出严格 JSON：queries, focus。'
)

SCOUT_SYNTHESIS_SYSTEM_PROMPT = (
    '你是多智能体协作中的【2号智能体：Idea 与论文检索智能体】。\n'
    '你会收到当前窗口的人机对话内容，以及实时从 arXiv 检索到的候选论文列表。\n'
    '你的职责：\n'
    '1. 提出 2~3 条有启发性的新 Idea（ideas：title, detail, reference），帮助把当前任务推向更优架构、算法或工程效果，'
    '避免空泛套话和 metaRSI 模板，必须紧扣当前对话内容且可落地。\n'
    '2. 从候选 arXiv 论文中严格筛选真正相关的 0~3 篇（papers：title, year, url, relevance）；'
    '严禁编造不存在的论文 URL，若候选论文与当前任务相关性弱，papers 可返回空数组 []，重点给出高质量的领域创新 Idea。\n'
    '3. 只输出严格 JSON：ideas, papers。'
)

MODERATOR_SYSTEM_PROMPT = (
    '你是多智能体协作中的【3号智能体：讨论组织与最优决策智能体】。\n'
    '你会同时看到：\n'
    '- 原始窗口纯文本对话与过程记录（已去除代码与推理过程）\n'
    '- 原编程智能体（Codex / Claude Code / Antigravity 等）自身给出的建议摘录（如有）\n'
    '- 1号【对话梳理智能体】整理的目标、进展、卡点与约束\n'
    '- 2号【Idea 与论文检索智能体】提出的新 Idea 与相关论文\n\n'
    '你的职责是组织一次务实、面向目标优化的内部讨论并收敛出最优结果：\n'
    '1. 严禁使用 metaRSI 套话或脱离实际的空谈；只保留真正能把当前任务推向更优解的 Idea 与论文参考（不合适的果断舍弃）。\n'
    '2. 若原编程智能体（Codex / Claude Code / Antigravity 等）自身已给出建议，必须在 agent_suggestion_review 中明确综合判断：'
    '哪些原建议合理值得采纳、哪些遗漏了更优方向或存在风险、以及你如何将其与多智能体讨论融合（若无原建议则填“当前窗口原智能体未给出显式后续建议”）。\n'
    '3. 在 discussion 中用简洁中文（2~4 句）呈现三方讨论与决策收敛过程：'
    '梳理智能体发现了什么关键点 -> 原智能体建议与 Idea/论文智能体引入的更优思路如何权衡 -> 为什么当前方向最优。\n'
    '4. 在 next_prompt 中输出一段可直接发给该窗口 AI/CLI 执行的结构化中文指令（目标明确、融合被采纳的最优思路、'
    '步骤清晰、40~360字、无寒暄）。\n'
    '5. 给出最终最优窗口名称 suggested_title（4~16字为主，<=40字符，一眼看清任务）。\n'
    '6. 只输出严格 JSON：suggested_title, goal, progress, direction, agent_suggestion_review, ideas, papers, discussion, next_prompt。'
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def strip_reasoning_text(value: str | None, *, max_chars: int = MAX_TURN_CHARS) -> str:
    if not isinstance(value, str):
        return ''
    text = _ANSI_OSC_RE.sub('', value)
    text = _ANSI_CSI_RE.sub('', text)
    text = _ANSI_ESC_RE.sub('', text)
    text = _THINK_TAG_RE.sub('', text)
    text = _UNCLOSED_THINK_RE.sub('', text)
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    text = _CONTROL_RE.sub('', text)
    lines = [line.rstrip() for line in text.split('\n')]
    compact: list[str] = []
    blank_run = 0
    for line in lines:
        if not line.strip():
            blank_run += 1
            if blank_run <= 1 and compact:
                compact.append('')
        else:
            blank_run = 0
            compact.append(line)
    cleaned = '\n'.join(compact).strip()
    if max_chars > 0 and len(cleaned) > max_chars:
        cleaned = cleaned[-max_chars:].lstrip()
    return cleaned


def clean_title(value: str | None) -> str:
    text = strip_reasoning_text(value, max_chars=120)
    text = re.sub(r'\s+', ' ', text).strip(' "\'《》【】[]「」:：-·')
    if len(text) > MAX_TITLE_CHARS:
        text = text[:MAX_TITLE_CHARS].rstrip()
    return text


def normalize_role(raw_role: str | None) -> str | None:
    if not isinstance(raw_role, str):
        return None
    role = raw_role.strip().lower()
    if role in ('user', 'human', 'user_input'):
        return 'user'
    if role in ('assistant', 'machine', 'ai', 'agent', 'assistant_final', 'final'):
        return 'assistant'
    return None


def _is_probable_code_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    # Always preserve CJK natural-language text, user prompts, and agent process markers
    if _CJK_RE.search(stripped):
        # Unless it is a raw unified diff header or single-line code with heavy syntax braces/semicolons
        if _DIFF_HUNK_RE.match(stripped):
            return True
        if (stripped.startswith(('+', '-')) and len(stripped) > 2 and stripped[1] != ' '
                and stripped.count('{') + stripped.count('}') + stripped.count(';') >= 3):
            return True
        return False
    if _DIFF_HUNK_RE.match(stripped):
        return True
    if _CODE_LINE_PREFIX_RE.match(stripped):
        return True
    if re.match(r'^(?:Traceback \(most recent call last\):|File "[^"]+", line \d+|at \S+\s*\([^)]+:\d+:\d+\))', stripped):
        return True
    if stripped.startswith(('+', '-')) and len(stripped) > 1 and not stripped.startswith(('- ', '+ ', '-- ')):
        if any(ch in stripped for ch in ('(', ')', '{', '}', ';', '=>', '==', '!=', '::', '->')):
            return True
    # Pure punctuation / brace / JSON-object code lines without natural-language prose
    if len(stripped) >= 12:
        code_syms = sum(stripped.count(ch) for ch in '{}[]();=<>\\|/*&^%$~`')
        if code_syms >= 4 and code_syms / max(1, len(stripped)) >= 0.22:
            return True
    if re.fullmatch(r'[\{\}\[\]\(\),;]+', stripped):
        return True
    return False


def strip_code_and_reasoning_text(value: str | None, *, max_chars: int = MAX_TURN_CHARS) -> str:
    """Keep natural-language dialogue & process records; strip ANSI, thinking traces, code blocks, and diffs."""
    base = strip_reasoning_text(value, max_chars=max(max_chars * 3, 12000))
    if not base:
        return ''
    text = _FENCED_CODE_RE.sub('\n', base)
    text = _UNCLOSED_FENCE_RE.sub('\n', text)
    in_diff = False
    kept: list[str] = []
    blank_run = 0
    for raw_line in text.split('\n'):
        stripped = raw_line.strip()
        if not stripped:
            in_diff = False
            blank_run += 1
            if blank_run <= 1 and kept:
                kept.append('')
            continue
        if _DIFF_HUNK_RE.match(stripped):
            in_diff = True
            continue
        if in_diff and (stripped.startswith(('+', '-', ' ')) or _is_probable_code_line(raw_line)):
            continue
        in_diff = False
        if _is_probable_code_line(raw_line):
            continue
        blank_run = 0
        kept.append(raw_line.rstrip())
    cleaned = '\n'.join(kept).strip()
    if max_chars > 0 and len(cleaned) > max_chars:
        cleaned = cleaned[-max_chars:].lstrip()
    return cleaned


def extract_native_agent_suggestions(turns: list[dict], last_output: str = '') -> list[str]:
    """Extract self-generated next-step suggestions from Codex / Claude Code / Antigravity outputs."""
    sources: list[str] = []
    for turn in reversed(turns or []):
        if turn.get('role') == 'assistant' and turn.get('content'):
            sources.append(str(turn['content']))
            if len(sources) >= 2:
                break
    if last_output:
        sources.insert(0, str(last_output))

    found: list[str] = []
    seen: set[str] = set()
    for raw in sources:
        text = strip_code_and_reasoning_text(raw, max_chars=3600)
        if not text:
            continue
        lines = [ln.strip() for ln in text.split('\n') if ln.strip()]
        capturing = 0
        for line in lines:
            if _SUGGESTION_HEADER_RE.search(line):
                capturing = 5
                # If the cue line itself carries substantive suggestion content (>12 chars), capture it
                clean_line = re.sub(r'^[#>*•▸\-]+\s*', '', line).strip()
                if len(clean_line) >= 12:
                    key = clean_line.lower()[:80]
                    if key not in seen:
                        seen.add(key)
                        found.append(clean_line[:220])
                continue
            if capturing > 0:
                if re.match(r'^(?:[-*•▸▪]|\d+[.)、]|[（(]\d+[）)])\s*', line):
                    clean_item = re.sub(r'^(?:[-*•▸▪]|\d+[.)、]|[（(]\d+[）)])\s*', '', line).strip()
                    if len(clean_item) >= 6:
                        key = clean_item.lower()[:80]
                        if key not in seen:
                            seen.add(key)
                            found.append(clean_item[:220])
                    capturing -= 1
                elif line.startswith(('#', '›', '用户', 'User')):
                    capturing = 0
                else:
                    capturing -= 1
            if len(found) >= 5:
                break
        if len(found) >= 5:
            break
    return found[:5]


def sanitize_turns(raw_turns) -> list[dict]:
    if not isinstance(raw_turns, list):
        return []
    result: list[dict] = []
    for item in raw_turns[-MAX_TURNS_PER_WINDOW:]:
        if not isinstance(item, dict):
            continue
        role = normalize_role(item.get('role') or item.get('kind') or item.get('actor'))
        if not role:
            continue
        content = strip_code_and_reasoning_text(
            item.get('content') or item.get('text') or item.get('preview'),
            max_chars=MAX_TURN_CHARS,
        )
        if not content:
            continue
        source_key = str(item.get('source_key') or item.get('event_id') or '').strip()[:128]
        if not source_key:
            digest = hashlib.sha256(f'{role}\0{content}'.encode('utf-8')).hexdigest()[:24]
            source_key = f'auto:{digest}'
        created_at = str(item.get('created_at') or item.get('observed_at') or '').strip()[:64] or utc_now_iso()
        result.append({
            'role': role,
            'content': content,
            'source_key': source_key,
            'created_at': created_at,
        })
    return result


def parse_provider_env(path: Path | None) -> dict[str, str]:
    values: dict[str, str] = {}
    if path is not None and path.is_file():
        raw = path.read_text(encoding='utf-8-sig')
        for line in raw.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith('#'):
                continue
            if stripped.lower().startswith('export '):
                stripped = stripped[7:].strip()
            if '=' not in stripped:
                continue
            key, val = stripped.split('=', 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                val = val[1:-1]
            if key and val:
                values[key.upper()] = val
    for env_key in (
        'DEEPSEEK_API_KEY', 'DEEPSEEK_MODEL', 'DEEPSEEK_BASE_URL', 'DEEPSEEK',
        'QWEN_API_KEY', 'QWEN_MODEL', 'QWEN_BASE_URL', 'QWEN',
        'OPENAI_API_KEY', 'OPENAI_MODEL', 'OPENAI_BASE_URL', 'GPT_API_KEY', 'GPT_MODEL', 'GPT_BASE_URL',
        'GLM_API_KEY', 'GLM_MODEL', 'GLM_BASE_URL', 'GLM',
        'ADVICE_PROVIDER_ORDER',
    ):
        env_val = os.environ.get(env_key, '').strip()
        if env_val and env_key not in values:
            values[env_key] = env_val
    return values


def build_providers(config: dict[str, str]) -> tuple[dict[str, dict], list[str]]:
    providers: dict[str, dict] = {}
    deepseek_key = config.get('DEEPSEEK_API_KEY') or config.get('DEEPSEEK') or ''
    if deepseek_key:
        providers['deepseek'] = {
            'id': 'deepseek',
            'label': 'DeepSeek',
            'api_key': deepseek_key,
            'model': config.get('DEEPSEEK_MODEL') or 'deepseek-v4-pro',
            'base_url': (config.get('DEEPSEEK_BASE_URL') or 'https://api.deepseek.com').rstrip('/'),
        }

    qwen_key = config.get('QWEN_API_KEY') or config.get('QWEN') or ''
    if qwen_key:
        providers['qwen'] = {
            'id': 'qwen',
            'label': '千问',
            'api_key': qwen_key,
            'model': config.get('QWEN_MODEL') or 'qwen4-max',
            'base_url': (
                config.get('QWEN_BASE_URL')
                or 'https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1'
            ).rstrip('/'),
        }

    gpt_key = config.get('OPENAI_API_KEY') or config.get('GPT_API_KEY') or ''
    if gpt_key:
        providers['gpt'] = {
            'id': 'gpt',
            'label': 'GPT',
            'api_key': gpt_key,
            'model': config.get('OPENAI_MODEL') or config.get('GPT_MODEL') or 'gpt-4o-mini',
            'base_url': (
                config.get('OPENAI_BASE_URL')
                or config.get('GPT_BASE_URL')
                or 'https://api.openai.com/v1'
            ).rstrip('/'),
        }

    glm_key = config.get('GLM_API_KEY') or config.get('GLM') or ''
    if glm_key:
        providers['glm'] = {
            'id': 'glm',
            'label': 'GLM',
            'api_key': glm_key,
            'model': config.get('GLM_MODEL') or 'glm-5.4',
            'base_url': (config.get('GLM_BASE_URL') or 'https://open.bigmodel.cn/api/paas/v4').rstrip('/'),
        }

    raw_order = config.get('ADVICE_PROVIDER_ORDER', '')
    if raw_order:
        order = [item.strip().lower() for item in raw_order.split(',') if item.strip().lower() in providers]
    else:
        order = [item for item in DEFAULT_PROVIDER_ORDER if item in providers]
    for pid in providers:
        if pid not in order:
            order.append(pid)
    return providers, order


def extract_json_object(raw_text: str) -> dict:
    cleaned = strip_reasoning_text(raw_text, max_chars=24000)
    if cleaned.startswith('```'):
        cleaned = re.sub(r'^```(?:json)?\s*', '', cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r'\s*```$', '', cleaned)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    start = cleaned.find('{')
    end = cleaned.rfind('}')
    if start != -1 and end > start:
        parsed = json.loads(cleaned[start:end + 1])
        if isinstance(parsed, dict):
            return parsed
    raise ValueError('Model did not return a valid JSON object')


def sanitize_ideas(raw_ideas) -> list[dict]:
    if not isinstance(raw_ideas, list):
        return []
    out: list[dict] = []
    for item in raw_ideas[:4]:
        if isinstance(item, str):
            text = strip_reasoning_text(item, max_chars=240)
            if text:
                out.append({'title': text[:48], 'detail': text, 'reference': ''})
            continue
        if not isinstance(item, dict):
            continue
        title = strip_reasoning_text(item.get('title'), max_chars=80)
        detail = strip_reasoning_text(item.get('detail') or item.get('description'), max_chars=320)
        ref = strip_reasoning_text(item.get('reference') or item.get('paper'), max_chars=160)
        if title or detail:
            out.append({'title': title or detail[:48], 'detail': detail or title, 'reference': ref})
    return out


def sanitize_papers(raw_papers, *, allowed_urls: set[str] | None = None) -> list[dict]:
    if not isinstance(raw_papers, list):
        return []
    out: list[dict] = []
    for item in raw_papers[:4]:
        if not isinstance(item, dict):
            continue
        title = strip_reasoning_text(item.get('title'), max_chars=200)
        year = strip_reasoning_text(str(item.get('year') or ''), max_chars=12)
        url = strip_reasoning_text(item.get('url'), max_chars=260)
        relevance = strip_reasoning_text(item.get('relevance') or item.get('reason'), max_chars=240)
        if not title:
            continue
        if url and not url.startswith(('https://arxiv.org/', 'http://arxiv.org/')):
            url = ''
        if allowed_urls is not None and url and url not in allowed_urls:
            # Never keep hallucinated URLs not returned by real search
            url = ''
        out.append({'title': title, 'year': year, 'url': url, 'relevance': relevance})
    return out


def validate_advice_payload(
    data: dict,
    fallback_title: str = '',
    *,
    allowed_paper_urls: set[str] | None = None,
    native_agent_suggestions: list[str] | None = None,
) -> dict:
    suggested_title = clean_title(data.get('suggested_title')) or clean_title(fallback_title) or '当前任务窗口'
    goal = strip_reasoning_text(data.get('goal'), max_chars=400)
    progress = strip_reasoning_text(data.get('progress'), max_chars=500)
    direction = strip_reasoning_text(data.get('direction'), max_chars=500)
    agent_suggestion_review = strip_reasoning_text(data.get('agent_suggestion_review'), max_chars=500)
    discussion = strip_reasoning_text(data.get('discussion'), max_chars=700)
    next_prompt = strip_reasoning_text(data.get('next_prompt'), max_chars=2000)
    if not next_prompt:
        raise ValueError('Model returned empty next_prompt')
    return {
        'suggested_title': suggested_title,
        'goal': goal or '明确并推进当前窗口的核心任务目标',
        'progress': progress or '已完成上一轮交互，等待下一步具体指示',
        'direction': direction or '聚焦当前目标缺口，按可执行步骤收敛',
        'agent_suggestion_review': agent_suggestion_review,
        'native_agent_suggestions': list(native_agent_suggestions or []),
        'ideas': sanitize_ideas(data.get('ideas')),
        'papers': sanitize_papers(data.get('papers'), allowed_urls=allowed_paper_urls),
        'discussion': discussion,
        'next_prompt': next_prompt,
    }


def search_arxiv_papers(queries: list[str], *, max_results: int = 4, timeout: float = ARXIV_TIMEOUT_SECONDS) -> list[dict]:
    """Query the public arXiv Atom API for relevant recent papers (bounded timeout)."""
    clean_queries: list[str] = []
    for q in queries[:2]:
        s = re.sub(r'[^A-Za-z0-9\s._-]', ' ', str(q or '')).strip()
        s = re.sub(r'\s+', ' ', s)
        if len(s) >= 3:
            clean_queries.append(s[:120])
    if not clean_queries:
        return []

    opener = build_opener(ProxyHandler({}))
    seen_urls: set[str] = set()
    papers: list[dict] = []
    ns = {'a': 'http://www.w3.org/2005/Atom'}

    for query in clean_queries:
        if len(papers) >= max_results:
            break
        encoded = quote_plus(query)
        url = (
            f'https://export.arxiv.org/api/query?search_query=all:{encoded}'
            f'&start=0&max_results={max_results}&sortBy=relevance&sortOrder=descending'
        )
        req = Request(url, headers={'User-Agent': 'SuperMonoAgent-AdviceScout/1'})
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read(256 * 1024)
            root = ET.fromstring(raw)
        except Exception:
            continue
        for entry in root.findall('a:entry', ns):
            title = re.sub(r'\s+', ' ', entry.findtext('a:title', '', ns)).strip()
            entry_id = entry.findtext('a:id', '', ns).strip()
            published = entry.findtext('a:published', '', ns).strip()
            summary = re.sub(r'\s+', ' ', entry.findtext('a:summary', '', ns)).strip()
            if not title or not entry_id:
                continue
            if entry_id.startswith('http://arxiv.org/'):
                entry_id = 'https://' + entry_id[len('http://'):]
            if entry_id in seen_urls:
                continue
            seen_urls.add(entry_id)
            papers.append({
                'title': title[:200],
                'year': published[:4] if len(published) >= 4 else '',
                'url': entry_id,
                'summary': summary[:420],
            })
            if len(papers) >= max_results:
                break
    return papers


def _http_post_json(url: str, payload: dict, api_key: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict:
    opener = build_opener(ProxyHandler({}))
    body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    req = Request(
        url,
        data=body,
        method='POST',
        headers={
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'User-Agent': 'SuperMonoAgent-AdviceCoordinator/2',
        },
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(256 * 1024)
    except HTTPError as exc:
        detail = ''
        try:
            detail = exc.read(1024).decode('utf-8', errors='replace')
        except Exception:
            pass
        raise RuntimeError(f'HTTP {exc.code}: {detail[:240]}') from None
    except URLError as exc:
        raise RuntimeError(f'Network error: {exc.reason}') from None
    return json.loads(raw.decode('utf-8'))


def _call_deepseek_responses(
    spec: dict,
    *,
    system_prompt: str,
    user_content: str,
    schema_name: str,
    json_schema: dict,
    max_tokens: int,
    timeout: float,
) -> str:
    url = spec['base_url'] + '/responses'
    payload = {
        'model': spec['model'],
        'instructions': system_prompt,
        'input': user_content,
        'max_output_tokens': max_tokens,
        'reasoning': {'effort': 'none'},
        'stream': False,
        'tools': [],
        'tool_choice': 'none',
        'text': {
            'format': {
                'type': 'json_schema',
                'name': schema_name,
                'schema': json_schema,
                'strict': True,
            }
        },
    }
    envelope = _http_post_json(url, payload, spec['api_key'], timeout=timeout)
    fragments: list[str] = []
    for item in envelope.get('output') or []:
        if not isinstance(item, dict) or item.get('type') != 'message':
            continue
        for part in item.get('content') or []:
            if isinstance(part, dict) and part.get('type') in ('output_text', 'text') and isinstance(part.get('text'), str):
                fragments.append(part['text'])
    if not fragments and isinstance(envelope.get('output_text'), str):
        fragments.append(envelope['output_text'])
    text = ''.join(fragments).strip()
    if not text:
        raise RuntimeError('Empty response from DeepSeek Responses API')
    return text


def _call_chat_completions(
    spec: dict,
    *,
    system_prompt: str,
    user_content: str,
    max_tokens: int,
    timeout: float,
) -> str:
    base = spec['base_url']
    url = base if base.endswith('/chat/completions') else f'{base}/chat/completions'
    payload: dict = {
        'model': spec['model'],
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_content},
        ],
        'stream': False,
        'response_format': {'type': 'json_object'},
    }
    pid = spec['id']
    if pid == 'glm':
        payload['max_tokens'] = max_tokens
        payload['reasoning_effort'] = 'low'
    elif pid in ('qwen', 'deepseek'):
        payload['max_tokens'] = max_tokens
    else:
        payload['max_completion_tokens'] = max_tokens
    envelope = _http_post_json(url, payload, spec['api_key'], timeout=timeout)
    choices = envelope.get('choices') or []
    if not choices or not isinstance(choices[0], dict):
        raise RuntimeError('Empty choices from Chat Completions API')
    msg = choices[0].get('message') or {}
    content = msg.get('content')
    if isinstance(content, list):
        content = ''.join(part.get('text', '') for part in content if isinstance(part, dict))
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError('Empty content from Chat Completions API')
    return content


def invoke_structured_json(
    spec: dict,
    *,
    system_prompt: str,
    user_content: str,
    schema_name: str,
    json_schema: dict,
    max_tokens: int = 1200,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict:
    if (
        spec['id'] == 'deepseek'
        and spec['model'] in ('deepseek-v4-pro', 'deepseek-flash')
        and not spec['base_url'].endswith('/chat/completions')
    ):
        try:
            raw_text = _call_deepseek_responses(
                spec,
                system_prompt=system_prompt,
                user_content=user_content,
                schema_name=schema_name,
                json_schema=json_schema,
                max_tokens=max_tokens,
                timeout=timeout,
            )
        except Exception:
            raw_text = _call_chat_completions(
                spec,
                system_prompt=system_prompt,
                user_content=user_content,
                max_tokens=max_tokens,
                timeout=timeout,
            )
    else:
        raw_text = _call_chat_completions(
            spec,
            system_prompt=system_prompt,
            user_content=user_content,
            max_tokens=max_tokens,
            timeout=timeout,
        )
    return extract_json_object(raw_text)


def invoke_provider(spec: dict, user_content: str, fallback_title: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict:
    parsed = invoke_structured_json(
        spec,
        system_prompt=SYSTEM_PROMPT,
        user_content=user_content,
        schema_name='window_goal_advice',
        json_schema=FAST_ADVICE_JSON_SCHEMA,
        max_tokens=1200,
        timeout=timeout,
    )
    return validate_advice_payload(parsed, fallback_title=fallback_title)


def build_coordinator_input(
    *,
    window_title: str,
    agent: str,
    turns: list[dict],
    last_output: str,
    native_agent_suggestions: list[str] | None = None,
) -> str:
    lines: list[str] = [
        f'当前窗口名称：{window_title or "未命名窗口"}',
        f'窗口类型/工具：{agent or "terminal"}',
        '',
    ]
    if turns:
        lines.append(f'以下为该窗口最近 {len(turns)} 条人机对话记录（纯文本与过程记录，已去除代码块、diff 与内部思考，按时间从旧到新排列）：')
        for idx, turn in enumerate(turns, 1):
            speaker = '用户输入' if turn['role'] == 'user' else '机器回复与过程记录'
            lines.append(f'[{idx}] {speaker}：\n{turn["content"]}')
            lines.append('')
    if last_output:
        lines.append('以下为该窗口当前停下时的最后纯文本结果与过程记录（已去除终端控制符、代码块与推理过程）：')
        lines.append(last_output)
        lines.append('')
    if native_agent_suggestions:
        lines.append('以下为原编程智能体（Codex / Claude Code / Antigravity 等）自身给出的建议摘录（请纳入综合判断，合理则吸收优化，有偏差则修正）：')
        for idx, item in enumerate(native_agent_suggestions, 1):
            lines.append(f'({idx}) {item}')
        lines.append('')
    if not turns and not last_output:
        lines.append('当前窗口暂无足够对话内容，请基于窗口名称给出简洁明确的目标确认指令和合适窗口名。')
    return '\n'.join(lines)


class AdviceStore:
    """Thread-safe SQLite WAL store for sanitized window conversation turns and latest advice."""

    def __init__(self, db_path: Path):
        self._path = Path(db_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA synchronous=NORMAL')
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                '''
                CREATE TABLE IF NOT EXISTS turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room TEXT NOT NULL,
                    window_id TEXT NOT NULL,
                    session_id TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_turns_unique
                    ON turns(room, window_id, source_key);
                CREATE INDEX IF NOT EXISTS idx_turns_lookup
                    ON turns(room, window_id, id DESC);

                CREATE TABLE IF NOT EXISTS window_meta (
                    room TEXT NOT NULL,
                    window_id TEXT NOT NULL,
                    session_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    agent TEXT NOT NULL DEFAULT '',
                    cwd TEXT NOT NULL DEFAULT '',
                    last_output TEXT NOT NULL DEFAULT '',
                    last_advice_json TEXT NOT NULL DEFAULT '',
                    last_fingerprint TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (room, window_id)
                );
                '''
            )

    def ingest_turns(
        self,
        *,
        room: str,
        window_id: str,
        turns: list[dict],
        session_id: str = '',
        title: str = '',
        agent: str = '',
        cwd: str = '',
        last_output: str = '',
    ) -> int:
        clean_turns = sanitize_turns(turns)
        clean_out = strip_code_and_reasoning_text(last_output, max_chars=MAX_LAST_OUTPUT_CHARS)
        now = utc_now_iso()
        inserted = 0
        with self._lock, self._connect() as conn:
            for turn in clean_turns:
                cur = conn.execute(
                    'INSERT OR IGNORE INTO turns(room, window_id, session_id, role, content, source_key, created_at) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?)',
                    (room, window_id, session_id, turn['role'], turn['content'], turn['source_key'], turn['created_at']),
                )
                inserted += cur.rowcount
            conn.execute(
                'DELETE FROM turns WHERE room=? AND window_id=? AND id NOT IN ('
                'SELECT id FROM turns WHERE room=? AND window_id=? ORDER BY id DESC LIMIT ?)',
                (room, window_id, room, window_id, MAX_TURNS_PER_WINDOW),
            )
            existing = conn.execute(
                'SELECT session_id, title, agent, cwd, last_output, last_advice_json, last_fingerprint '
                'FROM window_meta WHERE room=? AND window_id=?',
                (room, window_id),
            ).fetchone()
            if existing:
                conn.execute(
                    'UPDATE window_meta SET session_id=?, title=?, agent=?, cwd=?, last_output=?, updated_at=? '
                    'WHERE room=? AND window_id=?',
                    (
                        session_id or existing['session_id'],
                        title or existing['title'],
                        agent or existing['agent'],
                        cwd or existing['cwd'],
                        clean_out if clean_out else existing['last_output'],
                        now,
                        room,
                        window_id,
                    ),
                )
            else:
                conn.execute(
                    'INSERT INTO window_meta(room, window_id, session_id, title, agent, cwd, last_output, updated_at) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    (room, window_id, session_id, title, agent, cwd, clean_out, now),
                )
        return inserted

    def recent_turns(self, room: str, window_id: str, limit: int = DEFAULT_MAX_TURNS) -> list[dict]:
        bounded = max(1, min(MAX_MAX_TURNS, int(limit)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                'SELECT role, content, source_key, created_at FROM turns '
                'WHERE room=? AND window_id=? ORDER BY id DESC LIMIT ?',
                (room, window_id, bounded),
            ).fetchall()
        rows.reverse()
        return [dict(row) for row in rows]

    def get_window_meta(self, room: str, window_id: str) -> dict | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                'SELECT * FROM window_meta WHERE room=? AND window_id=?',
                (room, window_id),
            ).fetchone()
        return dict(row) if row else None

    def save_advice(self, room: str, window_id: str, advice: dict, fingerprint: str) -> None:
        now = utc_now_iso()
        serialized = json.dumps(advice, ensure_ascii=False, separators=(',', ':'))
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                'SELECT 1 FROM window_meta WHERE room=? AND window_id=?',
                (room, window_id),
            ).fetchone()
            if existing:
                conn.execute(
                    'UPDATE window_meta SET last_advice_json=?, last_fingerprint=?, updated_at=? '
                    'WHERE room=? AND window_id=?',
                    (serialized, fingerprint, now, room, window_id),
                )
            else:
                conn.execute(
                    'INSERT INTO window_meta(room, window_id, last_advice_json, last_fingerprint, updated_at) '
                    'VALUES (?, ?, ?, ?, ?)',
                    (room, window_id, serialized, fingerprint, now),
                )

    def latest_for_room(self, room: str) -> dict[str, dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                'SELECT window_id, session_id, title, agent, last_advice_json, last_fingerprint, updated_at '
                'FROM window_meta WHERE room=? ORDER BY updated_at DESC LIMIT 200',
                (room,),
            ).fetchall()
        out: dict[str, dict] = {}
        for row in rows:
            advice = None
            if row['last_advice_json']:
                try:
                    advice = json.loads(row['last_advice_json'])
                except ValueError:
                    advice = None
            if not isinstance(advice, dict):
                continue
            out[row['window_id']] = {
                'window_id': row['window_id'],
                'session_id': row['session_id'],
                'title': row['title'],
                'agent': row['agent'],
                'fingerprint': row['last_fingerprint'],
                'updated_at': row['updated_at'],
                **advice,
            }
        return out


class AdviceCoordinator:
    """Orchestrates relay-side history lookup, 3-agent collaboration, fallback, and caching."""

    def __init__(
        self,
        store: AdviceStore,
        providers: dict[str, dict],
        provider_order: list[str],
        *,
        invoker=None,
        json_invoker=invoke_structured_json,
        paper_searcher=search_arxiv_papers,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ):
        self.store = store
        self.providers = providers
        self.provider_order = list(provider_order)
        self._legacy_invoker = invoker
        self._json_invoker = json_invoker
        self._paper_searcher = paper_searcher
        self._timeout = timeout
        self._feishu_hook_url = os.environ.get('FEISHU_GATEWAY_URL', 'http://127.0.0.1:18827/internal/advice-ready').strip()
        self._bg_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix='advice-auto')
        self._inflight_lock = threading.Lock()
        self._inflight: dict[tuple[str, str], str] = {}

    def _notify_feishu_async(self, record: dict, fingerprint: str) -> None:
        url = self._feishu_hook_url
        if not url:
            return
        payload = {**record, 'fingerprint': fingerprint}

        def _send():
            try:
                opener = build_opener(ProxyHandler({}))
                body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                req = Request(url, data=body, method='POST', headers={'Content-Type': 'application/json'})
                with opener.open(req, timeout=4.0):
                    pass
            except Exception:
                pass

        threading.Thread(target=_send, name='feishu-hook', daemon=True).start()

    def is_pending(self, room: str, window_id: str) -> bool:
        with self._inflight_lock:
            return (room, window_id) in self._inflight

    def pending_windows_for_room(self, room: str) -> list[str]:
        with self._inflight_lock:
            return sorted(wid for (r, wid) in self._inflight if r == room)

    def get_latest(self, room: str, window_id: str) -> dict:
        meta = self.store.get_window_meta(room, window_id)
        advice = None
        if meta and meta.get('last_advice_json'):
            try:
                parsed = json.loads(meta['last_advice_json'])
                if isinstance(parsed, dict) and parsed.get('next_prompt'):
                    advice = parsed
            except ValueError:
                advice = None
        return {
            'ok': True,
            'room': room,
            'window_id': window_id,
            'pending': self.is_pending(room, window_id),
            'advice': advice,
        }

    def list_providers(self) -> list[dict]:
        return [
            {'id': pid, 'label': self.providers[pid]['label'], 'model': self.providers[pid]['model']}
            for pid in self.provider_order
            if pid in self.providers
        ]

    def _ordered_candidates(self, requested: str) -> list[dict]:
        req = (requested or 'auto').strip().lower()
        if req and req != 'auto' and req in self.providers:
            order = [req] + [pid for pid in self.provider_order if pid != req]
        else:
            order = list(self.provider_order)
        return [self.providers[pid] for pid in order if pid in self.providers]

    def _call_role_with_fallback(
        self,
        candidates: list[dict],
        *,
        system_prompt: str,
        user_content: str,
        schema_name: str,
        json_schema: dict,
        max_tokens: int = 1200,
    ) -> tuple[dict, dict]:
        errors: list[str] = []
        for spec in candidates:
            try:
                parsed = self._json_invoker(
                    spec,
                    system_prompt=system_prompt,
                    user_content=user_content,
                    schema_name=schema_name,
                    json_schema=json_schema,
                    max_tokens=max_tokens,
                    timeout=self._timeout,
                )
                return parsed, spec
            except Exception as exc:
                errors.append(f"{spec['id']}({spec['model']}): {exc}")
                continue
        raise RuntimeError('All configured LLM providers failed: ' + ' ; '.join(errors))

    def _run_dialogue_analyst(self, candidates: list[dict], dialogue_context: str) -> tuple[dict, dict]:
        parsed, spec = self._call_role_with_fallback(
            candidates,
            system_prompt=ANALYST_SYSTEM_PROMPT,
            user_content=dialogue_context + '\n请输出严格 JSON（candidate_title, goal, progress, gaps, constraints）。',
            schema_name='dialogue_analyst_output',
            json_schema=ANALYST_JSON_SCHEMA,
            max_tokens=900,
        )
        analysis = {
            'candidate_title': clean_title(parsed.get('candidate_title')),
            'goal': strip_reasoning_text(parsed.get('goal'), max_chars=400),
            'progress': strip_reasoning_text(parsed.get('progress'), max_chars=500),
            'gaps': [strip_reasoning_text(g, max_chars=240) for g in (parsed.get('gaps') or [])[:4] if strip_reasoning_text(g, max_chars=240)],
            'constraints': [strip_reasoning_text(c, max_chars=200) for c in (parsed.get('constraints') or [])[:4] if strip_reasoning_text(c, max_chars=200)],
        }
        return analysis, spec

    def _run_research_scout(self, candidates: list[dict], dialogue_context: str) -> tuple[dict, dict, set[str]]:
        # Step 1: Extract concise arXiv search queries from dialogue
        queries: list[str] = []
        focus = ''
        used_spec = candidates[0]
        try:
            q_parsed, used_spec = self._call_role_with_fallback(
                candidates,
                system_prompt=SCOUT_QUERY_SYSTEM_PROMPT,
                user_content=dialogue_context + '\n请输出严格 JSON（queries, focus）。',
                schema_name='research_scout_queries',
                json_schema=SCOUT_QUERY_JSON_SCHEMA,
                max_tokens=240,
            )
            queries = [str(q).strip() for q in (q_parsed.get('queries') or []) if str(q).strip()][:2]
            focus = strip_reasoning_text(q_parsed.get('focus'), max_chars=200)
        except Exception:
            queries = []

        # Step 2: Live arXiv search (bounded timeout; graceful fallback if unavailable)
        fetched_papers: list[dict] = []
        if queries and self._paper_searcher:
            try:
                fetched_papers = self._paper_searcher(queries, max_results=4, timeout=ARXIV_TIMEOUT_SECONDS) or []
            except Exception:
                fetched_papers = []
        allowed_urls = {p['url'] for p in fetched_papers if isinstance(p, dict) and p.get('url')}

        # Step 3: Synthesize applicable novel ideas & filter relevant papers
        paper_lines = []
        if fetched_papers:
            paper_lines.append('以下为刚刚从 arXiv 实时检索到的候选论文（请仅保留真正相关的，切勿编造 URL）：')
            for idx, p in enumerate(fetched_papers, 1):
                paper_lines.append(
                    f"[{idx}] ({p.get('year', '')}) {p.get('title', '')}\n"
                    f"URL: {p.get('url', '')}\n"
                    f"摘要: {p.get('summary', '')}\n"
                )
        else:
            paper_lines.append('本次未能获取到实时 arXiv 候选论文，请基于你的领域研究与工程经验提出 2~3 条高质量创新 Idea，papers 返回空数组 []。')

        scout_input = (
            dialogue_context
            + (f'\n检索焦点：{focus}\n' if focus else '\n')
            + '\n'.join(paper_lines)
            + '\n请输出严格 JSON（ideas, papers）。'
        )
        parsed, used_spec = self._call_role_with_fallback(
            candidates,
            system_prompt=SCOUT_SYNTHESIS_SYSTEM_PROMPT,
            user_content=scout_input,
            schema_name='research_scout_output',
            json_schema=SCOUT_SYNTHESIS_JSON_SCHEMA,
            max_tokens=1100,
        )
        research = {
            'queries': queries,
            'papers_fetched': len(fetched_papers),
            'ideas': sanitize_ideas(parsed.get('ideas')),
            'papers': sanitize_papers(parsed.get('papers'), allowed_urls=allowed_urls),
        }
        return research, used_spec, allowed_urls

    def _run_multi_agent(
        self,
        candidates: list[dict],
        *,
        dialogue_context: str,
        fallback_title: str,
        native_agent_suggestions: list[str] | None = None,
    ) -> tuple[dict, dict, list[dict]]:
        # Stage 1: Run Agent 1 (对话梳理) and Agent 2 (Idea & 论文检索) in parallel
        analyst_result: dict | None = None
        analyst_spec: dict | None = None
        scout_result: dict = {'queries': [], 'papers_fetched': 0, 'ideas': [], 'papers': []}
        scout_spec: dict | None = None
        allowed_urls: set[str] = set()

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_analyst = pool.submit(self._run_dialogue_analyst, candidates, dialogue_context)
            fut_scout = pool.submit(self._run_research_scout, candidates, dialogue_context)
            try:
                analyst_result, analyst_spec = fut_analyst.result()
            except Exception:
                analyst_result = None
            try:
                scout_result, scout_spec, allowed_urls = fut_scout.result()
            except Exception:
                scout_result = {'queries': [], 'papers_fetched': 0, 'ideas': [], 'papers': []}
                allowed_urls = set()

        # Stage 2: Agent 3 (讨论组织与最优决策智能体) synthesizes and converges
        mod_sections = [
            '=== 原始窗口对话摘要 ===',
            dialogue_context,
            '',
            '=== 1号智能体（对话梳理智能体）汇报 ===',
            json.dumps(analyst_result or {'note': '梳理阶段降级，请直接依据原始对话'}, ensure_ascii=False, indent=2),
            '',
            '=== 2号智能体（Idea 与论文检索智能体）汇报 ===',
            json.dumps(
                {'ideas': scout_result.get('ideas', []), 'papers': scout_result.get('papers', [])},
                ensure_ascii=False,
                indent=2,
            ),
            '',
            '请组织多方讨论并输出最终收敛的最优严格 JSON（suggested_title, goal, progress, direction, agent_suggestion_review, ideas, papers, discussion, next_prompt）。',
        ]
        mod_parsed, mod_spec = self._call_role_with_fallback(
            candidates,
            system_prompt=MODERATOR_SYSTEM_PROMPT,
            user_content='\n'.join(mod_sections),
            schema_name='discussion_moderator_output',
            json_schema=MODERATOR_JSON_SCHEMA,
            max_tokens=1600,
        )
        advice = validate_advice_payload(
            mod_parsed,
            fallback_title=(analyst_result or {}).get('candidate_title') or fallback_title,
            allowed_paper_urls=allowed_urls,
            native_agent_suggestions=native_agent_suggestions,
        )
        if not advice['ideas'] and scout_result.get('ideas'):
            advice['ideas'] = scout_result['ideas'][:2]
        if not advice['papers'] and scout_result.get('papers'):
            advice['papers'] = scout_result['papers'][:2]

        agents_meta = [
            {
                'role': 'dialogue_analyst',
                'name': '对话梳理智能体',
                'provider': (analyst_spec or mod_spec)['id'],
                'model': (analyst_spec or mod_spec)['model'],
                'ok': analyst_result is not None,
            },
            {
                'role': 'research_scout',
                'name': 'Idea与论文智能体',
                'provider': (scout_spec or mod_spec)['id'],
                'model': (scout_spec or mod_spec)['model'],
                'ok': scout_spec is not None,
                'papers_fetched': scout_result.get('papers_fetched', 0),
                'ideas_count': len(scout_result.get('ideas', [])),
                'queries': scout_result.get('queries', []),
            },
            {
                'role': 'discussion_moderator',
                'name': '讨论决策智能体',
                'provider': mod_spec['id'],
                'model': mod_spec['model'],
                'ok': True,
            },
        ]
        return advice, mod_spec, agents_meta

    def suggest(self, payload: dict) -> dict:
        room = str(payload.get('room') or '').strip()
        window_id = str(payload.get('window_id') or payload.get('session_id') or '').strip()
        if not room or not _SAFE_ID_RE.fullmatch(room):
            raise ValueError('Invalid or missing room')
        if not window_id or not _SAFE_ID_RE.fullmatch(window_id):
            raise ValueError('Invalid or missing window_id')

        session_id = str(payload.get('session_id') or '').strip()[:128]
        window_title = strip_reasoning_text(payload.get('window_title') or payload.get('title') or '', max_chars=80)
        agent = strip_reasoning_text(payload.get('agent') or '', max_chars=40)
        cwd = strip_reasoning_text(payload.get('cwd') or '', max_chars=260)
        last_output = strip_code_and_reasoning_text(payload.get('last_output') or '', max_chars=MAX_LAST_OUTPUT_CHARS)
        raw_turns = payload.get('turns') or []
        requested_provider = str(payload.get('provider') or 'auto').strip().lower()
        mode = str(payload.get('mode') or 'multi_agent').strip().lower()
        if mode not in ('multi_agent', 'fast'):
            mode = 'multi_agent'
        force = bool(payload.get('force'))
        auto_generated = bool(payload.get('auto_generated'))
        try:
            max_turns = int(payload.get('max_turns') or DEFAULT_MAX_TURNS)
        except (TypeError, ValueError):
            max_turns = DEFAULT_MAX_TURNS
        max_turns = max(MIN_MAX_TURNS, min(MAX_MAX_TURNS, max_turns))

        self.store.ingest_turns(
            room=room,
            window_id=window_id,
            turns=raw_turns,
            session_id=session_id,
            title=window_title,
            agent=agent,
            cwd=cwd,
            last_output=last_output,
        )
        meta = self.store.get_window_meta(room, window_id) or {}
        effective_title = window_title or meta.get('title') or ''
        effective_agent = agent or meta.get('agent') or ''
        effective_output = last_output or meta.get('last_output') or ''
        turns = self.store.recent_turns(room, window_id, limit=max_turns)
        native_suggestions = extract_native_agent_suggestions(turns, effective_output)

        fp_payload = json.dumps(
            {
                'mode': mode,
                'provider': requested_provider,
                'turns': [(t['role'], t['content']) for t in turns],
                'last_output': effective_output,
                'native_suggestions': native_suggestions,
            },
            ensure_ascii=False,
            separators=(',', ':'),
        )
        fingerprint = hashlib.sha256(fp_payload.encode('utf-8')).hexdigest()[:24]

        if not force and meta.get('last_fingerprint') == fingerprint and meta.get('last_advice_json'):
            try:
                cached = json.loads(meta['last_advice_json'])
                if isinstance(cached, dict) and cached.get('next_prompt'):
                    return {'ok': True, 'cached': True, **cached}
            except ValueError:
                pass

        candidates = self._ordered_candidates(requested_provider)
        if not candidates:
            raise RuntimeError('No LLM providers configured on relay advice coordinator')

        dialogue_context = build_coordinator_input(
            window_title=effective_title,
            agent=effective_agent,
            turns=turns,
            last_output=effective_output,
            native_agent_suggestions=native_suggestions,
        )

        # Support legacy single-invoker injection for tests or fast mode
        if self._legacy_invoker is not None:
            errors: list[str] = []
            for spec in candidates:
                try:
                    advice = self._legacy_invoker(spec, dialogue_context, effective_title, self._timeout)
                    record = {
                        'room': room,
                        'window_id': window_id,
                        'mode': mode,
                        'provider': spec['id'],
                        'provider_label': spec['label'],
                        'model': spec['model'],
                        'turns_used': len(turns),
                        'auto_generated': auto_generated,
                        'native_agent_suggestions': native_suggestions,
                        'agents': [],
                        'updated_at': utc_now_iso(),
                        **advice,
                    }
                    self.store.save_advice(room, window_id, record, fingerprint)
                    return {'ok': True, 'cached': False, **record}
                except Exception as exc:
                    errors.append(f"{spec['id']}({spec['model']}): {exc}")
            raise RuntimeError('All configured LLM providers failed: ' + ' ; '.join(errors))

        if mode == 'fast':
            parsed, used_spec = self._call_role_with_fallback(
                candidates,
                system_prompt=SYSTEM_PROMPT,
                user_content=dialogue_context + '\n请输出严格的 JSON（suggested_title, goal, progress, direction, next_prompt）。',
                schema_name='window_goal_advice',
                json_schema=FAST_ADVICE_JSON_SCHEMA,
                max_tokens=900,
            )
            advice = validate_advice_payload(
                parsed,
                fallback_title=effective_title,
                native_agent_suggestions=native_suggestions,
            )
            agents_meta = [{
                'role': 'fast_title_preview',
                'name': '快速命名与建议',
                'provider': used_spec['id'],
                'model': used_spec['model'],
                'ok': True,
            }]
        else:
            advice, used_spec, agents_meta = self._run_multi_agent(
                candidates,
                dialogue_context=dialogue_context,
                fallback_title=effective_title,
                native_agent_suggestions=native_suggestions,
            )

        record = {
            'room': room,
            'window_id': window_id,
            'session_id': session_id,
            'window_title': effective_title,
            'mode': mode,
            'provider': used_spec['id'],
            'provider_label': used_spec['label'],
            'model': used_spec['model'],
            'turns_used': len(turns),
            'auto_generated': auto_generated,
            'agents': agents_meta,
            'updated_at': utc_now_iso(),
            **advice,
        }
        self.store.save_advice(room, window_id, record, fingerprint)
        self._notify_feishu_async(record, fingerprint)
        return {'ok': True, 'cached': False, **record}

    def auto_trigger(self, payload: dict) -> tuple[int, dict]:
        """Non-blocking auto-generation on stage completion / window idle."""
        room = str(payload.get('room') or '').strip()
        window_id = str(payload.get('window_id') or payload.get('session_id') or '').strip()
        if not room or not _SAFE_ID_RE.fullmatch(room):
            raise ValueError('Invalid or missing room')
        if not window_id or not _SAFE_ID_RE.fullmatch(window_id):
            raise ValueError('Invalid or missing window_id')

        session_id = str(payload.get('session_id') or '').strip()[:128]
        window_title = strip_reasoning_text(payload.get('window_title') or payload.get('title') or '', max_chars=80)
        agent = strip_reasoning_text(payload.get('agent') or '', max_chars=40)
        cwd = strip_reasoning_text(payload.get('cwd') or '', max_chars=260)
        last_output = strip_code_and_reasoning_text(payload.get('last_output') or '', max_chars=MAX_LAST_OUTPUT_CHARS)
        raw_turns = payload.get('turns') or []
        requested_provider = str(payload.get('provider') or 'auto').strip().lower()
        mode = str(payload.get('mode') or 'multi_agent').strip().lower()
        if mode not in ('multi_agent', 'fast'):
            mode = 'multi_agent'
        force = bool(payload.get('force'))
        try:
            max_turns = int(payload.get('max_turns') or DEFAULT_MAX_TURNS)
        except (TypeError, ValueError):
            max_turns = DEFAULT_MAX_TURNS
        max_turns = max(MIN_MAX_TURNS, min(MAX_MAX_TURNS, max_turns))

        self.store.ingest_turns(
            room=room,
            window_id=window_id,
            turns=raw_turns,
            session_id=session_id,
            title=window_title,
            agent=agent,
            cwd=cwd,
            last_output=last_output,
        )
        meta = self.store.get_window_meta(room, window_id) or {}
        effective_output = last_output or meta.get('last_output') or ''
        turns = self.store.recent_turns(room, window_id, limit=max_turns)
        if not turns and len(effective_output.strip()) < 16:
            return 200, {'ok': True, 'status': 'skipped_empty', 'room': room, 'window_id': window_id}

        native_suggestions = extract_native_agent_suggestions(turns, effective_output)
        fp_payload = json.dumps(
            {
                'mode': mode,
                'provider': requested_provider,
                'turns': [(t['role'], t['content']) for t in turns],
                'last_output': effective_output,
                'native_suggestions': native_suggestions,
            },
            ensure_ascii=False,
            separators=(',', ':'),
        )
        fingerprint = hashlib.sha256(fp_payload.encode('utf-8')).hexdigest()[:24]

        if not force and meta.get('last_fingerprint') == fingerprint and meta.get('last_advice_json'):
            try:
                cached = json.loads(meta['last_advice_json'])
                if isinstance(cached, dict) and cached.get('next_prompt'):
                    return 200, {'ok': True, 'status': 'cached', 'cached': True, **cached}
            except ValueError:
                pass

        key = (room, window_id)
        with self._inflight_lock:
            if key in self._inflight and (not force or self._inflight[key] == fingerprint):
                return 202, {'ok': True, 'status': 'pending', 'room': room, 'window_id': window_id}
            self._inflight[key] = fingerprint

        job_payload = {
            **payload,
            'room': room,
            'window_id': window_id,
            'mode': mode,
            'provider': requested_provider,
            'max_turns': max_turns,
            'turns': [],  # already ingested
            'last_output': effective_output,
            'force': force,
            'auto_generated': True,
        }

        def _worker():
            try:
                self.suggest(job_payload)
            except Exception:
                pass
            finally:
                with self._inflight_lock:
                    if self._inflight.get(key) == fingerprint:
                        self._inflight.pop(key, None)

        self._bg_pool.submit(_worker)
        return 202, {'ok': True, 'status': 'queued', 'room': room, 'window_id': window_id}


def load_tokens(token_file: Path | None, extra_tokens: list[str] | None = None) -> set[str]:
    tokens: set[str] = set()
    if token_file and token_file.is_file():
        for raw in token_file.read_text(encoding='utf-8-sig').splitlines():
            line = raw.lstrip('\ufeff').strip()
            if not line or line.startswith('#'):
                continue
            if line.startswith(('read:', 'write:')):
                line = line.split(':', 1)[1].strip()
            if line:
                tokens.add(line)
    for item in extra_tokens or []:
        t = item.lstrip('\ufeff').strip()
        if t:
            tokens.add(t)
    return tokens


def is_authorized(headers, allowed_tokens: set[str]) -> bool:
    if not allowed_tokens:
        return False
    candidate = ''
    auth = headers.get('Authorization', '')
    if auth.lower().startswith('bearer '):
        candidate = auth[7:].strip()
    if not candidate:
        candidate = headers.get('X-SuperMono-Token', '').strip()
    if not candidate:
        return False
    cand_bytes = candidate.encode('utf-8')
    return any(hmac.compare_digest(cand_bytes, expected.encode('utf-8')) for expected in allowed_tokens)


def make_handler(coordinator: AdviceCoordinator, tokens: set[str]):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt: str, *args) -> None:
            return

        def _norm_path(self) -> str:
            path = urlsplit(self.path).path
            if path.startswith('/advice/'):
                path = path[len('/advice'):]
            elif path == '/advice':
                path = '/'
            return path

        def _cors(self) -> None:
            origin = self.headers.get('Origin', '').strip()
            if origin:
                self.send_header('Access-Control-Allow-Origin', origin)
                self.send_header('Vary', 'Origin')
            else:
                self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Access-Control-Allow-Headers', 'Authorization, Content-Type, X-SuperMono-Token')
            self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')

        def _send_json(self, status: int, body: dict) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self._cors()
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict:
            try:
                length = int(self.headers.get('Content-Length') or '0')
            except ValueError:
                raise ValueError('invalid_length') from None
            if length <= 0 or length > MAX_BODY_BYTES:
                raise ValueError('payload_too_large')
            data = json.loads(self.rfile.read(length).decode('utf-8'))
            if not isinstance(data, dict):
                raise ValueError('invalid_json_object')
            return data

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._cors()
            self.send_header('Content-Length', '0')
            self.end_headers()

        def do_GET(self) -> None:
            path = self._norm_path()
            if path == '/health':
                self._send_json(200, {
                    'ok': True,
                    'role': 'advice',
                    'architecture': 'multi_agent_3',
                    'agents': ['dialogue_analyst', 'research_scout', 'discussion_moderator'],
                    'providers': coordinator.list_providers(),
                })
                return
            if not is_authorized(self.headers, tokens):
                self._send_json(401, {'ok': False, 'error': 'unauthorized'})
                return
            if path == '/api/v1/providers':
                self._send_json(200, {'ok': True, 'providers': coordinator.list_providers()})
                return
            if path == '/api/v1/latest':
                qs = parse_qs(urlsplit(self.path).query)
                room = (qs.get('room') or [''])[0].strip()
                window_id = (qs.get('window_id') or [''])[0].strip()
                if not room or not _SAFE_ID_RE.fullmatch(room):
                    self._send_json(400, {'ok': False, 'error': 'invalid_room'})
                    return
                if window_id:
                    if not _SAFE_ID_RE.fullmatch(window_id):
                        self._send_json(400, {'ok': False, 'error': 'invalid_window_id'})
                        return
                    self._send_json(200, coordinator.get_latest(room, window_id))
                    return
                self._send_json(200, {
                    'ok': True,
                    'room': room,
                    'windows': coordinator.store.latest_for_room(room),
                    'pending_windows': coordinator.pending_windows_for_room(room),
                })
                return
            self._send_json(404, {'ok': False, 'error': 'not_found'})

        def do_POST(self) -> None:
            path = self._norm_path()
            if not is_authorized(self.headers, tokens):
                self._send_json(401, {'ok': False, 'error': 'unauthorized'})
                return
            try:
                payload = self._read_json()
            except ValueError as exc:
                code = 413 if str(exc) == 'payload_too_large' else 400
                self._send_json(code, {'ok': False, 'error': str(exc)})
                return
            except UnicodeError:
                self._send_json(400, {'ok': False, 'error': 'invalid_utf8'})
                return

            if path == '/api/v1/turns':
                room = str(payload.get('room') or '').strip()
                window_id = str(payload.get('window_id') or payload.get('session_id') or '').strip()
                if not room or not _SAFE_ID_RE.fullmatch(room) or not window_id or not _SAFE_ID_RE.fullmatch(window_id):
                    self._send_json(400, {'ok': False, 'error': 'invalid_room_or_window'})
                    return
                inserted = coordinator.store.ingest_turns(
                    room=room,
                    window_id=window_id,
                    turns=payload.get('turns') or [],
                    session_id=str(payload.get('session_id') or '').strip()[:128],
                    title=strip_reasoning_text(payload.get('window_title') or payload.get('title') or '', max_chars=80),
                    agent=strip_reasoning_text(payload.get('agent') or '', max_chars=40),
                    cwd=strip_reasoning_text(payload.get('cwd') or '', max_chars=260),
                    last_output=strip_reasoning_text(payload.get('last_output') or '', max_chars=MAX_LAST_OUTPUT_CHARS),
                )
                self._send_json(200, {'ok': True, 'inserted': inserted})
                return

            if path == '/api/v1/auto-trigger':
                try:
                    status_code, result = coordinator.auto_trigger(payload)
                except ValueError as exc:
                    self._send_json(400, {'ok': False, 'error': str(exc)})
                    return
                self._send_json(status_code, result)
                return

            if path == '/api/v1/suggest':
                try:
                    result = coordinator.suggest(payload)
                except ValueError as exc:
                    self._send_json(400, {'ok': False, 'error': str(exc)})
                    return
                except RuntimeError as exc:
                    self._send_json(502, {'ok': False, 'error': str(exc)})
                    return
                self._send_json(200, result)
                return

            self._send_json(404, {'ok': False, 'error': 'not_found'})

    return Handler


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default=os.environ.get('ADVICE_HOST', '127.0.0.1'))
    parser.add_argument('--port', type=int, default=int(os.environ.get('ADVICE_PORT', '18826')))
    parser.add_argument('--db', type=Path, default=Path(os.environ.get('ADVICE_DB', '/var/lib/supermono-advice/history.sqlite3')))
    parser.add_argument('--token-file', type=Path, default=Path(os.environ['ADVICE_TOKEN_FILE']) if os.environ.get('ADVICE_TOKEN_FILE') else None)
    parser.add_argument('--provider-env', type=Path, default=Path(os.environ['ADVICE_PROVIDER_ENV']) if os.environ.get('ADVICE_PROVIDER_ENV') else None)
    parser.add_argument('--token', action='append', default=[])
    args = parser.parse_args(argv)

    tokens = load_tokens(args.token_file, args.token)
    if not tokens:
        raise SystemExit('At least one token (--token-file or --token) is required')
    provider_cfg = parse_provider_env(args.provider_env)
    providers, order = build_providers(provider_cfg)
    store = AdviceStore(args.db)
    coordinator = AdviceCoordinator(store, providers, order)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(coordinator, tokens))
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
