'use client';
import {z} from 'zod';
import {comparisonSchema} from '@/lib/personal-contracts';
import {formatNumber,label} from '@/lib/client';
export function ReportComparison({comparison}:{comparison?:z.infer<typeof comparisonSchema>}){
 if(!comparison)return null;
 return <details><summary>Changes since the previous compatible period</summary>
  {comparison.rows.length?<><p>{comparison.previous_start} — {comparison.previous_end}. Direction is descriptive, not a health or performance grade. Different coverage can change totals.</p>
   <div className="cc-table-wrap"><table><caption>Frozen comparison, with observed-day coverage</caption><thead><tr><th>Measurement</th><th>Previous</th><th>Current</th><th>Change</th><th>Coverage</th></tr></thead><tbody>{comparison.rows.map(row=><tr key={row.key}><th scope="row">{label(row.metric)}<small> {row.unit} · {row.aggregation}</small></th><td>{formatNumber(row.previous)}</td><td>{formatNumber(row.current)}{row.current>=0&&row.previous>=0&&<div aria-hidden="true" style={{minWidth:70}}><div style={{width:(Math.max(0,row.previous)/Math.max(row.current,row.previous,1)*100)+'%',height:5,background:'var(--cc-muted)',marginBottom:3}}/><div style={{width:(Math.max(0,row.current)/Math.max(row.current,row.previous,1)*100)+'%',height:5,background:'var(--cc-accent)'}}/></div>}</td><td>{row.change>0?'+':''}{formatNumber(row.change)} · {label(row.direction)}<br/>{row.percent_change===null?row.percent_note:formatNumber(row.percent_change)+'%'}{row.current_per_observed_day!==null&&<small><br/>Per observed day: {formatNumber(row.previous_per_observed_day)} → {formatNumber(row.current_per_observed_day)}</small>}</td><td>{row.previous_observed_days} → {row.current_observed_days} observed days</td></tr>)}</tbody></table></div>
   {comparison.previous_report_id&&<a className="cc-link" href={'?view=coach&report='+encodeURIComponent(comparison.previous_report_id)}>Read the previous frozen report</a>}
  </>:<p>Comparison unavailable: {label(comparison.reason??'insufficient comparable data')}. Missing data is not a decline.</p>}
 </details>;
}
