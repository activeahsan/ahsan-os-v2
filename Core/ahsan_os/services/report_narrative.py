"""Budget-independent reviews derived exclusively from immutable report inputs."""
from functools import lru_cache
import hashlib
import json
import re

VERSION = 'task-focused-review-v3'
APPROVED = {'steps','sleep_duration','time_in_bed','lecture_parts','focused_minutes',
            'workout_minutes','body_weight','lean_body_mass','questions_solved'}


@lru_cache(maxsize=256)
def _review(packed: str, revision_id: str):
    from .metric_resolution import ALIASES
    c = json.loads(packed)
    period, summary, coverage = c.get('period',{}), c.get('summary',{}), c.get('coverage',{})
    selected = []
    for key, metric in c.get('metrics',{}).items():
        pieces = key.split('|')
        name = re.sub(r'[^a-z0-9.]+','_',pieces[0].lower()).strip('_')
        name = ALIASES.get(name,name)
        if name not in APPROVED:
            continue
        if not isinstance(metric.get('average'),(int,float)) or not isinstance(metric.get('total'),(int,float)):
            continue
        source = ', '.join(s for s in metric.get('sources',[]) if s in {'pulshealth','apple_health','mi_fitness','telegram','self_report','daily_pulse','dashboard_command'}) or 'recorded measurements'
        if name in {'time_in_bed','sleep_duration'}:
            source += ' · source-specific series' if len(pieces)>3 else ' · legacy series, device/source unspecified'
        unit = pieces[2] if len(pieces)>2 and len(pieces[2])<24 and re.fullmatch(r'[a-zA-Z0-9% _-]+',pieces[2]) else ''
        selected.append((name, metric, source, unit))
    facts = []
    for name,m,source,unit in selected[:5]:
        total = name in {'lecture_parts','focused_minutes','workout_minutes','questions_solved'}
        value = m['total'] if total else m['average']
        description = 'Time in Bed' if name=='time_in_bed' else name.replace('_',' ')
        facts.append(f"You recorded {value:g} {unit} {'in total' if total else 'on average'} for {description}, across {m.get('coverage_days',0)} observed days ({source}).")
    if not facts:
        facts = ['There are no supported numerical activity or health measurements in this snapshot, so there is no reliable progress total to quote.']
    pulses = summary.get('pulse_coverage_days',0)
    ratings = ', '.join(f"{name} {summary[name+'_average']:g}/10" for name in ('mood','energy','stress')
                        if isinstance(summary.get(name+'_average'),(int,float)))
    pulse_text = f"Your daily ratings were available on {pulses} days" + (f", averaging {ratings}." if ratings else '. Mood, energy and stress are unknown for this period.')
    completed = [x for x in c.get('commitments',[]) if x.get('status')=='completed']
    unresolved = [x for x in c.get('commitments',[]) if x.get('status') in {'proposed','confirmed','in_progress'}]
    schedule = f"The frozen commitment snapshot contains {len(completed)} completed and {len(unresolved)} unresolved items." if c.get('commitments') is not None else 'Historical commitment status was not available in this snapshot.'
    titles=[' '.join(item.get('title','').split()[:12]) for item in completed[:2] if item.get('title')]
    if titles:schedule+=' Completed: '+ '; '.join(titles)+'.'
    comparison=c.get('comparison',{})
    comparison_text='A compatible previous-period comparison is unavailable; missing or partial periods are not scored as declines.'
    if comparison.get('rows'):
        comparison_text='Compared with the preceding compatible period: '+' '.join(
            row['metric'].replace('_',' ')+f" {row['current']:g} versus {row['previous']:g} {row['unit']} ({row['direction']}; {row['current_observed_days']} versus {row['previous_observed_days']} observed days)."
            for row in comparison['rows'][:3])
    study = any(name in {'lecture_parts','focused_minutes','questions_solved'} for name,_,_,_ in selected)
    next_output = 'Choose one manageable CA study activity and tell Telegram when it is finished; count lecture parts separately from whole lectures.' if study else 'Choose one manageable activity in an active pillar, give it a realistic slot, and tell Telegram when it is finished.'
    text = '\n\n'.join([
        f"Ahsan, here is your review for {period.get('start','unknown')} to {period.get('end','unknown')}. This is based on the records frozen for that period. The aim is to make the next few days easier to act on: keep what helped, notice where the evidence is thin, and choose a small adjustment you can actually repeat.",
        'What is recorded\n'+' '.join(facts)+' '+pulse_text+'\n'+comparison_text,
        f"What needs attention\n{schedule} The award ledger shows {summary.get('xp_total',0):g} XP. That number describes recorded awards; it does not measure your effort, character, or the value of a rest day. Health samples can arrive frequently, so a high record count by itself does not mean more completed work.",
        'Missing daily ratings or activity logs limit what this review can say. A missing day could mean you rested, were busy, or did something that was never recorded. It cannot honestly be scored as failure. Device measurements and your own ratings also answer different questions, and neither tells us by itself what caused a difficult day.',
        'Two next steps\n1. '+next_output+'\n2. Use the evening check-in to add any missing energy, mood and stress ratings and resolve one open commitment. If it was a rest day, say that. A short reply is enough; you do not need to fill out the dashboard each day.',
        'Keep the review useful\nIf a recorded value is wrong, correct the original evidence rather than trying to compensate in your next entry. If a goal is no longer relevant, cancel or postpone it. The point of the calendar is to hold a realistic agreement, and the point of the ratings is to describe your experience with as little logging effort as possible.',
        'Evidence and limits\nThese are descriptive observations, not proof that sleep, stress or any other factor caused an outcome. Later notes and reflections cannot change this closed snapshot. Where personal context was unavailable, it remains missing. You can open the report details for sources, coverage and the original revision, and keep any reflection for the next reporting cycle.'
    ])
    if len(text.split())>500:
        text='\n\n'.join(p for p in text.split('\n\n') if not p.startswith('Keep the review useful'))
    return {'text':text,'revision_id':revision_id,'input_hash':hashlib.sha256(packed.encode()).hexdigest(),
            'prompt_version':VERSION,'mode':'deterministic','word_count':len(text.split()),
            'evidence':[{'reference':'report_revision:'+revision_id,'period':period}]}


def narrative_for_revision(revision):
    return _review(json.dumps(revision.content,sort_keys=True,separators=(',',':')),revision.revision_id)
