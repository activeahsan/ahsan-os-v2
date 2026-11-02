import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const require=createRequire(import.meta.url),ts=require('typescript');const modules=new Map();
function load(file){if(modules.has(file))return modules.get(file);const exports={};const code=ts.transpileModule(readFileSync(new URL('../lib/'+file+'.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;vm.runInNewContext(code,{exports,require:id=>id.startsWith('./')?load(id.slice(2)):id==='@tanstack/react-query'?{useQuery:options=>options}:require(id),Set,Map,Number,Object,Array,JSON,fetch:async()=>({ok:true,json:async()=>({build:'synthetic-build',contract_version:3,features:['events'],private_recall_in_dashboard:false})})});modules.set(file,exports);return exports;}
const widgets=load('widgets'),c=load('contracts');
const empty=widgets.normalizePreferences({...widgets.defaultPreferences,hiddenWidgets:[...widgets.widgetIds]});assert.equal(empty.hiddenWidgets.length,7);
const migration=widgets.normalizePreferences({version:1,hiddenWidgets:['today-pulse','bad','today-pulse'],widgetOrder:{today:['today-commitments','today-commitments','bad']}});assert.equal(migration.hiddenWidgets.join(','),'daily-pulse');assert.equal(migration.widgetOrder.today[0],'commitments');assert.equal(new Set(migration.widgetOrder.today).size,7);
for(const malformed of [null,{},'x',{widgetOrder:null},{hiddenWidgets:4},{theme:'broken',revision:-1}])assert.equal(widgets.normalizePreferences(malformed).version,2);
assert.equal(c.viewSchemas.today.safeParse({metrics:[]}).success,false);
const pulse={source_event_id:'qa-id',occurred_at:'2026-10-08T01:00:00.000Z',source_timezone:'Asia/Karachi',mood:0,energy:null,stress:null,timing:'prework'};assert.equal(c.pulseInput.safeParse(pulse).success,true);assert.equal(c.pulseInput.safeParse({...pulse,mood:null}).success,false);assert.equal(c.pulseInput.safeParse({...pulse,mood:11}).success,false);assert.equal(c.pulseInput.safeParse({...pulse,secret:'bad'}).success,false);
assert.equal(c.commandInput.safeParse({command:'delete all events',source_event_id:'qa'}).success,false);assert.equal(c.commandInput.safeParse({command:'/retry projections',source_event_id:'qa'}).success,true);
const a={eligible_days:56,training_days:42,holdout_days:14,coverage:.9,validation:{percentages_unlocked:true,predictive_lift:.2,sign_stability:{sleep:.9}}};assert.equal(c.percentagesAllowed(a),false);assert.equal(c.percentagesAllowed({...a,validation:{...a.validation,complete_calibration_gates:true}}),true);assert.equal(c.percentagesAllowed({...a,eligible_days:20}),false);
const report={revision_id:'qa-revision',revision_number:1,revision_type:'quantitative',change_summary:'Synthetic fixture',local_context_status:'missing',model_version:'v2',scoring_version:'v1',published_at:null,content:{period:{},summary:{},metrics:{},context:{abstract_labels:{},daily_load:[],local_context_status:'missing'},coverage:{events:0,daily_pulse:0,warning:null},snapshot_warnings:[{category:'commitment_history_unavailable',record_id:'qa-record'}],commitments:[],calendar:[],regimes:[]}};
assert.equal(c.revisionSchema.parse(report).content.snapshot_warnings.length,1);
assert.equal(c.revisionSchema.safeParse({...report,content:{...report.content,snapshot_warnings:[{category:'raw_private_narrative',record_id:'qa-record'}]}}).success,false);
const legacy={...report,content:{...report.content}};for(const key of ['snapshot_warnings','commitments','calendar','regimes'])delete legacy.content[key];assert.equal(c.revisionSchema.safeParse(legacy).success,true);
const client=load('client'),{z}=require('zod');
const narrow=client.useRead('/api/capabilities',z.object({features:z.array(z.string())}));
const raw=await narrow.queryFn({signal:undefined});
assert.equal(narrow.select(raw).build,undefined);
const full=client.useRead('/api/capabilities',z.object({build:z.string(),contract_version:z.number(),features:z.array(z.string()),private_recall_in_dashboard:z.literal(false)}));
assert.equal(full.select(raw).build,'synthetic-build');
assert.equal(full.select(raw).contract_version,3);
assert.throws(()=>full.select({features:[]}));
// Render the real KPI component with synthetic data: provenance stays accessible,
// but the technical record ID must be inside a closed native disclosure.
const React=require('react'),{renderToStaticMarkup}=require('react-dom/server');
const source=ts.createSourceFile('widgets.tsx',readFileSync(new URL('../components/command-center/widgets.tsx',import.meta.url),'utf8'),ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
const kpis=source.statements.find(s=>ts.isFunctionDeclaration(s)&&s.name?.text==='Kpis');
const sleepText=source.statements.find(s=>ts.isFunctionDeclaration(s)&&s.name?.text==='sleepText');
assert.ok(kpis);
const output={};
vm.runInNewContext(ts.transpileModule(sleepText.getText(source)+'\n'+kpis.getText(source),{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022}}).outputText,{
 exports:output,require,Footprints:()=>null,Moon:()=>null,Activity:()=>null,Battery:()=>null,
 formatNumber:v=>v==null?'Unknown':String(v),formatTime:v=>v,label:v=>v,
 EvidenceIds:({ids,title})=>React.createElement('div',{className:'cc-evidence'},title,React.createElement('button',null,ids[0]))
});
const recordId='synthetic-record-id',markup=renderToStaticMarkup(React.createElement(output.Kpis,{data:{metrics:[{name:'steps',value:272,source:'synthetic',event_id:recordId}],context_load:{score:null,coverage:0,components:{}}}}));
const stepCard=markup.split('</article>')[0];
assert.match(stepCard,/<details><summary>View step record<\/summary>[\s\S]*synthetic-record-id[\s\S]*<\/details>/);
assert.doesNotMatch(stepCard,/<details[^>]*\bopen\b/);
assert.equal(stepCard.replace(/<details>[\s\S]*?<\/details>/g,'').includes(recordId),false);
console.log('PASS: step record provenance is collapsed by default, with the reference retained on demand.');
const energyCard=markup.split('<article class="cc-kpi rose">')[1].split('</article>')[0];
assert.match(energyCard,/Not rated today/);
assert.doesNotMatch(energyCard,/Unknown/);
assert.match(energyCard,/your own rating, not a band reading/);
const zeroEnergy=renderToStaticMarkup(React.createElement(output.Kpis,{data:{metrics:[],daily_pulse:{energy:0},context_load:{score:null,coverage:0,components:{}}}}));
const zeroEnergyCard=zeroEnergy.split('<article class="cc-kpi rose">')[1].split('</article>')[0];
assert.match(zeroEnergyCard,/<strong>0<small>\/10<\/small><\/strong>/);
assert.doesNotMatch(zeroEnergyCard,/Not rated today/);
console.log('PASS: unrated energy is distinguished from a real zero, without inventing device ratings.');
const personal=load('personal-contracts'),locationModule=load('prayer-location');
assert.deepEqual({...locationModule.coarsePrayerLocation(24.864561,67.065432)},{latitude:24.86,longitude:67.07});
assert.throws(()=>locationModule.coarsePrayerLocation(Infinity,0));
assert.throws(()=>locationModule.coarsePrayerLocation(0,181));
await assert.rejects(locationModule.locateForPrayer(),/Enter your city/);
const locationCode=readFileSync(new URL('../lib/prayer-location.ts',import.meta.url),'utf8');
let requested=0,optionsUsed;const permittedLocation={};
vm.runInNewContext(ts.transpileModule(locationCode,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,{exports:permittedLocation,
 navigator:{geolocation:{getCurrentPosition:(success,error,options)=>{requested++;optionsUsed=options;success({coords:{latitude:24.864561,longitude:67.065432}});}}}});
assert.equal(requested,0,'Importing the module must not ask for location.');
assert.deepEqual({...await permittedLocation.locateForPrayer()},{latitude:24.86,longitude:67.07});
assert.equal(requested,1);assert.equal(optionsUsed.enableHighAccuracy,false);assert.equal(optionsUsed.maximumAge,0);assert.equal(optionsUsed.timeout,12000);
const deniedLocation={};vm.runInNewContext(ts.transpileModule(locationCode,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,{exports:deniedLocation,navigator:{geolocation:{getCurrentPosition:(success,error)=>error({code:1})}}});
await assert.rejects(deniedLocation.locateForPrayer(),/permission was declined/);
assert.equal(personal.approximatePrayerLocation.safeParse({latitude:true,longitude:0}).success,false);
const prayerSource=readFileSync(new URL('../components/command-center/prayers.tsx',import.meta.url),'utf8');
assert.match(prayerSource,/<PrayerForm current=\{query.data.preferences\}/);
assert.match(prayerSource,/fieldset disabled=\{busy\|\|locating\}/);
assert.doesNotMatch(locationCode,/\.watchPosition\(/);
console.log('PASS: prayer location is one-shot, coarsened before transport, permission-denial safe, and reachable from Today.');
const commitments=source.statements.find(s=>ts.isFunctionDeclaration(s)&&s.name?.text==='Commitments');
const commitmentOutput={};
vm.runInNewContext(ts.transpileModule(commitments.getText(source),{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022}}).outputText,{
 exports:commitmentOutput,require,CalendarDays:()=>null,ExternalLink:()=>null,
 label:v=>v,formatTime:v=>v,Status:({value})=>React.createElement('span',null,value),EvidenceIds:()=>null,
 Empty:({children})=>React.createElement('p',null,children),
 ActionButton:({operation,commitment})=>React.createElement('button',{'data-operation':operation,'data-target':commitment.id},'Mark done'),
 RemoveCommitmentButton:({commitment})=>React.createElement('button',{'data-operation':'commitment_remove','data-target':commitment.id},'Remove')
});
const commitmentMarkup=renderToStaticMarkup(React.createElement(commitmentOutput.Commitments,{data:{timezone:'Asia/Karachi',commitments:[
 {id:'confirmed',title:'Visit family',pillar:'personal',status:'confirmed'},
 {id:'proposal',title:'Unapproved idea',pillar:'personal',status:'proposed'}
]}}));
assert.match(commitmentMarkup,/data-operation="commitment_complete" data-target="confirmed"/);
assert.match(commitmentMarkup,/<details><summary>Unresolved proposals \(1\)<\/summary>[\s\S]*data-target="proposal"/);
assert.doesNotMatch(commitmentMarkup,/<details[^>]*\bopen\b/);
assert.match(commitmentMarkup,/Not scheduled/);
assert.match(commitmentMarkup,/data-operation="commitment_remove" data-target="confirmed"/);
assert.match(commitmentMarkup,/data-operation="commitment_remove" data-target="proposal"/);
assert.equal(c.typedActionInput.safeParse({operation:'commitment_remove',parameters:{commitment_id:'synthetic',revision:1},confirmed:true,source_event_id:'synthetic-removal'}).success,true);
const permissions=load('assistant-permissions');
assert.equal(permissions.permissionsInput.safeParse({permissions:{},expected_version:1}).success,false);
assert.equal(c.pulseInput.safeParse({source_event_id:'clear',occurred_at:new Date().toISOString(),source_timezone:'Asia/Karachi',mood:null,energy:null,stress:null,fields:['mood'],expected_revision:1,timing:'momentary'}).success,true);
console.log('PASS: Today shares Mark done, proposals stay collapsed, and pulse clears/permission contracts are explicit.');
const viewSource=ts.createSourceFile('views.tsx',readFileSync(new URL('../components/command-center/views.tsx',import.meta.url),'utf8'),ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
const pillars=viewSource.statements.find(s=>ts.isFunctionDeclaration(s)&&s.name?.text==='Pillars'),pillarOutput={};
vm.runInNewContext(ts.transpileModule(pillars.getText(viewSource)+'\nexport {Pillars};',{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022}}).outputText,{
 exports:pillarOutput,require,label:v=>v,formatNumber:v=>String(v),
 Panel:({title,children,className})=>React.createElement('section',{className},React.createElement('h2',null,title),children),
 Empty:({children})=>React.createElement('div',{className:'cc-empty'},children),
 HealthCapabilities:()=>React.createElement('div',null,'Synthetic health source details'),
 ActionButton:()=>React.createElement('button',null,'Log activity')
});
const pillarMarkup=renderToStaticMarkup(React.createElement(pillarOutput.Pillars,{timezone:'Asia/Karachi',data:{active_pillars:['business','health','learning'],window_days:30,coverage_days:2,event_counts:{business:0,health:2},metrics:[
 {pillar:'health',name:'heart_rate_average',value:80,source:'synthetic',unit:'bpm',date:'2026-10-13'},
 {pillar:'health',name:'heart_rate_average',value:86,source:'synthetic',unit:'bpm',date:'2026-10-14'},
 {pillar:'health',name:'steps',value:0,source:'synthetic',unit:'count',date:'2026-10-14'}
]}}));
assert.match(pillarMarkup,/cc-card-grid cc-pillar-grid/);
assert.match(pillarMarkup,/Health &amp; Body measurements \(2\)/);
assert.match(pillarMarkup,/<dd>83<small>Observed average/);
assert.match(pillarMarkup,/<dd>0<small>Observed average/);
assert.doesNotMatch(pillarMarkup,/<details[^>]*\bopen\b/);
const compactPillars=pillarMarkup.replace(/<details\b[\s\S]*?<\/details>/g,'');
assert.ok(!compactPillars.includes('heart_rate_average')&&!compactPillars.includes('Synthetic health source details'));
assert.match(compactPillars,/No measurements recorded in the past 30 days/);
assert.equal((pillarMarkup.match(/Log activity/g)||[]).length,3);
console.log('PASS: pillar details collapsed, health averages/zero values preserved, empty cards and logging retained.');
const calendar=viewSource.statements.find(s=>ts.isFunctionDeclaration(s)&&s.name?.text==='Calendar'),calendarOutput={};
vm.runInNewContext(ts.transpileModule(calendar.getText(viewSource)+'\nexport {Calendar};',{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022}}).outputText,{
 exports:calendarOutput,require,viewSchemas:c.viewSchemas,useRead:()=>({data:{telegram_url:'https://web.telegram.org/'}}),formatTime:v=>v??'Not scheduled',
 Panel:({title,children})=>React.createElement('section',null,React.createElement('h2',null,title),children),
 Empty:({children})=>React.createElement('p',null,children),EvidenceIds:()=>null,Status:({value})=>React.createElement('span',null,value),
 ActionButton:({operation,commitment})=>React.createElement('button',{'data-operation':operation,'data-target':commitment?.id},operation),
 RemoveCommitmentButton:()=>React.createElement('button',null,'Remove'),RemovedCommitments:()=>null
});
const mixedCommitments=Object.freeze([
 {id:'done-first',title:'Done first',status:'completed'},
 {id:'active-first',title:'Active first',status:'confirmed'},
 {id:'cancelled',title:'Cancelled',status:'cancelled'},
 {id:'proposal',title:'Proposal',status:'proposed'},
 {id:'done-last',title:'Done last',status:'completed'},
 {id:'overdue',title:'Overdue active',status:'confirmed',overdue:true}
].map(Object.freeze));
const beforeOrder=mixedCommitments.map(c=>c.id).join(',');
const calendarMarkup=renderToStaticMarkup(React.createElement(calendarOutput.Calendar,{timezone:'Asia/Karachi',data:{commitments:mixedCommitments}}));
const displayedTitles=[...calendarMarkup.matchAll(/<article><div><strong>([^<]+)<\/strong>/g)].map(m=>m[1]);
assert.deepEqual(displayedTitles,['Active first','Proposal','Overdue active','Done first','Cancelled','Done last']);
assert.equal(mixedCommitments.map(c=>c.id).join(','),beforeOrder,'Rendering must not reorder shared query data.');
assert.match(calendarMarkup,/data-operation="commitment_complete" data-target="active-first"/);
assert.doesNotMatch(calendarMarkup,/data-operation="commitment_complete" data-target="done-first"/);
const emptyCalendar=renderToStaticMarkup(React.createElement(calendarOutput.Calendar,{timezone:'Asia/Karachi',data:{commitments:[]}}));
assert.match(emptyCalendar,/No commitments recorded/);
console.log('PASS: Calendar keeps open commitments above completed/cancelled items, preserves within-group order and cached data.');
const reviewOutput={};
vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../components/command-center/review-body.tsx',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022}}).outputText,{exports:reviewOutput,require});
const brief={intro:'Ahsan, you marked one commitment done.',sections:[
 {heading:'What stood out',paragraphs:[],items:['You logged 4 lecture parts.']},
 {heading:'What needs attention',paragraphs:['Ratings cover two days.'],items:[]},
 {heading:'Try next',paragraphs:[],items:['Choose one study session.']}],text:'Synthetic brief',revision_id:'qa-revision',input_hash:'synthetic-hash',format_version:'concise-coaching-v1',word_count:30};
assert.equal(c.revisionSchema.safeParse({...report,coaching_review:brief}).success,true);
const briefMarkup=renderToStaticMarkup(React.createElement(reviewOutput.ReviewBody,{revision:{...report,coaching_review:brief,narrative:{text:'Original lengthy published text'}}}));
assert.match(briefMarkup,/<h3>What stood out<\/h3>/);
assert.match(briefMarkup,/<h3>What needs attention<\/h3>/);
assert.match(briefMarkup,/<h3>Try next<\/h3><ol>/);
assert.match(briefMarkup,/<details class="cc-original-review"><summary>Original published review<\/summary>/);
assert.doesNotMatch(briefMarkup,/<details[^>]*\bopen\b/);
assert.equal(briefMarkup.replace(/<details[\s\S]*?<\/details>/g,'').includes('Original lengthy published text'),false);
const escapedMarkup=renderToStaticMarkup(React.createElement(reviewOutput.ReviewBody,{revision:{...report,coaching_review:{...brief,intro:'<script>untrusted</script>'}}}));
assert.ok(!escapedMarkup.includes('<script>untrusted</script>'));
const fallbackMarkup=renderToStaticMarkup(React.createElement(reviewOutput.ReviewBody,{revision:{...report,narrative:{text:'Original revision still readable'}}}));
assert.match(fallbackMarkup,/Original revision still readable/);
console.log('PASS: concise review uses semantic headings and lists, preserves collapsed originals and safely supports legacy revisions.');
console.log('PASS: preferences migration/empty layouts, malformed data, null/zero ratings, strict mutations, calibration locks, report snapshot compatibility, shared raw query cache.');
