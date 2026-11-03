"""Concise presentation of a frozen revision; no live recall, writes or model calls."""
from functools import lru_cache
import hashlib
import json
import math
from .metric_resolution import ALIASES

VERSION='evidence-coaching-v2'
SOURCES={'pulshealth':'PulsHealth','mi_fitness':'Mi Fitness','apple_health':'Apple Health',
         'telegram':'Telegram','self_report':'self-report','daily_pulse':'Daily Pulse','dashboard_command':'dashboard'}
LABELS={'lecture_parts':'lecture parts','questions_solved':'questions','focused_minutes':'focus minutes',
        'workout_minutes':'exercise minutes','sleep_duration':'measured sleep','time_in_bed':'Time in Bed','steps':'steps',
        'business.dials':'business dials','work.dials':'work dials','business.calls':'business calls',
        'work.calls':'work calls','business.meetings':'business meetings','work.meetings':'work meetings',
        'walking_running_distance':'walking/running distance','active_energy':'active energy'}


def numeric(value):
    return type(value) in (int,float) and math.isfinite(value)


@lru_cache(maxsize=256)
def _brief(packed,revision_id):
    c=json.loads(packed);summary=c.get('summary',{});period=c.get('period',{})
    selected={}
    # Keep source/partition series separate. Choose the best-covered one for a short
    # view; every other series stays available in the original quantitative details.
    for key,m in sorted(c.get('metrics',{}).items(),key=lambda x:(-x[1].get('coverage_days',0),x[0])):
        pieces=key.split('|');name=ALIASES.get(pieces[0],pieces[0])
        if name in LABELS and name not in selected and numeric(m.get('average')) and numeric(m.get('total')):
            selected[name]=(key,m,pieces)
    facts=[];study=False
    for name in LABELS:
        if name not in selected:continue
        _,m,pieces=selected[name];days=m.get('coverage_days',0)
        source=SOURCES.get(pieces[1] if len(pieces)>1 else '', 'recorded source')
        if name in {'lecture_parts','questions_solved','focused_minutes','workout_minutes','business.dials','work.dials','business.calls','work.calls','business.meetings','work.meetings'}:
            fact=f"You logged {m['total']:g} {LABELS[name]} across {days} recorded days."
            study=study or name!='workout_minutes'
        else:
            unit=pieces[2] if len(pieces)>2 else ''
            unit=' hours' if unit in {'hours','h','hr'} else ''
            basis='recorded day' if m.get('observations')==days else 'recorded observation'
            fact=f"{LABELS[name].capitalize() if name!='time_in_bed' else LABELS[name]} averaged {m['average']:g}{unit} per {basis} ({source}; {days} days)."
            if name=='time_in_bed':fact+=' This measures time in bed, not time asleep.'
        facts.append(fact)
        if len(facts)==10:break
    completed=sum(x.get('status')=='completed' for x in c.get('commitments',[]))
    open_count=sum(x.get('status') in {'proposed','confirmed','in_progress'} for x in c.get('commitments',[]))
    coverage=c.get('coverage',{}).get('events')
    intro=(f"Ahsan, {completed} commitments were marked done in this period." if completed else
           'Ahsan, here is what your activity records and check-ins show for this period.' if facts and numeric(coverage) and coverage>=.7 else
           'Ahsan, there are some useful records here, but not enough to judge the whole period.' if facts else
           'Ahsan, there is too little recorded activity here to give you a useful progress verdict yet.')
    if not facts:facts=['No supported study, exercise, steps or sleep measurements were recorded in this snapshot.']
    pulses=summary.get('pulse_coverage_days',0)
    ratings=', '.join(f"{name} {summary[name+'_average']:g}/10" for name in ('mood','energy','stress') if numeric(summary.get(name+'_average')))
    watch=[]
    if ratings:watch.append(f"On {pulses} check-in days, your averages were {ratings}. These describe the days you rated.")
    elif not pulses:watch.append('There are no mood, energy or stress ratings here to explain how the period felt.')
    if open_count:watch.append(f"At the report cutoff, {open_count} commitments were still open. That is their historical status, not a check of your current list.")
    if numeric(coverage) and 0<=coverage<.7:
        watch.append('Activity records cover only part of this period. Unlogged days remain unknown, including any unlogged rest days.')
    if not watch:watch=['These records describe what happened; they do not establish why.']
    changes=[]
    comparison=c.get('comparison',{})
    if comparison.get('status')=='available':
        for row in comparison.get('rows',[]):
            name=ALIASES.get(row.get('metric'),row.get('metric'))
            if name not in LABELS or not all(numeric(row.get(k)) for k in ('current','previous','change')):continue
            changes.append(f"{LABELS[name].capitalize()}: {row['current']:g} versus {row['previous']:g} previously (change {row['change']:+g}; {row.get('current_observed_days',0)} versus {row.get('previous_observed_days',0)} observed days).")
            break
    steps=[]
    if open_count:steps.append('If those older commitments are still relevant, choose one to do next. Remove or reschedule anything that no longer fits.')
    elif study:steps.append('For your next study session, choose one lecture part or question set. Record what you finish so the next review can compare it.')
    else:steps.append('Choose one activity you actually want to do next, then record its completion. No need to create a long task list.')
    if not pulses or pulses<3:steps.append('At the next check-in, add your mood, energy and stress ratings. That will give the activity numbers some personal context.')
    elif not open_count:steps.append('Notice what made your next session easier or harder and tell Telegram. That explanation can help future reviews.')
    sections=[{'heading':'Wins','paragraphs':[],'items':facts},
        {'heading':'What needs attention','paragraphs':watch[:2],'items':[]},
        {'heading':'Patterns and possible explanations','paragraphs':changes or ['No compatible change or personal causal explanation is established in this snapshot.'],'items':[]},
        {'heading':'Biggest bottleneck','paragraphs':['Incomplete evidence limits explanation; compare similar work opportunities before blaming motivation.' if not numeric(coverage) or coverage<.7 else 'No single causal bottleneck is established. Review the open commitments and your own context with ChatGPT.'],'items':[]},
        {'heading':"Next week’s experiment",'paragraphs':['Proposed, not an accepted quest. Choose one adjustment and define how you will measure it.'],'items':steps[:1]},
        {'heading':'Evidence and gaps','paragraphs':['Based on frozen report revision '+revision_id+'. Missing data is unknown. Increased activity is not automatically better; no diagnoses or causal percentages.'],'items':[]}]
    text=intro+'\n\n'+'\n\n'.join(s['heading']+'\n'+'\n'.join(s['paragraphs']+['• '+x for x in s['items']]) for s in sections)
    return {'intro':intro,'sections':sections,'text':text,'revision_id':revision_id,
        'input_hash':hashlib.sha256(packed.encode()).hexdigest(),'format_version':VERSION,'word_count':len(text.split())}


def coaching_for_revision(revision):
    # Cache key contains immutable input and revision identity. Presentation upgrades
    # never overwrite a published narrative, its numbers or its evidence hash.
    return _brief(json.dumps(revision.content,sort_keys=True,separators=(',',':')),revision.revision_id)
