export const widgetRegistry=[
  {id:'metric-kpis',label:'Daily signals',size:'full',height:285},
  {id:'daily-pulse',label:'Daily pulse',size:'wide',height:460},
  {id:'daily-xp',label:'Daily XP',size:'compact',height:460},
  {id:'trends',label:'Execution & health trends',size:'wide',height:460},
  {id:'weekly-rhythm',label:'Weekly rhythm',size:'compact',height:420},
  {id:'commitments',label:'Active commitments',size:'wide',height:400},
  {id:'lifetime-xp',label:'Lifetime XP',size:'compact',height:350},
] as const;
export type WidgetId=typeof widgetRegistry[number]['id'];
export const widgetIds=widgetRegistry.map(w=>w.id);
export type Preferences={version:2;theme:'dark'|'light';timeFormat:'12h'|'24h';hiddenWidgets:WidgetId[];widgetOrder:Record<string,WidgetId[]>;revision:number};
export const defaultPreferences:Preferences={version:2,theme:'dark',timeFormat:'12h',hiddenWidgets:[],widgetOrder:{today:[...widgetIds]},revision:0};
export function normalizePreferences(value:unknown):Preferences{
  if(!value||typeof value!=='object')return {...defaultPreferences};
  const candidate=value as Partial<Preferences>;
  const valid=(v:unknown):v is WidgetId=>typeof v==='string'&&(widgetIds as string[]).includes(v);
  const aliases:Record<string,WidgetId>={'today-pulse':'daily-pulse','today-commitments':'commitments','trend-chart':'trends'};
  const migrate=(v:unknown)=>typeof v==='string'?(aliases[v]??v):v;
  const hidden=Array.isArray(candidate.hiddenWidgets)?[...new Set(candidate.hiddenWidgets.map(migrate).filter(valid))]:[];
  const raw=candidate.widgetOrder?.today;
  const order=Array.isArray(raw)?[...new Set(raw.map(migrate).filter(valid))]:[];
  return {version:2,theme:candidate.theme==='light'?'light':'dark',timeFormat:candidate.timeFormat==='24h'?'24h':'12h',hiddenWidgets:hidden,
    widgetOrder:{today:[...order,...widgetIds.filter(id=>!order.includes(id))]},
    revision:Number.isSafeInteger(candidate.revision)&&Number(candidate.revision)>=0?Number(candidate.revision):0};
}
