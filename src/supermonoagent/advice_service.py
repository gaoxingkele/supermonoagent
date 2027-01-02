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
MAX_CHARTER_CHARS = 1800
DEFAULT_TIMEOUT_SECONDS = 45.0
ARXIV_TIMEOUT_SECONDS = 5.5
DEFAULT_PROVIDER_ORDER = ('kimi', 'deepseek', 'qwen', 'gpt', 'glm')
VALID_NODE_TYPES = ('north_star', 'conclusion', 'hypothesis', 'constraint', 'blocker')
VALID_NODE_STATUSES = ('active', 'verified', 'rejected', 'resolved')
VALID_EDGE_RELATIONS = ('decomposes_to', 'supports', 'rejected_by', 'next', 'pivoted_to')
VALID_TASK_TYPES = ('general', 'debugging', 'architecture', 'ml_experiment', 'release_ops')
MAX_GRAPH_NODES = 24
MAX_GRAPH_EDGES = 36
MAX_WINDOW_LESSONS = 8
MAX_PLAYBOOK_RULES = 6
RSI_EVOLVE_MIN_SAMPLES = 6
RSI_ROLLBACK_DROP = 0.15
FEEDBACK_SCORES = {
    'accepted_send': 1.0,
    'edited_send': 0.6,
    'filled': 0.3,
    'regenerated': -0.3,
    'ignored_override': -0.5,
    'anchor_updated': 0.2,
}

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
    'required': [
        'candidate_title',
        'goal',
        'progress',
        'gaps',
        'constraints',
        'task_type',
        'needs_research',
        'research_focus',
        'user_explicit_pivot',
        'graph_delta',
    ],
    'properties': {
        'candidate_title': {'type': 'string'},
        'goal': {'type': 'string'},
        'progress': {'type': 'string'},
        'gaps': {'type': 'array', 'items': {'type': 'string'}},
        'constraints': {'type': 'array', 'items': {'type': 'string'}},
        'task_type': {'type': 'string'},
        'needs_research': {'type': 'boolean'},
        'research_focus': {'type': 'string'},
        'user_explicit_pivot': {'type': 'boolean'},
        'graph_delta': {
            'type': 'object',
            'additionalProperties': False,
            'required': ['add_nodes', 'update_nodes', 'add_edges'],
            'properties': {
                'add_nodes': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'additionalProperties': False,
                        'required': ['id', 'type', 'label', 'status', 'evidence'],
                        'properties': {
                            'id': {'type': 'string'},
                            'type': {'type': 'string'},
                            'label': {'type': 'string'},
                            'status': {'type': 'string'},
                            'evidence': {'type': 'string'},
                        },
                    },
                },
                'update_nodes': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'additionalProperties': False,
                        'required': ['id', 'status', 'evidence'],
                        'properties': {
                            'id': {'type': 'string'},
                            'status': {'type': 'string'},
                            'evidence': {'type': 'string'},
                        },
                    },
                },
                'add_edges': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'additionalProperties': False,
                        'required': ['from', 'to', 'relation'],
                        'properties': {
                            'from': {'type': 'string'},
                            'to': {'type': 'string'},
                            'relation': {'type': 'string'},
                        },
                    },
                },
            },
        },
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
        'alignment_check',
        'drift_risk',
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
        'alignment_check': {'type': 'string'},
        'drift_risk': {'type': 'string'},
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

CRITIC_JSON_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['lesson', 'rejected_hint', 'drift_observed'],
    'properties': {
        'lesson': {'type': 'string'},
        'rejected_hint': {'type': 'string'},
        'drift_observed': {'type': 'boolean'},
    },
}

PLAYBOOK_EVOLUTION_JSON_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['rules', 'summary'],
    'properties': {
        'rules': {'type': 'array', 'items': {'type': 'string'}},
        'summary': {'type': 'string'},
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
    '你是多智能体协作中的【1号智能体：推理图谱与对话梳理智能体】。\n'
    '你会收到该窗口已持久化的「逻辑推理路径思维图」（如已有）以及最近 5~10 条不含代码的纯文本人机对话与过程记录。\n'
    '你的核心职责是做【增量图谱演化】与【精准防漂移梳理】：\n'
    '1. 严格剥离代码细节，只提炼逻辑推理节点、已验证结论、已否决死胡同、硬约束与当前卡点；严禁使用空泛的 metaRSI 套话。\n'
    '2. 主目标防漂移原则：若思维图已锁定主目标（NORTH_STAR），除非【用户本人最新输入】明确要求切换整个窗口任务，'
    '否则必须设 user_explicit_pivot=false 并保持 goal 严格贴合原主目标，严禁私自改写主方向。\n'
    '3. 若 Codex / Claude Code / Kimi Code / Antigravity 等原编程智能体给出了建议，一并识别其意图与局限。\n'
    '4. 准确判定 task_type（只能是 general / debugging / architecture / ml_experiment / release_ops 之一）与 needs_research：\n'
    '   - 仅当当前卡点涉及算法设计、模型实验、架构选型、性能极限优化等需要新思路/论文启发时设 needs_research=true；\n'
    '   - 普通工程修 bug、配置修改、打包发版、常规 UI 调整设 needs_research=false，避免无意义发散。\n'
    '5. 在 graph_delta 中只输出本轮增量变化（add_nodes: 最多4个新节点，type 仅限 conclusion/hypothesis/constraint/blocker，'
    'status 仅限 active/verified/rejected/resolved；update_nodes: 更新旧节点状态如标记某方案为 rejected 或 verified；'
    'add_edges: relation 仅限 decomposes_to/supports/rejected_by/next）。\n'
    '6. 给出简洁准确的候选窗口名称 candidate_title（4~16个中文字符，<=40字符，禁止“窗口1”等泛泛名称）。\n'
    '7. 只输出严格 JSON：candidate_title, goal, progress, gaps, constraints, task_type, needs_research, research_focus, user_explicit_pivot, graph_delta。'
)

SCOUT_QUERY_SYSTEM_PROMPT = (
    '你是多智能体协作中的【2号智能体：受控 Idea 与论文检索智能体（检索规划阶段）】。\n'
    '你会收到该窗口的锁定主目标（NORTH_STAR）、当前活跃卡点（active blockers）与已否决路线（rejected）。\n'
    '请严格围绕锁定主目标与当前活跃卡点，提炼 1~2 个精准的英文学术/工程检索短语（queries，每条 2~5 个英文词），'
    '严禁偏离主目标或重复已否决路线，并用一句中文说明检索焦点（focus）。\n'
    '只输出严格 JSON：queries, focus。'
)

SCOUT_SYNTHESIS_SYSTEM_PROMPT = (
    '你是多智能体协作中的【2号智能体：受控 Idea 与论文检索智能体】。\n'
    '你会收到该窗口的「逻辑推理路径思维图（含锁定主目标与已否决路径）」、对话摘要与候选 arXiv 论文。\n'
    '你的职责（严格范围围栏）：\n'
    '1. 提出 1~3 条紧扣锁定主目标与当前活跃卡点、且不与已否决路径（rejected）重复的可落地新 Idea（ideas：title, detail, reference）；'
    '严禁提出偏离主目标的新需求或过度重构。\n'
    '2. 从候选 arXiv 论文中严格筛选真正相关的 0~3 篇（papers：title, year, url, relevance）；'
    '严禁编造不存在的论文 URL，若候选论文相关性弱，papers 返回 []。\n'
    '3. 只输出严格 JSON：ideas, papers。'
)

MODERATOR_SYSTEM_PROMPT = (
    '你是多智能体协作中的【3号智能体：防漂移讨论决策智能体】。\n'
    '你会同时看到：\n'
    '- 该窗口持久化的【逻辑推理路径思维图】（含锁定主目标 NORTH_STAR、已验证结论、已否决死胡同、硬约束、活跃卡点）\n'
    '- 该窗口历次真实用户反馈沉淀的【窗口 RSI 经验（lessons）】与【跨窗口策略库（playbook）】\n'
    '- 原始窗口纯文本对话与原编程智能体（Codex / Claude Code / Kimi Code / Antigravity 等）自身建议摘录\n'
    '- 1号【图谱梳理智能体】与 2号【受控 Idea/论文智能体】的汇报\n\n'
    '你的职责是在严格不偏离窗口主目标的前提下，收敛出最优下一步可执行建议：\n'
    '1. 严禁使用空泛的 metaRSI 套话；严禁重复推荐思维图中已标为 rejected（已否决）的路线！\n'
    '2. 强制防漂移门控（alignment_check + drift_risk）：\n'
    '   - 必须在 alignment_check 中明确说明：本条建议推进的是思维图中的哪一个具体卡点/节点，以及如何严格贴合锁定主目标；\n'
    '   - drift_risk 只能填 low / medium / high（若 2 号或原智能体有发散倾向，必须拦截并拉回主线，使最终建议保持 low）。\n'
    '3. 若原编程智能体自身给出了建议，在 agent_suggestion_review 中明确综合判断（合理采纳、偏差修正；无则填“当前窗口原智能体未给出显式后续建议”）。\n'
    '4. 在 discussion 中用简洁中文（2~4 句）呈现：思维图关键进展/避坑点 -> 原建议与新思路的权衡 -> 为什么当前方案最优且不漂移。\n'
    '5. 在 next_prompt 中输出一段可直接发给该窗口 AI/CLI 执行的结构化中文指令（目标明确、尊重窗口约束与历史经验、步骤清晰、40~360字、无寒暄）。\n'
    '6. 给出最终最优窗口名称 suggested_title（4~16字为主，<=40字符）。\n'
    '7. 只输出严格 JSON：suggested_title, goal, progress, direction, alignment_check, drift_risk, agent_suggestion_review, ideas, papers, discussion, next_prompt。'
)

CRITIC_SYSTEM_PROMPT = (
    '你是后台异步运行的【4号智能体：Grounded RSI 复盘反思智能体】。\n'
    '你会收到一条编程窗口的历史建议与用户的真实行为反馈（如直接采纳发送、用户手动编辑后的实际指令 Diff、或用户忽略建议后改发的真实指令）。\n'
    '你的职责是从真实结果中提炼 1 条高度具体、可指导下一轮建议改进的窗口经验（严禁空泛套话）：\n'
    '1. 若用户编辑了建议或改发了指令，精准指出用户的偏好/边界或建议偏离的原因（lesson，<=90字；若无明显新增信息可返回空字符串）。\n'
    '2. 若用户否决了某个具体方案，在 rejected_hint 中提炼简短否决结论（<=80字；无则空字符串），用于写入该窗口的思维图防止重复推荐。\n'
    '3. 判断原建议是否存在偏离主目标的倾向（drift_observed: true/false）。\n'
    '4. 只输出严格 JSON：lesson, rejected_hint, drift_observed。'
)

PLAYBOOK_EVOLUTION_SYSTEM_PROMPT = (
    '你是【跨窗口 Grounded RSI 策略进化器】。\n'
    '你会收到某类编程任务（task_type）当前生效的策略规则，以及最近一批带真实用户反馈（采纳/编辑/忽略）的案例摘要。\n'
    '请提炼并更新最多 6 条极其具体、务实、能显著提升建议采纳率与工程落地效果的指导规则（rules，每条 <=60 字）：\n'
    '1. 严格基于真实反馈证据改进，严禁输出空泛方法论或 metaRSI 套话。\n'
    '2. 保留依然有效的旧规则，淘汰无效规则，补充从编辑/忽略案例中学到的新规则。\n'
    '3. 只输出严格 JSON：rules, summary。'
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
    """Extract self-generated next-step suggestions from Codex / Claude Code / Kimi Code / Antigravity outputs."""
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
        'KIMI_CODING_API_KEY', 'KIMI_CODING_MODEL', 'KIMI_CODING_BASE_URL',
        'KIMI_API_KEY', 'KIMI_MODEL', 'KIMI_BASE_URL', 'MOONSHOT_API_KEY', 'KIMI',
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

    kimi_coding_key = config.get('KIMI_CODING_API_KEY') or ''
    kimi_key = kimi_coding_key or config.get('KIMI_API_KEY') or config.get('MOONSHOT_API_KEY') or config.get('KIMI') or ''
    if kimi_key:
        raw_kimi_base = (config.get('KIMI_CODING_BASE_URL') or config.get('KIMI_BASE_URL') or '').rstrip('/')
        is_coding = (
            bool(kimi_coding_key)
            or kimi_key.startswith('sk-kimi-')
            or 'api.kimi.com/coding' in raw_kimi_base
        )
        default_kimi_base = 'https://api.kimi.com/coding/v1' if is_coding else 'https://api.moonshot.cn/v1'
        default_kimi_model = 'k3.1-pro' if is_coding else 'kimi-k2.6'
        kimi_model = config.get('KIMI_CODING_MODEL') or config.get('KIMI_MODEL') or default_kimi_model
        providers['kimi'] = {
            'id': 'kimi',
            'label': 'Kimi 编程模型' if is_coding else 'Kimi',
            'api_key': kimi_key,
            'model': kimi_model,
            'base_url': (raw_kimi_base or default_kimi_base).rstrip('/'),
            'is_coding': is_coding,
            'user_agent': 'KimiCLI/1.0' if is_coding else 'SuperMonoAgent-AdviceCoordinator/2',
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


def normalize_task_type(raw: str | None) -> str:
    val = str(raw or '').strip().lower()
    return val if val in VALID_TASK_TYPES else 'general'


DEFAULT_CORE_CHARTER = (
    '核心目标：围绕当前窗口原本的工作任务方向，让该工作任务的成果变得更优质、更好、更可靠。\n'
    '默认验收标准：\n'
    '1. 严格保持原任务方向不漂移，每一步建议都直接提升最终产出的质量、精度、稳定性或实际效果。\n'
    '2. 给出具体、可执行、可验证的下一步指令，拒绝空泛套话与无意义偏航。'
)


def clean_charter(value: str | None) -> str:
    return strip_reasoning_text(value, max_chars=MAX_CHARTER_CHARS)


def effective_charter_text(charter: str | None) -> tuple[str, bool]:
    clean = clean_charter(charter)
    if clean:
        return clean, False
    return DEFAULT_CORE_CHARTER, True


def derive_north_star_from_charter(charter: str) -> str:
    clean = clean_charter(charter)
    if not clean:
        return ''
    for line in clean.splitlines():
        s = re.sub(r'^(?:[-*•▸▪]|\d+[.)、])\s*', '', line.strip())
        s = re.sub(r'^(?:核心目标|主目标|目标)\s*[:：]\s*', '', s)
        if s and not re.match(r'^(?:验收标准|验收条件|标准)\s*[:：]?$', s):
            return s[:220]
    return clean.splitlines()[0][:220]


def format_highest_priority_charter(charter: str | None) -> str:
    effective, is_default = effective_charter_text(charter)
    source_tag = (
        '默认最高优先级（用户未手动填写时生效）'
        if is_default
        else '用户手动设定，除非人为修改否则永久不变，绝对不可违背或漂移'
    )
    return (
        '==================================================\n'
        f'【最高优先级设定 · 窗口核心目标与验收标准（{source_tag}）】\n'
        f'{effective}\n'
        '==================================================\n'
        '强制执行准则（所有建议内容的唯一目的就是服务于上述核心目标与验收标准）：\n'
        '1. 严禁修改、稀释或偏离上述【核心目标】；所有分析、思路与下一步指令都必须直接服务该核心目标。\n'
        '2. 必须逐项对照上述【验收标准】判断当前缺口；只要仍有未达标项，next_prompt 必须给出可直接推进达标的具体步骤。\n'
        '3. 任何与上述核心目标和验收标准无关的发散重构或新需求一律驳回。'
    )


def empty_reasoning_graph() -> dict:
    return {
        'charter': '',
        'north_star': '',
        'north_star_locked': False,
        'task_type': 'general',
        'version': 0,
        'nodes': [],
        'edges': [],
        'lessons': [],
        'updated_at': '',
    }


def _norm_node_key(label: str) -> str:
    return re.sub(r'[\s\W_]+', '', label.lower())[:48]


def _make_node_id(node_type: str, label: str, existing_ids: set[str]) -> str:
    prefix = {
        'north_star': 'ns',
        'conclusion': 'c',
        'hypothesis': 'h',
        'constraint': 'k',
        'blocker': 'b',
    }.get(node_type, 'n')
    digest = hashlib.sha256(f'{node_type}:{_norm_node_key(label)}'.encode('utf-8')).hexdigest()[:6]
    nid = f'{prefix}_{digest}'
    idx = 2
    while nid in existing_ids:
        nid = f'{prefix}_{digest}_{idx}'
        idx += 1
    return nid


def _prune_graph_nodes(nodes: list[dict], edges: list[dict]) -> tuple[list[dict], list[dict]]:
    if len(nodes) <= MAX_GRAPH_NODES:
        valid_ids = {n['id'] for n in nodes}
        clean_edges = [e for e in edges if e['from'] in valid_ids and e['to'] in valid_ids][-MAX_GRAPH_EDGES:]
        return nodes, clean_edges

    def priority(node: dict) -> tuple[int, str]:
        ntype = node.get('type', '')
        status = node.get('status', '')
        if ntype == 'north_star' and status == 'active':
            rank = 0
        elif ntype == 'blocker' and status == 'active':
            rank = 1
        elif status == 'rejected':
            # Keep negative memories so AI never repeats falsified dead-ends
            rank = 2
        elif ntype == 'constraint' and status != 'resolved':
            rank = 3
        elif ntype == 'conclusion' and status == 'verified':
            rank = 4
        elif status == 'active':
            rank = 5
        else:
            rank = 6
        return (rank, '')

    indexed = list(enumerate(nodes))
    # Sort by priority ascending, then newest first (higher original index first)
    indexed.sort(key=lambda pair: (priority(pair[1])[0], -pair[0]))
    kept = [pair[1] for pair in sorted(indexed[:MAX_GRAPH_NODES], key=lambda pair: pair[0])]
    valid_ids = {n['id'] for n in kept}
    clean_edges = [e for e in edges if e['from'] in valid_ids and e['to'] in valid_ids][-MAX_GRAPH_EDGES:]
    return kept, clean_edges


def merge_graph_delta(
    existing_graph: dict | None,
    analyst: dict,
    *,
    has_user_turn: bool = True,
) -> dict:
    """Deterministically merge code-free reasoning delta into a window's persistent graph.

    Enforces North Star Anchor lock: once locked, AI agents cannot overwrite the
    window's core direction unless the user explicitly pivots or edits the anchor.
    """
    now = utc_now_iso()
    base = empty_reasoning_graph()
    if isinstance(existing_graph, dict):
        saved_charter = clean_charter(existing_graph.get('charter'))
        base.update({
            'charter': saved_charter,
            'north_star': strip_code_and_reasoning_text(existing_graph.get('north_star'), max_chars=240) or derive_north_star_from_charter(saved_charter),
            'north_star_locked': bool(existing_graph.get('north_star_locked')) or bool(saved_charter),
            'task_type': normalize_task_type(existing_graph.get('task_type')),
            'version': int(existing_graph.get('version') or 0),
            'nodes': [dict(n) for n in (existing_graph.get('nodes') or []) if isinstance(n, dict) and n.get('id') and n.get('label')],
            'edges': [dict(e) for e in (existing_graph.get('edges') or []) if isinstance(e, dict) and e.get('from') and e.get('to')],
            'lessons': [strip_reasoning_text(x, max_chars=140) for x in (existing_graph.get('lessons') or []) if strip_reasoning_text(x, max_chars=140)][:MAX_WINDOW_LESSONS],
        })

    nodes: list[dict] = base['nodes']
    edges: list[dict] = base['edges']
    by_id: dict[str, dict] = {n['id']: n for n in nodes}
    by_key: dict[tuple[str, str], dict] = {
        (n.get('type', ''), _norm_node_key(n.get('label', ''))): n for n in nodes
    }
    existing_ids: set[str] = set(by_id.keys())
    edge_keys: set[tuple[str, str, str]] = {(e['from'], e['to'], e.get('relation', 'next')) for e in edges}

    def add_edge(src: str, dst: str, rel: str) -> None:
        if not src or not dst or src == dst:
            return
        if src not in by_id or dst not in by_id:
            return
        rel_clean = rel if rel in VALID_EDGE_RELATIONS else 'next'
        ek = (src, dst, rel_clean)
        if ek not in edge_keys:
            edge_keys.add(ek)
            edges.append({'from': src, 'to': dst, 'relation': rel_clean})

    def upsert_node(node_type: str, label: str, status: str, evidence: str = '', preferred_id: str = '') -> dict | None:
        clean_label = strip_code_and_reasoning_text(label, max_chars=140)
        if not clean_label:
            return None
        ntype = node_type if node_type in VALID_NODE_TYPES else 'conclusion'
        nstatus = status if status in VALID_NODE_STATUSES else 'active'
        clean_ev = strip_code_and_reasoning_text(evidence, max_chars=180)
        nkey = (ntype, _norm_node_key(clean_label))
        if preferred_id and preferred_id in by_id:
            node = by_id[preferred_id]
            if node.get('type') == 'north_star' and base['north_star_locked']:
                return node
            node['status'] = nstatus
            if clean_ev:
                node['evidence'] = clean_ev
            node['updated_at'] = now
            return node
        if nkey in by_key:
            node = by_key[nkey]
            if not (node.get('type') == 'north_star' and base['north_star_locked']):
                node['status'] = nstatus
                if clean_ev:
                    node['evidence'] = clean_ev
                node['updated_at'] = now
            return node
        nid = preferred_id if (preferred_id and _SAFE_ID_RE.fullmatch(preferred_id) and preferred_id not in existing_ids) else _make_node_id(ntype, clean_label, existing_ids)
        existing_ids.add(nid)
        node = {
            'id': nid,
            'type': ntype,
            'label': clean_label,
            'status': nstatus,
            'evidence': clean_ev,
            'updated_at': now,
        }
        nodes.append(node)
        by_id[nid] = node
        by_key[nkey] = node
        return node

    # 1. North Star Anchor Lock & Pivot Gate (manual charter has absolute highest priority)
    cand_goal = strip_code_and_reasoning_text(analyst.get('goal'), max_chars=240)
    explicit_pivot = bool(analyst.get('user_explicit_pivot')) and has_user_turn and not bool(base['charter'])
    active_ns = next((n for n in nodes if n.get('type') == 'north_star' and n.get('status') == 'active'), None)

    if not base['north_star'] and cand_goal:
        base['north_star'] = cand_goal
        base['north_star_locked'] = True
        active_ns = upsert_node('north_star', cand_goal, 'active', '窗口主目标锚点已建立并自动锁定', preferred_id='ns_main')
    elif base['north_star'] and active_ns is None:
        active_ns = upsert_node('north_star', base['north_star'], 'active', '主目标锚点', preferred_id='ns_main')
    elif cand_goal and (not base['north_star_locked'] or explicit_pivot):
        if _norm_node_key(cand_goal) != _norm_node_key(base['north_star']):
            old_id = active_ns['id'] if active_ns else ''
            if active_ns:
                active_ns['status'] = 'resolved'
                active_ns['evidence'] = '用户显式切换方向后归档'
                active_ns['updated_at'] = now
            base['north_star'] = cand_goal
            base['north_star_locked'] = True
            new_ns = upsert_node('north_star', cand_goal, 'active', '用户显式切换主目标')
            if old_id and new_ns:
                add_edge(old_id, new_ns['id'], 'pivoted_to')
            active_ns = new_ns

    if analyst.get('task_type'):
        base['task_type'] = normalize_task_type(analyst.get('task_type'))

    ns_id = active_ns['id'] if active_ns else ''

    # 2. Apply explicit graph_delta from Agent 1
    delta = analyst.get('graph_delta') if isinstance(analyst.get('graph_delta'), dict) else {}
    id_remap: dict[str, str] = {}
    for item in (delta.get('add_nodes') or [])[:6]:
        if not isinstance(item, dict):
            continue
        raw_type = str(item.get('type') or 'conclusion').strip().lower()
        if raw_type == 'north_star':
            # Prevent Agent 1 from injecting competing north stars
            continue
        raw_id = str(item.get('id') or '').strip()
        created = upsert_node(
            raw_type,
            str(item.get('label') or ''),
            str(item.get('status') or 'active').strip().lower(),
            str(item.get('evidence') or ''),
            preferred_id=raw_id,
        )
        if created and raw_id:
            id_remap[raw_id] = created['id']
        if created and ns_id and raw_type in ('blocker', 'constraint', 'conclusion'):
            add_edge(ns_id, created['id'], 'decomposes_to' if raw_type == 'blocker' else 'supports')

    for item in (delta.get('update_nodes') or [])[:6]:
        if not isinstance(item, dict):
            continue
        tid = str(item.get('id') or '').strip()
        target = by_id.get(id_remap.get(tid, tid))
        if not target or (target.get('type') == 'north_star' and base['north_star_locked']):
            continue
        new_status = str(item.get('status') or '').strip().lower()
        if new_status in VALID_NODE_STATUSES:
            target['status'] = new_status
        ev = strip_code_and_reasoning_text(item.get('evidence'), max_chars=180)
        if ev:
            target['evidence'] = ev
        target['updated_at'] = now

    for edge in (delta.get('add_edges') or [])[:10]:
        if not isinstance(edge, dict):
            continue
        src = id_remap.get(str(edge.get('from') or '').strip(), str(edge.get('from') or '').strip())
        dst = id_remap.get(str(edge.get('to') or '').strip(), str(edge.get('to') or '').strip())
        rel = str(edge.get('relation') or 'next').strip().lower()
        add_edge(src, dst, rel)

    # 3. Synthesize core nodes from structured progress/gaps/constraints when delta is sparse
    progress_txt = strip_code_and_reasoning_text(analyst.get('progress'), max_chars=140)
    if progress_txt and not any(n['type'] == 'conclusion' and _norm_node_key(n['label']) == _norm_node_key(progress_txt) for n in nodes):
        c_node = upsert_node('conclusion', progress_txt, 'verified', '对话进展总结')
        if c_node and ns_id:
            add_edge(ns_id, c_node['id'], 'supports')
    for gap in (analyst.get('gaps') or [])[:3]:
        b_node = upsert_node('blocker', str(gap), 'active', '当前待解决缺口')
        if b_node and ns_id:
            add_edge(ns_id, b_node['id'], 'decomposes_to')
    for cons in (analyst.get('constraints') or [])[:3]:
        k_node = upsert_node('constraint', str(cons), 'active', '已确认约束')
        if k_node and ns_id:
            add_edge(ns_id, k_node['id'], 'supports')

    nodes, edges = _prune_graph_nodes(nodes, edges)
    base['nodes'] = nodes
    base['edges'] = edges
    base['version'] = base['version'] + 1
    base['updated_at'] = now
    return base


def compact_graph_for_client(graph: dict | None) -> dict:
    g = graph if isinstance(graph, dict) else empty_reasoning_graph()
    nodes = [n for n in (g.get('nodes') or []) if isinstance(n, dict)]
    edges = [e for e in (g.get('edges') or []) if isinstance(e, dict)]
    charter = clean_charter(g.get('charter'))
    eff_charter, is_default = effective_charter_text(charter)
    return {
        'charter': charter,
        'effective_charter': eff_charter,
        'charter_is_default': is_default,
        'north_star': g.get('north_star') or derive_north_star_from_charter(charter),
        'north_star_locked': bool(g.get('north_star_locked')) or bool(charter),
        'task_type': normalize_task_type(g.get('task_type')),
        'version': int(g.get('version') or 0),
        'conclusions': [n['label'] for n in nodes if n.get('type') == 'conclusion' and n.get('status') in ('verified', 'active')][-5:],
        'active_blockers': [n['label'] for n in nodes if n.get('type') == 'blocker' and n.get('status') == 'active'][-4:],
        'rejected_paths': [
            f"{n['label']}{('（原因：' + n['evidence'] + '）') if n.get('evidence') else ''}"
            for n in nodes if n.get('status') == 'rejected'
        ][-5:],
        'constraints': [n['label'] for n in nodes if n.get('type') == 'constraint' and n.get('status') != 'resolved'][-5:],
        'lessons': list(g.get('lessons') or [])[-MAX_WINDOW_LESSONS:],
        'nodes_count': len(nodes),
        'edges_count': len(edges),
        'nodes': nodes[-16:],
        'edges': edges[-24:],
        'updated_at': g.get('updated_at') or '',
    }


def format_graph_for_prompt(graph: dict | None, playbook_rules: list[str] | None = None) -> str:
    cg = compact_graph_for_client(graph)
    lines: list[str] = [format_highest_priority_charter(cg.get('charter'))]
    if cg['north_star']:
        lock_tag = '【已锁定，严禁偏离或擅自改写】' if cg['north_star_locked'] else '【未锁定】'
        lines.append(f"主目标锚点（NORTH_STAR）{lock_tag}：{cg['north_star']}")
    lines.append(f"任务类型：{cg['task_type']} | 图谱版本：v{cg['version']}（节点 {cg['nodes_count']}，边 {cg['edges_count']}）")
    if cg['conclusions']:
        lines.append('已验证有效结论（✓）：')
        for item in cg['conclusions']:
            lines.append(f'  - ✓ {item}')
    if cg['active_blockers']:
        lines.append('当前活跃卡点（▶）：')
        for item in cg['active_blockers']:
            lines.append(f'  - ▶ {item}')
    if cg['rejected_paths']:
        lines.append('已否决死胡同（✗ 严禁重复推荐）：')
        for item in cg['rejected_paths']:
            lines.append(f'  - ✗ {item}')
    if cg['constraints']:
        lines.append('已确认硬约束（! 必须遵守）：')
        for item in cg['constraints']:
            lines.append(f'  - ! {item}')
    if cg['lessons']:
        lines.append('本窗口 RSI 历史反馈经验（必须吸收）：')
        for item in cg['lessons']:
            lines.append(f'  - ★ {item}')
    if playbook_rules:
        lines.append('跨窗口 Grounded RSI 策略库（按真实反馈验证有效）：')
        for item in playbook_rules[:MAX_PLAYBOOK_RULES]:
            lines.append(f'  - ◆ {item}')
    return '\n'.join(lines)


def validate_advice_payload(
    data: dict,
    fallback_title: str = '',
    *,
    allowed_paper_urls: set[str] | None = None,
    native_agent_suggestions: list[str] | None = None,
    reasoning_graph: dict | None = None,
    rsi_meta: dict | None = None,
) -> dict:
    suggested_title = clean_title(data.get('suggested_title')) or clean_title(fallback_title) or '当前任务窗口'
    goal = strip_reasoning_text(data.get('goal'), max_chars=400)
    progress = strip_reasoning_text(data.get('progress'), max_chars=500)
    direction = strip_reasoning_text(data.get('direction'), max_chars=500)
    alignment_check = strip_reasoning_text(data.get('alignment_check'), max_chars=360)
    drift_risk = str(data.get('drift_risk') or 'low').strip().lower()
    if drift_risk not in ('low', 'medium', 'high'):
        drift_risk = 'low'
    agent_suggestion_review = strip_reasoning_text(data.get('agent_suggestion_review'), max_chars=500)
    discussion = strip_reasoning_text(data.get('discussion'), max_chars=700)
    next_prompt = strip_reasoning_text(data.get('next_prompt'), max_chars=2000)
    if not next_prompt:
        raise ValueError('Model returned empty next_prompt')
    cg = compact_graph_for_client(reasoning_graph) if reasoning_graph is not None else None
    if cg and cg['north_star'] and not alignment_check:
        alignment_check = f"已对齐主目标「{cg['north_star'][:80]}」"
    payload = {
        'suggested_title': suggested_title,
        'goal': goal or (cg['north_star'] if cg and cg['north_star'] else '明确并推进当前窗口的核心任务目标'),
        'progress': progress or '已完成上一轮交互，等待下一步具体指示',
        'direction': direction or '聚焦当前目标缺口，按可执行步骤收敛',
        'alignment_check': alignment_check,
        'drift_risk': drift_risk,
        'agent_suggestion_review': agent_suggestion_review,
        'native_agent_suggestions': list(native_agent_suggestions or []),
        'ideas': sanitize_ideas(data.get('ideas')),
        'papers': sanitize_papers(data.get('papers'), allowed_urls=allowed_paper_urls),
        'discussion': discussion,
        'next_prompt': next_prompt,
    }
    if cg is not None:
        payload['reasoning_graph'] = cg
    if rsi_meta is not None:
        payload['rsi_meta'] = dict(rsi_meta)
    return payload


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


def _http_post_json(
    url: str,
    payload: dict,
    api_key: str,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    *,
    user_agent: str | None = None,
) -> dict:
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
            'User-Agent': user_agent or 'SuperMonoAgent-AdviceCoordinator/2',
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
    elif pid == 'kimi':
        if spec.get('is_coding') or spec.get('model') != 'kimi-k2.6':
            # Kimi coding / K3 thinking models spend reasoning tokens before JSON output
            payload['max_tokens'] = max(max_tokens, 2048)
            payload['reasoning_effort'] = 'low'
        else:
            payload['max_completion_tokens'] = max_tokens
            payload['thinking'] = {'type': 'disabled'}
    elif pid in ('qwen', 'deepseek'):
        payload['max_tokens'] = max_tokens
    else:
        payload['max_completion_tokens'] = max_tokens
    envelope = _http_post_json(
        url,
        payload,
        spec['api_key'],
        timeout=timeout,
        user_agent=spec.get('user_agent'),
    )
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
        lines.append('以下为原编程智能体（Codex / Claude Code / Kimi Code / Antigravity 等）自身给出的建议摘录（请纳入综合判断，合理则吸收优化，有偏差则修正）：')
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

                CREATE TABLE IF NOT EXISTS window_reasoning_graph (
                    room TEXT NOT NULL,
                    window_id TEXT NOT NULL,
                    charter TEXT NOT NULL DEFAULT '',
                    north_star TEXT NOT NULL DEFAULT '',
                    north_star_locked INTEGER NOT NULL DEFAULT 0,
                    task_type TEXT NOT NULL DEFAULT 'general',
                    version INTEGER NOT NULL DEFAULT 0,
                    graph_json TEXT NOT NULL DEFAULT '{}',
                    lessons_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (room, window_id)
                );

                CREATE TABLE IF NOT EXISTS advice_feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room TEXT NOT NULL,
                    window_id TEXT NOT NULL,
                    advice_id TEXT NOT NULL DEFAULT '',
                    task_type TEXT NOT NULL DEFAULT 'general',
                    provider TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL,
                    score REAL NOT NULL DEFAULT 0.0,
                    suggested_prompt TEXT NOT NULL DEFAULT '',
                    final_prompt TEXT NOT NULL DEFAULT '',
                    edit_summary TEXT NOT NULL DEFAULT '',
                    outcome_note TEXT NOT NULL DEFAULT '',
                    reviewed INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_feedback_window
                    ON advice_feedback(room, window_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_feedback_task
                    ON advice_feedback(task_type, reviewed, id DESC);

                CREATE TABLE IF NOT EXISTS advice_playbooks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_type TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    rules_json TEXT NOT NULL DEFAULT '[]',
                    baseline_accept_rate REAL NOT NULL DEFAULT 0.5,
                    sample_count INTEGER NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_playbooks_task_ver
                    ON advice_playbooks(task_type, version);
                '''
            )
            cols = {row[1] for row in conn.execute('PRAGMA table_info(window_reasoning_graph)').fetchall()}
            if 'charter' not in cols:
                conn.execute("ALTER TABLE window_reasoning_graph ADD COLUMN charter TEXT NOT NULL DEFAULT ''")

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

    # ---- Per-Window Persistent Reasoning Graph ----

    def get_reasoning_graph(self, room: str, window_id: str) -> dict:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                'SELECT charter, north_star, north_star_locked, task_type, version, graph_json, lessons_json, updated_at '
                'FROM window_reasoning_graph WHERE room=? AND window_id=?',
                (room, window_id),
            ).fetchone()
        if not row:
            return empty_reasoning_graph()
        try:
            body = json.loads(row['graph_json'] or '{}')
        except ValueError:
            body = {}
        try:
            lessons = json.loads(row['lessons_json'] or '[]')
        except ValueError:
            lessons = []
        charter = clean_charter(row['charter'] or '')
        return {
            'charter': charter,
            'north_star': row['north_star'] or derive_north_star_from_charter(charter),
            'north_star_locked': bool(row['north_star_locked']) or bool(charter),
            'task_type': normalize_task_type(row['task_type']),
            'version': int(row['version'] or 0),
            'nodes': body.get('nodes') if isinstance(body, dict) and isinstance(body.get('nodes'), list) else [],
            'edges': body.get('edges') if isinstance(body, dict) and isinstance(body.get('edges'), list) else [],
            'lessons': lessons if isinstance(lessons, list) else [],
            'updated_at': row['updated_at'] or '',
        }

    def save_reasoning_graph(self, room: str, window_id: str, graph: dict) -> dict:
        now = graph.get('updated_at') or utc_now_iso()
        charter = clean_charter(graph.get('charter'))
        north_star = strip_code_and_reasoning_text(graph.get('north_star'), max_chars=240) or derive_north_star_from_charter(charter)
        locked = 1 if (graph.get('north_star_locked') or charter) else 0
        task_type = normalize_task_type(graph.get('task_type'))
        version = int(graph.get('version') or 1)
        nodes = graph.get('nodes') if isinstance(graph.get('nodes'), list) else []
        edges = graph.get('edges') if isinstance(graph.get('edges'), list) else []
        lessons = [
            strip_reasoning_text(x, max_chars=140)
            for x in (graph.get('lessons') or [])
            if strip_reasoning_text(x, max_chars=140)
        ][-MAX_WINDOW_LESSONS:]
        graph_json = json.dumps({'nodes': nodes, 'edges': edges}, ensure_ascii=False, separators=(',', ':'))
        lessons_json = json.dumps(lessons, ensure_ascii=False, separators=(',', ':'))
        with self._lock, self._connect() as conn:
            conn.execute(
                'INSERT INTO window_reasoning_graph '
                '(room, window_id, charter, north_star, north_star_locked, task_type, version, graph_json, lessons_json, updated_at) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(room, window_id) DO UPDATE SET '
                'charter=excluded.charter, north_star=excluded.north_star, north_star_locked=excluded.north_star_locked, '
                'task_type=excluded.task_type, version=excluded.version, '
                'graph_json=excluded.graph_json, lessons_json=excluded.lessons_json, '
                'updated_at=excluded.updated_at',
                (room, window_id, charter, north_star, locked, task_type, version, graph_json, lessons_json, now),
            )
        return {
            'charter': charter,
            'north_star': north_star,
            'north_star_locked': bool(locked),
            'task_type': task_type,
            'version': version,
            'nodes': nodes,
            'edges': edges,
            'lessons': lessons,
            'updated_at': now,
        }

    def set_north_star_anchor(
        self,
        room: str,
        window_id: str,
        north_star: str = '',
        *,
        charter: str | None = None,
        locked: bool = True,
    ) -> dict:
        g = self.get_reasoning_graph(room, window_id)
        now = utc_now_iso()
        if charter is not None:
            g['charter'] = clean_charter(charter)
        clean = strip_code_and_reasoning_text(north_star, max_chars=240)
        if not clean and g.get('charter'):
            clean = derive_north_star_from_charter(g['charter'])
        if clean:
            old = g.get('north_star') or ''
            g['north_star'] = clean
            nodes = list(g.get('nodes') or [])
            edges = list(g.get('edges') or [])
            old_ns = next((n for n in nodes if n.get('type') == 'north_star' and n.get('status') == 'active'), None)
            if old_ns and _norm_node_key(old_ns.get('label', '')) != _norm_node_key(clean):
                old_ns['status'] = 'resolved'
                old_ns['evidence'] = '用户手动更新核心目标与验收标准'
                old_ns['updated_at'] = now
                new_id = _make_node_id('north_star', clean, {n['id'] for n in nodes})
                nodes.append({
                    'id': new_id,
                    'type': 'north_star',
                    'label': clean,
                    'status': 'active',
                    'evidence': '用户手动设定最高优先级目标与验收标准',
                    'updated_at': now,
                })
                edges.append({'from': old_ns['id'], 'to': new_id, 'relation': 'pivoted_to'})
            elif not old_ns:
                nodes.append({
                    'id': 'ns_main',
                    'type': 'north_star',
                    'label': clean,
                    'status': 'active',
                    'evidence': '用户手动设定最高优先级目标与验收标准',
                    'updated_at': now,
                })
            if old and _norm_node_key(old) != _norm_node_key(clean):
                g['version'] = int(g.get('version') or 0) + 1
            elif not g.get('version'):
                g['version'] = 1
            g['nodes'], g['edges'] = _prune_graph_nodes(nodes, edges)
        elif charter is not None:
            g['version'] = int(g.get('version') or 0) + 1
        g['north_star_locked'] = bool(locked) or bool(g.get('charter'))
        g['updated_at'] = now
        return self.save_reasoning_graph(room, window_id, g)

    def append_window_lesson(
        self,
        room: str,
        window_id: str,
        lesson: str = '',
        rejected_hint: str = '',
    ) -> dict:
        g = self.get_reasoning_graph(room, window_id)
        now = utc_now_iso()
        changed = False
        clean_lesson = strip_reasoning_text(lesson, max_chars=140)
        if clean_lesson:
            lessons = list(g.get('lessons') or [])
            norm_new = _norm_node_key(clean_lesson)
            if not any(_norm_node_key(x) == norm_new for x in lessons):
                lessons.append(clean_lesson)
                g['lessons'] = lessons[-MAX_WINDOW_LESSONS:]
                changed = True
        clean_rej = strip_code_and_reasoning_text(rejected_hint, max_chars=140)
        if clean_rej:
            nodes = list(g.get('nodes') or [])
            edges = list(g.get('edges') or [])
            norm_rej = _norm_node_key(clean_rej)
            if not any(n.get('status') == 'rejected' and _norm_node_key(n.get('label', '')) == norm_rej for n in nodes):
                nid = _make_node_id('hypothesis', clean_rej, {n['id'] for n in nodes})
                nodes.append({
                    'id': nid,
                    'type': 'hypothesis',
                    'label': clean_rej,
                    'status': 'rejected',
                    'evidence': '用户真实反馈已否决',
                    'updated_at': now,
                })
                g['nodes'], g['edges'] = _prune_graph_nodes(nodes, edges)
                changed = True
        if changed:
            g['version'] = int(g.get('version') or 0) + 1
            g['updated_at'] = now
            return self.save_reasoning_graph(room, window_id, g)
        return g

    # ---- Grounded RSI Feedback & Versioned Playbooks ----

    def record_feedback(
        self,
        *,
        room: str,
        window_id: str,
        action: str,
        advice_id: str = '',
        task_type: str = 'general',
        provider: str = '',
        model: str = '',
        suggested_prompt: str = '',
        final_prompt: str = '',
        edit_summary: str = '',
        outcome_note: str = '',
    ) -> dict:
        act = str(action or '').strip().lower()
        if act not in FEEDBACK_SCORES:
            raise ValueError('Invalid feedback action')
        score = FEEDBACK_SCORES[act]
        now = utc_now_iso()
        tt = normalize_task_type(task_type)
        s_prompt = strip_reasoning_text(suggested_prompt, max_chars=1200)
        f_prompt = strip_reasoning_text(final_prompt, max_chars=1200)
        e_sum = strip_reasoning_text(edit_summary, max_chars=400)
        o_note = strip_reasoning_text(outcome_note, max_chars=400)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                'INSERT INTO advice_feedback '
                '(room, window_id, advice_id, task_type, provider, model, action, score, '
                'suggested_prompt, final_prompt, edit_summary, outcome_note, reviewed, created_at) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)',
                (room, window_id, advice_id[:64], tt, provider[:40], model[:80], act, score, s_prompt, f_prompt, e_sum, o_note, now),
            )
            row_id = int(cur.lastrowid or 0)
        return {
            'id': row_id,
            'room': room,
            'window_id': window_id,
            'advice_id': advice_id[:64],
            'task_type': tt,
            'action': act,
            'score': score,
            'created_at': now,
        }

    def mark_feedback_reviewed(self, feedback_ids: list[int]) -> None:
        if not feedback_ids:
            return
        clean = [int(i) for i in feedback_ids if int(i) > 0]
        if not clean:
            return
        placeholders = ','.join('?' for _ in clean)
        with self._lock, self._connect() as conn:
            conn.execute(f'UPDATE advice_feedback SET reviewed=1 WHERE id IN ({placeholders})', clean)

    def unreviewed_feedback_for_task(self, task_type: str, limit: int = 12) -> list[dict]:
        tt = normalize_task_type(task_type)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                'SELECT * FROM advice_feedback WHERE task_type=? AND reviewed=0 ORDER BY id DESC LIMIT ?',
                (tt, max(1, min(30, int(limit)))),
            ).fetchall()
        rows.reverse()
        return [dict(r) for r in rows]

    def feedback_stats_for_task(self, task_type: str, since_iso: str = '') -> dict:
        tt = normalize_task_type(task_type)
        with self._lock, self._connect() as conn:
            if since_iso:
                rows = conn.execute(
                    'SELECT action, score FROM advice_feedback WHERE task_type=? AND created_at>=?',
                    (tt, since_iso),
                ).fetchall()
            else:
                rows = conn.execute(
                    'SELECT action, score FROM advice_feedback WHERE task_type=?',
                    (tt,),
                ).fetchall()
        total = len(rows)
        positive = sum(1 for r in rows if float(r['score']) > 0)
        avg_score = round(sum(float(r['score']) for r in rows) / total, 3) if total else 0.0
        accept_rate = round(positive / total, 3) if total else 0.5
        return {'total': total, 'positive': positive, 'accept_rate': accept_rate, 'avg_score': avg_score}

    def get_active_playbook(self, task_type: str) -> dict | None:
        tt = normalize_task_type(task_type)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                'SELECT * FROM advice_playbooks WHERE task_type=? AND active=1 ORDER BY version DESC LIMIT 1',
                (tt,),
            ).fetchone()
        if not row:
            return None
        try:
            rules = json.loads(row['rules_json'] or '[]')
        except ValueError:
            rules = []
        return {
            'task_type': row['task_type'],
            'version': int(row['version']),
            'rules': [str(x) for x in rules if str(x).strip()][:MAX_PLAYBOOK_RULES],
            'baseline_accept_rate': float(row['baseline_accept_rate']),
            'sample_count': int(row['sample_count']),
            'notes': row['notes'] or '',
            'created_at': row['created_at'] or '',
        }

    def save_playbook_version(
        self,
        task_type: str,
        rules: list[str],
        *,
        baseline_accept_rate: float,
        sample_count: int,
        notes: str = '',
    ) -> dict:
        tt = normalize_task_type(task_type)
        clean_rules = [strip_reasoning_text(r, max_chars=90) for r in rules if strip_reasoning_text(r, max_chars=90)][:MAX_PLAYBOOK_RULES]
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                'SELECT COALESCE(MAX(version), 0) AS max_ver FROM advice_playbooks WHERE task_type=?',
                (tt,),
            ).fetchone()
            next_ver = int(row['max_ver']) + 1
            conn.execute('UPDATE advice_playbooks SET active=0 WHERE task_type=?', (tt,))
            conn.execute(
                'INSERT INTO advice_playbooks '
                '(task_type, version, rules_json, baseline_accept_rate, sample_count, active, notes, created_at) '
                'VALUES (?, ?, ?, ?, ?, 1, ?, ?)',
                (
                    tt,
                    next_ver,
                    json.dumps(clean_rules, ensure_ascii=False, separators=(',', ':')),
                    float(baseline_accept_rate),
                    int(sample_count),
                    strip_reasoning_text(notes, max_chars=240),
                    now,
                ),
            )
        return {
            'task_type': tt,
            'version': next_ver,
            'rules': clean_rules,
            'baseline_accept_rate': float(baseline_accept_rate),
            'sample_count': int(sample_count),
            'notes': notes,
            'created_at': now,
        }

    def rollback_playbook(self, task_type: str, reason: str = '') -> dict | None:
        tt = normalize_task_type(task_type)
        with self._lock, self._connect() as conn:
            active_row = conn.execute(
                'SELECT version FROM advice_playbooks WHERE task_type=? AND active=1 ORDER BY version DESC LIMIT 1',
                (tt,),
            ).fetchone()
            if not active_row:
                return None
            prev_row = conn.execute(
                'SELECT * FROM advice_playbooks WHERE task_type=? AND version<? ORDER BY version DESC LIMIT 1',
                (tt, int(active_row['version'])),
            ).fetchone()
            conn.execute('UPDATE advice_playbooks SET active=0 WHERE task_type=?', (tt,))
            if not prev_row:
                return None
            conn.execute(
                'UPDATE advice_playbooks SET active=1, notes=? WHERE id=?',
                (strip_reasoning_text(f"回滚恢复：{reason}", max_chars=240), int(prev_row['id'])),
            )
        return self.get_active_playbook(tt)

    def rsi_status_summary(self) -> dict:
        with self._lock, self._connect() as conn:
            graph_count = int(conn.execute('SELECT COUNT(*) FROM window_reasoning_graph').fetchone()[0])
            fb_total = int(conn.execute('SELECT COUNT(*) FROM advice_feedback').fetchone()[0])
            fb_pos = int(conn.execute('SELECT COUNT(*) FROM advice_feedback WHERE score > 0').fetchone()[0])
            pb_rows = conn.execute(
                'SELECT task_type, version, rules_json, baseline_accept_rate, sample_count, created_at '
                'FROM advice_playbooks WHERE active=1 ORDER BY task_type'
            ).fetchall()
        playbooks = {}
        for r in pb_rows:
            try:
                rules = json.loads(r['rules_json'] or '[]')
            except ValueError:
                rules = []
            playbooks[r['task_type']] = {
                'version': int(r['version']),
                'rules_count': len(rules),
                'rules': rules,
                'baseline_accept_rate': float(r['baseline_accept_rate']),
                'sample_count': int(r['sample_count']),
                'created_at': r['created_at'],
            }
        return {
            'graphs_persisted': graph_count,
            'feedback_total': fb_total,
            'feedback_accept_rate': round(fb_pos / fb_total, 3) if fb_total else None,
            'active_playbooks': playbooks,
        }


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
        self._rsi_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='advice-rsi')
        self._inflight_lock = threading.Lock()
        self._inflight: dict[tuple[str, str], str] = {}
        self._fast_model_override = os.environ.get('ADVICE_FAST_MODEL', '').strip()
        self._use_fast_tier = os.environ.get('ADVICE_FAST_TIER', '1').strip().lower() not in ('0', 'false', 'off', 'no')

    def _fast_candidates_for(self, candidates: list[dict]) -> list[dict]:
        """Use Kimi k3.2-flash for Stage-1 graph/query speed while keeping k3.1-pro for final decisions."""
        if not self._use_fast_tier or not candidates:
            return list(candidates)
        first = candidates[0]
        fast_model = self._fast_model_override
        if not fast_model and first.get('id') == 'kimi' and first.get('is_coding') and first.get('model') != 'k3.2-flash':
            fast_model = 'k3.2-flash'
        if not fast_model or fast_model == first.get('model'):
            return list(candidates)
        fast_spec = {**first, 'model': fast_model}
        return [fast_spec, *candidates]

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
            'graph': compact_graph_for_client(self.store.get_reasoning_graph(room, window_id)),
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

    def get_graph(self, room: str, window_id: str) -> dict:
        graph = self.store.get_reasoning_graph(room, window_id)
        cg = compact_graph_for_client(graph)
        pb = self.store.get_active_playbook(cg['task_type'])
        return {
            'ok': True,
            'room': room,
            'window_id': window_id,
            'graph': cg,
            'playbook': pb,
        }

    def update_anchor(self, payload: dict) -> dict:
        room = str(payload.get('room') or '').strip()
        window_id = str(payload.get('window_id') or payload.get('session_id') or '').strip()
        if not room or not _SAFE_ID_RE.fullmatch(room):
            raise ValueError('Invalid or missing room')
        if not window_id or not _SAFE_ID_RE.fullmatch(window_id):
            raise ValueError('Invalid or missing window_id')
        has_charter = 'charter' in payload
        charter = clean_charter(payload.get('charter')) if has_charter else None
        north_star = strip_code_and_reasoning_text(payload.get('north_star') or payload.get('goal') or '', max_chars=240)
        locked = True if 'locked' not in payload else bool(payload.get('locked'))
        saved = self.store.set_north_star_anchor(room, window_id, north_star, charter=charter, locked=locked)
        recorded_text = charter or north_star
        if recorded_text:
            try:
                self.store.record_feedback(
                    room=room,
                    window_id=window_id,
                    action='anchor_updated',
                    task_type=saved.get('task_type') or 'general',
                    final_prompt=recorded_text,
                    outcome_note='用户手动设定最高优先级核心目标与验收标准',
                )
            except Exception:
                pass
        return {
            'ok': True,
            'room': room,
            'window_id': window_id,
            'graph': compact_graph_for_client(saved),
        }

    def _run_rsi_critic_and_evolve(
        self,
        *,
        room: str,
        window_id: str,
        action: str,
        task_type: str,
        suggested_prompt: str,
        final_prompt: str,
        outcome_note: str,
    ) -> None:
        candidates = self._ordered_candidates('auto')
        if not candidates:
            return
        fast_candidates = self._fast_candidates_for(candidates)
        # 1. Window-level RSI Critic (learn immediately from edits / overrides / rejections)
        if action in ('edited_send', 'ignored_override', 'regenerated') and (suggested_prompt or final_prompt):
            graph = self.store.get_reasoning_graph(room, window_id)
            charter_head = format_highest_priority_charter(graph.get('charter')) + '\n\n'
            critic_input = (
                charter_head
                + f"窗口主目标：{graph.get('north_star') or '未设定'}\n"
                f"用户反馈动作：{action}\n"
                f"原建议指令：\n{suggested_prompt or '（空）'}\n\n"
                f"用户实际编辑/发送指令：\n{final_prompt or '（用户触发重新生成）'}\n"
                + (f"\n执行结果备注：{outcome_note}\n" if outcome_note else '')
                + '\n请输出严格 JSON（lesson, rejected_hint, drift_observed）。'
            )
            try:
                parsed, _ = self._call_role_with_fallback(
                    fast_candidates,
                    system_prompt=CRITIC_SYSTEM_PROMPT,
                    user_content=critic_input,
                    schema_name='rsi_outcome_critic',
                    json_schema=CRITIC_JSON_SCHEMA,
                    max_tokens=400,
                )
                self.store.append_window_lesson(
                    room,
                    window_id,
                    lesson=str(parsed.get('lesson') or ''),
                    rejected_hint=str(parsed.get('rejected_hint') or ''),
                )
            except Exception:
                pass

        # 2. Cross-window Grounded RSI Playbook Rollback Guard & Evolution (flagship k3.1-pro)
        tt = normalize_task_type(task_type)
        active_pb = self.store.get_active_playbook(tt)
        if active_pb and active_pb.get('created_at'):
            post_stats = self.store.feedback_stats_for_task(tt, since_iso=active_pb['created_at'])
            if (
                post_stats['total'] >= RSI_EVOLVE_MIN_SAMPLES
                and post_stats['accept_rate'] < active_pb['baseline_accept_rate'] - RSI_ROLLBACK_DROP
            ):
                self.store.rollback_playbook(
                    tt,
                    reason=f"采纳率从 {active_pb['baseline_accept_rate']:.2f} 降至 {post_stats['accept_rate']:.2f}",
                )
                return

        unreviewed = self.store.unreviewed_feedback_for_task(tt, limit=12)
        if len(unreviewed) < RSI_EVOLVE_MIN_SAMPLES:
            return
        ids_to_mark = [int(r['id']) for r in unreviewed]
        stats = self.store.feedback_stats_for_task(tt)
        existing_rules = active_pb['rules'] if active_pb else []
        case_lines = []
        for idx, row in enumerate(unreviewed, 1):
            case_lines.append(
                f"[{idx}] 动作={row['action']} (分={row['score']})\n"
                f"  原建议: {(row.get('suggested_prompt') or '')[:180]}\n"
                f"  实际输入: {(row.get('final_prompt') or '')[:180]}"
            )
        evo_input = (
            f"任务类型：{tt}\n"
            f"当前采纳率：{stats['accept_rate']:.2f}（样本数 {stats['total']}）\n"
            f"当前策略规则：\n{json.dumps(existing_rules, ensure_ascii=False, indent=2)}\n\n"
            f"最新真实用户反馈案例：\n" + '\n'.join(case_lines) + '\n\n'
            '请输出严格 JSON（rules, summary）。'
        )
        try:
            parsed, _ = self._call_role_with_fallback(
                candidates,
                system_prompt=PLAYBOOK_EVOLUTION_SYSTEM_PROMPT,
                user_content=evo_input,
                schema_name='rsi_playbook_evolution',
                json_schema=PLAYBOOK_EVOLUTION_JSON_SCHEMA,
                max_tokens=700,
            )
            new_rules = [str(r).strip() for r in (parsed.get('rules') or []) if str(r).strip()][:MAX_PLAYBOOK_RULES]
            if new_rules:
                self.store.save_playbook_version(
                    tt,
                    new_rules,
                    baseline_accept_rate=stats['accept_rate'],
                    sample_count=stats['total'],
                    notes=str(parsed.get('summary') or 'RSI 自动策略进化'),
                )
            self.store.mark_feedback_reviewed(ids_to_mark)
        except Exception:
            pass

    def submit_feedback(self, payload: dict, *, sync: bool = False) -> dict:
        room = str(payload.get('room') or '').strip()
        window_id = str(payload.get('window_id') or payload.get('session_id') or '').strip()
        if not room or not _SAFE_ID_RE.fullmatch(room):
            raise ValueError('Invalid or missing room')
        if not window_id or not _SAFE_ID_RE.fullmatch(window_id):
            raise ValueError('Invalid or missing window_id')
        action = str(payload.get('action') or '').strip().lower()
        graph = self.store.get_reasoning_graph(room, window_id)
        task_type = normalize_task_type(payload.get('task_type') or graph.get('task_type'))
        suggested_prompt = str(payload.get('suggested_prompt') or '').strip()
        final_prompt = str(payload.get('final_prompt') or '').strip()
        outcome_note = str(payload.get('outcome_note') or '').strip()
        edit_summary = str(payload.get('edit_summary') or '').strip()
        if action == 'edited_send' and not edit_summary and suggested_prompt and final_prompt:
            edit_summary = f'原长 {len(suggested_prompt)} 字 -> 编辑后 {len(final_prompt)} 字'
        saved = self.store.record_feedback(
            room=room,
            window_id=window_id,
            action=action,
            advice_id=str(payload.get('advice_id') or '').strip(),
            task_type=task_type,
            provider=str(payload.get('provider') or '').strip(),
            model=str(payload.get('model') or '').strip(),
            suggested_prompt=suggested_prompt,
            final_prompt=final_prompt,
            edit_summary=edit_summary,
            outcome_note=outcome_note,
        )
        kwargs = {
            'room': room,
            'window_id': window_id,
            'action': action,
            'task_type': task_type,
            'suggested_prompt': suggested_prompt,
            'final_prompt': final_prompt,
            'outcome_note': outcome_note,
        }
        if sync:
            self._run_rsi_critic_and_evolve(**kwargs)
        else:
            self._rsi_pool.submit(self._run_rsi_critic_and_evolve, **kwargs)
        return {'ok': True, 'feedback': saved}

    def _run_dialogue_analyst(
        self,
        candidates: list[dict],
        dialogue_context: str,
        existing_graph: dict | None = None,
    ) -> tuple[dict, dict]:
        graph_block = ''
        if existing_graph and (existing_graph.get('north_star') or existing_graph.get('nodes')):
            graph_block = '=== 当前窗口已持久化的逻辑推理路径思维图 ===\n' + format_graph_for_prompt(existing_graph) + '\n\n'
        parsed, spec = self._call_role_with_fallback(
            candidates,
            system_prompt=ANALYST_SYSTEM_PROMPT,
            user_content=(
                graph_block
                + dialogue_context
                + '\n请输出严格 JSON（candidate_title, goal, progress, gaps, constraints, task_type, needs_research, research_focus, user_explicit_pivot, graph_delta）。'
            ),
            schema_name='dialogue_analyst_output',
            json_schema=ANALYST_JSON_SCHEMA,
            max_tokens=1100,
        )
        needs_research = parsed.get('needs_research')
        if not isinstance(needs_research, bool):
            needs_research = True
        analysis = {
            'candidate_title': clean_title(parsed.get('candidate_title')),
            'goal': strip_reasoning_text(parsed.get('goal'), max_chars=400),
            'progress': strip_reasoning_text(parsed.get('progress'), max_chars=500),
            'gaps': [strip_reasoning_text(g, max_chars=240) for g in (parsed.get('gaps') or [])[:4] if strip_reasoning_text(g, max_chars=240)],
            'constraints': [strip_reasoning_text(c, max_chars=200) for c in (parsed.get('constraints') or [])[:4] if strip_reasoning_text(c, max_chars=200)],
            'task_type': normalize_task_type(parsed.get('task_type')),
            'needs_research': needs_research,
            'research_focus': strip_reasoning_text(parsed.get('research_focus'), max_chars=200),
            'user_explicit_pivot': bool(parsed.get('user_explicit_pivot')),
            'graph_delta': parsed.get('graph_delta') if isinstance(parsed.get('graph_delta'), dict) else {},
        }
        return analysis, spec

    def _run_research_scout(
        self,
        candidates: list[dict],
        dialogue_context: str,
        *,
        graph: dict | None = None,
        needs_research: bool = True,
        research_focus: str = '',
    ) -> tuple[dict, dict, set[str]]:
        if not needs_research:
            return (
                {
                    'queries': [],
                    'papers_fetched': 0,
                    'ideas': [],
                    'papers': [],
                    'skipped': True,
                },
                candidates[0],
                set(),
            )

        graph_fence = ''
        if graph and (graph.get('north_star') or graph.get('nodes')):
            graph_fence = '=== 窗口逻辑思维图与防漂移围栏（严禁偏离主目标或重复已否决路线） ===\n' + format_graph_for_prompt(graph) + '\n\n'
        focus_hint = f'1号智能体指定检索焦点：{research_focus}\n' if research_focus else ''

        # Step 1: Extract concise arXiv search queries constrained to locked North Star & active blockers
        queries: list[str] = []
        focus = research_focus
        used_spec = candidates[0]
        try:
            q_parsed, used_spec = self._call_role_with_fallback(
                candidates,
                system_prompt=SCOUT_QUERY_SYSTEM_PROMPT,
                user_content=graph_fence + focus_hint + dialogue_context + '\n请输出严格 JSON（queries, focus）。',
                schema_name='research_scout_queries',
                json_schema=SCOUT_QUERY_JSON_SCHEMA,
                max_tokens=260,
            )
            queries = [str(q).strip() for q in (q_parsed.get('queries') or []) if str(q).strip()][:2]
            focus = strip_reasoning_text(q_parsed.get('focus'), max_chars=200) or focus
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

        # Step 3: Synthesize applicable novel ideas & filter relevant papers inside the graph fence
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
            paper_lines.append('本次未能获取到实时 arXiv 候选论文，请基于你的领域研究与工程经验提出 1~3 条紧扣主目标的高质量 Idea，papers 返回空数组 []。')

        scout_input = (
            graph_fence
            + dialogue_context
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
            'skipped': False,
        }
        return research, used_spec, allowed_urls

    def _run_multi_agent(
        self,
        candidates: list[dict],
        *,
        room: str,
        window_id: str,
        dialogue_context: str,
        fallback_title: str,
        native_agent_suggestions: list[str] | None = None,
        has_user_turn: bool = True,
    ) -> tuple[dict, dict, list[dict]]:
        fast_candidates = self._fast_candidates_for(candidates)
        existing_graph = self.store.get_reasoning_graph(room, window_id)

        # Stage 1: Agent 1 (图谱与对话梳理智能体) runs FIRST to incrementally evolve the Reasoning Graph
        analyst_result: dict | None = None
        analyst_spec: dict | None = None
        try:
            analyst_result, analyst_spec = self._run_dialogue_analyst(
                fast_candidates,
                dialogue_context,
                existing_graph=existing_graph,
            )
        except Exception:
            analyst_result = None

        if analyst_result:
            updated_graph = merge_graph_delta(existing_graph, analyst_result, has_user_turn=has_user_turn)
            updated_graph = self.store.save_reasoning_graph(room, window_id, updated_graph)
        else:
            updated_graph = existing_graph

        # Stage 2: Agent 2 (受控 Idea 与论文智能体) runs ONLY when needed, strictly fenced by the updated graph
        needs_research = True if analyst_result is None else bool(analyst_result.get('needs_research', True))
        research_focus = (analyst_result or {}).get('research_focus') or ''
        scout_result: dict = {'queries': [], 'papers_fetched': 0, 'ideas': [], 'papers': [], 'skipped': not needs_research}
        scout_spec: dict | None = None
        allowed_urls: set[str] = set()
        try:
            scout_result, scout_spec, allowed_urls = self._run_research_scout(
                fast_candidates,
                dialogue_context,
                graph=updated_graph,
                needs_research=needs_research,
                research_focus=research_focus,
            )
        except Exception:
            scout_result = {'queries': [], 'papers_fetched': 0, 'ideas': [], 'papers': [], 'skipped': False}
            allowed_urls = set()

        # Stage 3: Agent 3 (防漂移讨论决策智能体 — ALWAYS uses flagship candidates e.g. k3.1-pro)
        task_type = normalize_task_type(updated_graph.get('task_type'))
        active_playbook = self.store.get_active_playbook(task_type)
        playbook_rules = active_playbook['rules'] if active_playbook else []
        graph_prompt = format_graph_for_prompt(updated_graph, playbook_rules=playbook_rules)

        mod_sections = [
            '=== 窗口持久化逻辑推理路径思维图与 Grounded RSI 经验 ===',
            graph_prompt,
            '',
            '=== 原始窗口对话摘要 ===',
            dialogue_context,
            '',
            '=== 1号智能体（对话梳理智能体）汇报 ===',
            json.dumps(analyst_result or {'note': '梳理阶段降级，请直接依据思维图与原始对话'}, ensure_ascii=False, indent=2),
            '',
            '=== 2号智能体（Idea 与论文检索智能体）汇报 ===',
            json.dumps(
                {
                    'skipped': bool(scout_result.get('skipped')),
                    'ideas': scout_result.get('ideas', []),
                    'papers': scout_result.get('papers', []),
                },
                ensure_ascii=False,
                indent=2,
            ),
            '',
            '请严格围绕锁定主目标（NORTH_STAR）组织多方讨论，严禁重复已否决路线，并输出最终收敛的最优严格 JSON（suggested_title, goal, progress, direction, alignment_check, drift_risk, agent_suggestion_review, ideas, papers, discussion, next_prompt）。',
        ]
        mod_parsed, mod_spec = self._call_role_with_fallback(
            candidates,
            system_prompt=MODERATOR_SYSTEM_PROMPT,
            user_content='\n'.join(mod_sections),
            schema_name='discussion_moderator_output',
            json_schema=MODERATOR_JSON_SCHEMA,
            max_tokens=1800,
        )
        rsi_meta = {
            'task_type': task_type,
            'graph_version': int(updated_graph.get('version') or 0),
            'north_star_locked': bool(updated_graph.get('north_star_locked')),
            'lessons_count': len(updated_graph.get('lessons') or []),
            'playbook_version': int(active_playbook['version']) if active_playbook else 0,
            'research_skipped': bool(scout_result.get('skipped')),
        }
        advice = validate_advice_payload(
            mod_parsed,
            fallback_title=(analyst_result or {}).get('candidate_title') or fallback_title,
            allowed_paper_urls=allowed_urls,
            native_agent_suggestions=native_agent_suggestions,
            reasoning_graph=updated_graph,
            rsi_meta=rsi_meta,
        )
        if not advice['ideas'] and scout_result.get('ideas'):
            advice['ideas'] = scout_result['ideas'][:2]
        if not advice['papers'] and scout_result.get('papers'):
            advice['papers'] = scout_result['papers'][:2]

        agents_meta = [
            {
                'role': 'dialogue_analyst',
                'name': '图谱与对话梳理智能体',
                'provider': (analyst_spec or mod_spec)['id'],
                'model': (analyst_spec or mod_spec)['model'],
                'ok': analyst_result is not None,
                'graph_version': int(updated_graph.get('version') or 0),
            },
            {
                'role': 'research_scout',
                'name': '受控Idea与论文智能体',
                'provider': (scout_spec or mod_spec)['id'],
                'model': (scout_spec or mod_spec)['model'],
                'ok': scout_spec is not None,
                'skipped': bool(scout_result.get('skipped')),
                'papers_fetched': scout_result.get('papers_fetched', 0),
                'ideas_count': len(scout_result.get('ideas', [])),
                'queries': scout_result.get('queries', []),
            },
            {
                'role': 'discussion_moderator',
                'name': '防漂移讨论决策智能体',
                'provider': mod_spec['id'],
                'model': mod_spec['model'],
                'ok': True,
                'drift_risk': advice.get('drift_risk', 'low'),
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
        existing_graph = self.store.get_reasoning_graph(room, window_id)
        charter_text = existing_graph.get('charter') or ''

        fp_payload = json.dumps(
            {
                'mode': mode,
                'provider': requested_provider,
                'charter': charter_text,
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

        dialogue_context = (
            format_highest_priority_charter(charter_text)
            + '\n\n'
            + build_coordinator_input(
                window_title=effective_title,
                agent=effective_agent,
                turns=turns,
                last_output=effective_output,
                native_agent_suggestions=native_suggestions,
            )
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
                room=room,
                window_id=window_id,
                dialogue_context=dialogue_context,
                fallback_title=effective_title,
                native_agent_suggestions=native_suggestions,
                has_user_turn=any(t.get('role') == 'user' for t in turns),
            )

        eff_charter, charter_is_default = effective_charter_text(charter_text)
        advice_id = hashlib.sha256(f'{room}\0{window_id}\0{fingerprint}\0{utc_now_iso()}'.encode('utf-8')).hexdigest()[:16]
        record = {
            'advice_id': advice_id,
            'room': room,
            'window_id': window_id,
            'session_id': session_id,
            'window_title': effective_title,
            'charter': charter_text,
            'effective_charter': eff_charter,
            'charter_is_default': charter_is_default,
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
        existing_graph = self.store.get_reasoning_graph(room, window_id)
        fp_payload = json.dumps(
            {
                'mode': mode,
                'provider': requested_provider,
                'charter': existing_graph.get('charter') or '',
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
                    'architecture': 'multi_agent_3_plus_1_rsi_graph',
                    'agents': ['dialogue_analyst', 'research_scout', 'discussion_moderator', 'outcome_critic'],
                    'providers': coordinator.list_providers(),
                    'rsi': coordinator.store.rsi_status_summary(),
                })
                return
            if not is_authorized(self.headers, tokens):
                self._send_json(401, {'ok': False, 'error': 'unauthorized'})
                return
            if path == '/api/v1/providers':
                self._send_json(200, {'ok': True, 'providers': coordinator.list_providers()})
                return
            if path == '/api/v1/rsi/status':
                self._send_json(200, {'ok': True, **coordinator.store.rsi_status_summary()})
                return
            if path == '/api/v1/graph':
                qs = parse_qs(urlsplit(self.path).query)
                room = (qs.get('room') or [''])[0].strip()
                window_id = (qs.get('window_id') or [''])[0].strip()
                if not room or not _SAFE_ID_RE.fullmatch(room) or not window_id or not _SAFE_ID_RE.fullmatch(window_id):
                    self._send_json(400, {'ok': False, 'error': 'invalid_room_or_window'})
                    return
                self._send_json(200, coordinator.get_graph(room, window_id))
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

            if path == '/api/v1/anchor':
                try:
                    result = coordinator.update_anchor(payload)
                except ValueError as exc:
                    self._send_json(400, {'ok': False, 'error': str(exc)})
                    return
                self._send_json(200, result)
                return

            if path == '/api/v1/feedback':
                try:
                    result = coordinator.submit_feedback(payload)
                except ValueError as exc:
                    self._send_json(400, {'ok': False, 'error': str(exc)})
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
