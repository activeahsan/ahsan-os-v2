"""Read-only descriptive evidence, not a causal model or autonomous writer."""
from collections import defaultdict
from datetime import date,timedelta
from .dashboard import clock_metadata,metric_records

def evidence_brief(db,s):
    clock=clock_metadata(db,s);end=date.fromisoformat(clock['operational_date']);start=end-timedelta(days=29)
    rows=[r for r in metric_records(db,s,start,end) if r['is_current'] and isinstance(r['value'],(int,float))]
    groups=defaultdict(list)
    for r in rows:groups[(r['name'],r['measurement_source'],r['unit'],r.get('source_partition'))].append(r)
    facts=[]
    for (name,source,unit,partition),items in groups.items():
        if name.startswith(('in_bed_','heart_rate_')):continue
        by_day={r['date']:r for r in sorted(items,key=lambda r:r['received_at'])}
        observed=sorted(by_day.values(),key=lambda r:r['date'])
        if len(observed)<2:continue
        a,b=observed[-2:]
        facts.append({'metric':name,'source':source,'source_label':b.get('source_label') or ('Apple Health · historical exporter' if source=='pulshealth' else source),
            'unit':unit,'observed_days':len(observed),'previous_date':a['date'],'latest_date':b['date'],
            'previous_value':a['value'],'latest_value':b['value'],'difference':b['value']-a['value'],
            'evidence_event_ids':[a['event_id'],b['event_id']]})
    from .accountability import private_rows,body
    reviews=[{'record_id':r.action_id,'report_id':body(r,s)['report_id'],'document_id':r.proposal.get('document_id')}
             for r in private_rows(db,s,'coaching_review')]
    return {'date_from':str(start),'date_to':str(end),'metric_days':len({r['date'] for r in rows}),
        'observations':sorted(facts,key=lambda f:f['latest_date'],reverse=True)[:12],
        'approved_reviews':reviews[:20],
        'notice':'Latest two observed days within each exact source/unit/device series. Differences are not causal explanations or judgments. Missing days remain unknown. Ask ChatGPT to assess context and propose an experiment; approval is required to save it.'}
