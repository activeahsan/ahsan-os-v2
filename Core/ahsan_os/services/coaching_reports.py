"""Idempotent notebook mirror of an already-published immutable revision."""
from .report_coaching import coaching_for_revision
from .vault_processing import materialize


def mirror_report(session, settings, report, revision):
    if report.user_id != settings.user_id or not report.published_at or revision.report_id != report.report_id:
        raise ValueError('Only an owned published report can be mirrored')
    review = coaching_for_revision(revision)
    title = report.period_type.replace('_',' ').title()+' · '+str(report.period_start)+' — '+str(report.period_end)
    text = '# '+title+'\n\nRevision: '+revision.revision_id+'\nInput hash: '+revision.input_hash+'\n\n'+review['intro']
    for section in review['sections']:
        text += '\n\n## '+section['heading']+'\n\n'+'\n\n'.join(section['paragraphs'])
        text += '\n'+'\n'.join('- '+item for item in section['items'])
    text += '\n\nOpen your existing ChatGPT conversation to investigate the evidence. Save approved analysis or your reflections separately; this snapshot is read-only.\n'
    path = '06 Reviews/Published/'+report.period_type+'/'+str(report.period_start)+'--'+str(report.period_end)+'/revision-'+str(revision.revision_number)+'.md'
    return materialize(session,settings,'published-report:'+revision.revision_id,[(path,'report-'+revision.revision_id,text)])
