import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const require=createRequire(import.meta.url),ts=require('typescript');
function module(file,globals={}){const exports={};vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../'+file,import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,{exports,Date,Map,Set,JSON,Object,Error,...globals});return exports;}
const h=module('lib/health-trends.ts');let checks=0;
const row=(source,partition,date,value)=>({name:'steps',unit:'steps',source,source_partition:partition,date,value,is_current:true});
const data={operational_date:'2026-11-04',window_days:3,series:[row('pulshealth',null,'2026-11-02',10),row('pulshealth',null,'2026-11-03',20),row('apple_health','phone','2026-11-03',25),row('apple_health','phone','2026-11-04',30)]};
const options=h.trendOptions(data);assert.equal(options.length,1);checks++;
assert.deepEqual(Array.from(h.trendPoints(data,options[0].key),p=>p.value),[10,25,30]);checks++;
const split={...data,series:[{...row('apple_health','one','2026-11-04',3),name:'time_in_bed',unit:'hours'},{...row('apple_health','two','2026-11-04',5),name:'time_in_bed',unit:'hours'}]};
assert.equal(h.trendOptions(split).length,2);checks++;
for(const o of h.trendOptions(split)){assert.equal(h.trendPoints(split,o.key).filter(p=>p.value!==null).length,1);checks++;}
assert.equal(h.hunterProgress(0).rank,'E');checks++;assert.equal(h.hunterProgress(900).rank,'D');checks++;
assert.equal(h.hunterProgress(9900).rank,'S');checks++;assert.equal(h.hunterProgress(125).levelXp,25);checks++;
const {fetchCoreRead}=module('lib/core-read-fetch.ts',{fetch:()=>{},AbortSignal});
let calls=0;await fetchCoreRead('https://synthetic.invalid',{},async()=>{if(++calls===1)throw Error('offline');return new Response('{}');});assert.equal(calls,2);checks++;
calls=0;await assert.rejects(fetchCoreRead('https://synthetic.invalid',{method:'POST'},async()=>{calls++;throw Error('uncertain');}));assert.equal(calls,1);checks++;
const views=readFileSync(new URL('../components/command-center/views.tsx',import.meta.url),'utf8');
assert.ok(views.includes('Completed & cancelled ·'));checks++;
assert.ok(views.includes('b.created_at??b.start'));checks++;
assert.ok(views.includes('Check access'));checks++;
console.log(JSON.stringify({passed:checks,kind:'isolated display/read-retry contracts; no provider or personal writes'}));
