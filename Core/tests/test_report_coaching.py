from types import SimpleNamespace
from copy import deepcopy
import json
from ahsan_os.services.report_coaching import coaching_for_revision,_brief
from ahsan_os.services.report_narrative import narrative_for_revision


def sample(**changes):
    content={'period':{'start':'2026-10-05','end':'2026-10-11'},
        'summary':{'pulse_coverage_days':2,'energy_average':0,'mood_average':6,'stress_average':4},
        'coverage':{'events':.3},'commitments':[{'status':'completed'},{'status':'confirmed'}],
        'metrics':{'lecture_parts|telegram|parts':{'total':4,'average':2,'observations':2,'coverage_days':2},
                   'time_in_bed|mi_fitness|hours':{'total':10,'average':5,'observations':2,'coverage_days':2},
                   'steps|pulshealth|count':{'total':12000,'average':6000,'observations':2,'coverage_days':2}}}
    content.update(changes)
    return SimpleNamespace(revision_id='synthetic-coaching',content=content)


def test_concise_review_uses_specific_frozen_facts_and_preserves_inputs():
    revision=sample();before=deepcopy(revision.content)
    old=narrative_for_revision(revision);new=coaching_for_revision(revision)
    assert new['word_count']<260 and new['word_count']<old['word_count']*.7
    assert '4 lecture parts' in new['text'] and '4 lectures' not in new['text']
    assert 'Time in Bed' in new['text'] and 'not time asleep' in new['text']
    assert 'energy 0/10' in new['text']
    assert 'historical status' in new['text']
    assert len(new['sections'][-1]['items'])<=2
    assert revision.content==before
    assert coaching_for_revision(revision)==new
    assert coaching_for_revision(SimpleNamespace(revision_id='another',content=revision.content))['revision_id']=='another'


def test_empty_and_partial_data_does_not_invent_praise_or_diagnoses():
    empty=coaching_for_revision(sample(metrics={},summary={},commitments=[]))
    assert 'too little recorded activity' in empty['intro']
    assert 'rest days' in empty['text'] and 'no mood' in empty['text'].lower()
    assert 'depression' not in empty['text'] and 'lazy' not in empty['text']
    assert all(s['heading']!='What changed' for s in empty['sections'])


def test_competing_sources_are_not_added_and_sparse_sampling_is_named():
    r=sample(metrics={
        'steps|pulshealth|count':{'total':12000,'average':6000,'observations':4,'coverage_days':2},
        'steps|telegram|count':{'total':20000,'average':10000,'observations':2,'coverage_days':2}})
    text=coaching_for_revision(r)['text']
    assert '6000' in text and 'recorded observation' in text
    assert '32000' not in text and '16000' not in text


def test_comparison_comes_from_frozen_compatible_rows_and_zero_is_not_infinite():
    comparison={'status':'available','rows':[{'metric':'lecture_parts','current':10,'previous':0,'change':10,
        'current_observed_days':3,'previous_observed_days':2}]}
    result=coaching_for_revision(sample(comparison=comparison))
    assert '10 versus 0' in result['text'] and '+10' in result['text']
    assert '%' not in result['text']
    assert 'Patterns and possible explanations' in [s['heading'] for s in result['sections']]
    assert '10 versus 0' not in coaching_for_revision(sample(comparison={**comparison,'status':'unavailable'}))['text']


def test_serialization_adds_compact_view_without_changing_saved_narrative():
    from ahsan_os.services.reporting import serialize_revision
    r=sample();r.narrative={'text':'Original published text'}
    r.revision_number=1;r.revision_type='quantitative';r.change_summary='Original'
    r.local_context_status='missing';r.model_version='saved-model';r.scoring_version='saved-score'
    from datetime import datetime,timezone
    r.published_at=datetime(2026,10,12,tzinfo=timezone.utc)
    content=deepcopy(r.content);saved=deepcopy(r.narrative)
    output=serialize_revision(r)
    assert output['coaching_review']['revision_id']==r.revision_id
    assert output['narrative']==saved and r.narrative==saved and r.content==content
    assert json.dumps(output['content'],sort_keys=True)==json.dumps(content,sort_keys=True)
