import type {Trends} from './contracts';
type Row=Trends['series'][number];
const compatible=new Set(['steps','active_energy','resting_energy','walking_running_distance','flights_climbed']);
export function seriesIdentity(p:Row){
 const source=p.measurement_source??p.source;
 // Only equivalent Apple Health daily quantities share a display line. Never
 // sum overlapping exporters, merge sleep devices, or rewrite original sources.
 const joined=compatible.has(p.name)&&['apple_health','pulshealth'].includes(source);
 return {name:p.name,source:joined?'apple_health_daily':source,unit:p.unit,
  partition:joined?null:p.source_partition??null,
  sourceLabel:joined?'Apple Health · current + historical':p.source_label??(source==='pulshealth'?'Apple Health · historical exporter':source),joined};
}
export function trendOptions(data:Trends){
 const options=new Map<string,ReturnType<typeof seriesIdentity>&{key:string;latest:string}>();
 for(const p of data.series){if(p.is_current===false||typeof p.value!=='number')continue;
  const identity=seriesIdentity(p),key=JSON.stringify([identity.name,identity.source,identity.unit,identity.partition]);
  options.set(key,{...identity,key,latest:[p.date,options.get(key)?.latest??''].sort().at(-1)!});
 }
 return [...options.values()].sort((a,b)=>b.latest.localeCompare(a.latest)||a.name.localeCompare(b.name)||a.key.localeCompare(b.key));
}
export function trendPoints(data:Trends,key:string){
 const latest=new Map<string,Row>();
 for(const p of data.series){const s=seriesIdentity(p);
  if(p.is_current===false||typeof p.value!=='number'||JSON.stringify([s.name,s.source,s.unit,s.partition])!==key)continue;
  const previous=latest.get(p.date);
  const priority=(r:Row)=>(r.measurement_source??r.source)==='apple_health'?1:0;
  if(!previous||priority(p)>priority(previous)||(priority(p)===priority(previous)&&(p.received_at??p.observed_at??'')>(previous.received_at??previous.observed_at??'')))latest.set(p.date,p);
 }
 const end=data.operational_date??data.series.at(-1)?.date;if(!end)return [];
 return Array.from({length:data.window_days??30},(_,i)=>{const date=new Date(end+'T12:00:00Z');date.setUTCDate(date.getUTCDate()-((data.window_days??30)-1-i));const d=date.toISOString().slice(0,10),row=latest.get(d);return {date:d,value:typeof row?.value==='number'?row.value:null};});
}
export function hunterProgress(xp:number){
 const level=1+Math.floor(Math.max(0,xp)/100);
 const tiers=[{rank:'E',level:1},{rank:'D',level:10},{rank:'C',level:25},{rank:'B',level:50},{rank:'A',level:75},{rank:'S',level:100}];
 const index=tiers.findLastIndex(t=>level>=t.level);
 return {level,rank:tiers[index].rank,nextRank:tiers[index+1]??null,levelXp:Math.max(0,xp)%100};
}
