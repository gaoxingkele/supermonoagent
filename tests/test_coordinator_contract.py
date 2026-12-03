from copy import deepcopy

import pytest

from supermonoagent.assistant_provider import AnalysisError
from supermonoagent.coordinator_contract import checked_input, request_fields, validate_result


EVIDENCE = [
    dict(evidence_id='ref-a', session_id='sid-a', window_id='win-a', status='running',
         source_type='managed_runtime', provider='codex', revision=2),
    dict(evidence_id='ref-b', session_id='sid-b', window_id='win-b', status='waiting_permission',
         source_type='managed_runtime', provider='claude', revision=4),
]


def answer(request):
    return dict(schema_version=1, scope_revision=request['scope_revision'], summary='Synthetic result.',
                limitations=['Only runtime metadata available.'], items=[
        dict(session_id=e['session_id'], evidence_status='observed', conclusion=e['status'],
             evidence_refs=[e['evidence_id']], limitations=[], suggestion='Check the session.')
        for e in request['evidence']
    ])


@pytest.mark.parametrize('field,value', [
    ('schema_version', True), ('scope_revision', 0), ('summary', '\ud800'),
    ('limitations', ['x'] * 6), ('instructions', 'execute'), ('items', [{}]),
])
def test_rejects_malformed_root(field, value):
    request = checked_input('project', '', EVIDENCE, 'epoch')
    result = answer(request)
    assert validate_result(result, request) == result
    result[field] = value
    with pytest.raises(AnalysisError, match='invalid_response'):
        validate_result(result, request)


@pytest.mark.parametrize('field,value', [
    ('session_id', 'other-owner'), ('session_id', 'sid-b'), ('evidence_refs', ['ref-b']),
    ('evidence_refs', ['made-up']), ('evidence_refs', []), ('evidence_status', 'verified'),
    ('command', 'write a file'),
])
def test_rejects_unbound_or_executable_evidence(field, value):
    request = checked_input('project', '', EVIDENCE, 'epoch')
    result = answer(request)
    result['items'][0][field] = value
    with pytest.raises(AnalysisError, match='invalid_response'):
        validate_result(result, request)


def test_generations_and_preview_budgets():
    request = checked_input('question', 'question', EVIDENCE, 'epoch')
    assert checked_input('question', 'different', EVIDENCE, 'epoch') != request
    assert checked_input('question', 'question', EVIDENCE, 'new epoch') != request
    moved = deepcopy(EVIDENCE)
    moved[0]['revision'] += 1
    assert checked_input('question', 'question', moved, 'epoch') != request
    with pytest.raises(AnalysisError, match='request_too_large'):
        checked_input('question', 'x' * 8001, EVIDENCE, 'epoch')


@pytest.mark.parametrize('params', [
    {'kind': []}, {'kind': 'window'}, {'kind': 'project', 'session_id': 'sid'},
    {'kind': 'test', 'question': 'runtime data'}, {'kind': 'question', 'question': '  '},
    {'kind': 'question', 'question': '\ud800'}, {'kind': 'question', 'question': 'x' * 1201},
])
def test_rejects_unapproved_input_shapes(params):
    with pytest.raises(AnalysisError, match='invalid_input'):
        request_fields(params)
