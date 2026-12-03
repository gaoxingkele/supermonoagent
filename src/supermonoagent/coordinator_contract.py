"""Reject malformed model results and bind every citation to its source."""
import hashlib
import re

from .assistant_provider import AnalysisError
from .conversation_contract import canonical_json


MAX_EVIDENCE = 5
MAX_INPUT = 8_000
MAX_RESULT = 12_000
KINDS = frozenset({'window', 'project', 'question', 'test'})
ERRORS = frozenset({
    'invalid_config', 'invalid_input', 'request_too_large', 'cancelled', 'timeout',
    'rate_limited', 'unauthorized', 'provider_unavailable', 'provider_rejected',
    'response_too_large', 'invalid_response', 'provider_closed',
})


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value):
        raise AnalysisError('invalid_input')
    return value


def request_fields(params):
    kind = params.get('kind')
    if not isinstance(kind, str) or kind not in KINDS:
        raise AnalysisError('invalid_input')
    session_id = identifier(params.get('session_id')) if kind == 'window' else None
    if kind != 'window' and 'session_id' in params:
        raise AnalysisError('invalid_input')
    question = params.get('question', '')
    if not isinstance(question, str) or len(question) > 1200 or any(
            ord(ch) < 32 and ch not in '\n\t' or 0xd800 <= ord(ch) <= 0xdfff for ch in question):
        raise AnalysisError('invalid_input')
    question = question.strip()
    if bool(question) != (kind == 'question'):
        raise AnalysisError('invalid_input')
    return kind, session_id, question


def digest(value):
    return hashlib.sha256(canonical_json(value)).hexdigest()


def checked_input(kind, question, evidence, identity):
    revision = int(digest([identity, kind, question, evidence])[:12], 16)
    model_input = dict(scope_revision=revision, kind=kind, question=question, evidence=evidence)
    if len(canonical_json(model_input)) > MAX_INPUT:
        raise AnalysisError('request_too_large')
    return model_input


def _text(value, limit):
    if (not isinstance(value, str) or not 0 < len(value.strip()) <= len(value) <= limit
            or any(ord(ch) < 32 and ch not in '\n\t' or 0xd800 <= ord(ch) <= 0xdfff for ch in value)):
        raise AnalysisError('invalid_response')


def _limits(values):
    if not isinstance(values, list) or len(values) > 5:
        raise AnalysisError('invalid_response')
    for value in values:
        _text(value, 300)


def validate_result(result, model_input):
    if (not isinstance(result, dict) or set(result) != {
            'schema_version', 'scope_revision', 'summary', 'items', 'limitations'}
            or type(result['schema_version']) is not int or result['schema_version'] != 1
            or type(result['scope_revision']) is not int
            or result['scope_revision'] != model_input['scope_revision']):
        raise AnalysisError('invalid_response')
    _text(result['summary'], 1800)
    _limits(result['limitations'])
    allowed = {}
    for evidence in model_input['evidence']:
        allowed.setdefault(evidence['session_id'], set()).add(evidence['evidence_id'])
    items = result['items']
    if not isinstance(items, list) or len(items) > MAX_EVIDENCE:
        raise AnalysisError('invalid_response')
    seen = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {
                'session_id', 'evidence_status', 'conclusion', 'evidence_refs', 'limitations', 'suggestion'}:
            raise AnalysisError('invalid_response')
        session_id = item['session_id']
        if not isinstance(session_id, str) or session_id not in allowed or session_id in seen:
            raise AnalysisError('invalid_response')
        seen.add(session_id)
        status, refs = item['evidence_status'], item['evidence_refs']
        if (status not in ('observed', 'inferred', 'unknown')
                or not isinstance(refs, list) or len(refs) > MAX_EVIDENCE
                or any(not isinstance(ref, str) or ref not in allowed[session_id] for ref in refs)
                or len(set(refs)) != len(refs) or status == 'observed' and not refs):
            raise AnalysisError('invalid_response')
        _text(item['conclusion'], 600)
        _text(item['suggestion'], 450)
        _limits(item['limitations'])
    if len(canonical_json(result)) > MAX_RESULT:
        raise AnalysisError('response_too_large')
    return result
