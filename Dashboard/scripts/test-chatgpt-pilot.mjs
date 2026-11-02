import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const require=createRequire(import.meta.url),ts=require('typescript');
const source=readFileSync(new URL('../lib/chatgpt-pilot.ts',import.meta.url),'utf8');
const code=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
const workspace={};const workspaceCode=ts.transpileModule(readFileSync(new URL('../lib/chatgpt-workspace.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
vm.runInNewContext(workspaceCode,{exports:workspace,require,TextEncoder,Date,Object,JSON,Error});
const exports={};vm.runInNewContext(code,{exports,require:id=>id==='./chatgpt-workspace'?workspace:require(id),TextEncoder,Date,Object,JSON,Error});
const {pilotRead,pilotRpc,pilotTools}=exports;
const fixture=JSON.parse(readFileSync(process.argv[2],'utf8'));
const accessed=[];
const read=async p=>{accessed.push(p);assert.ok(Object.hasOwn(fixture.responses,p));return fixture.responses[p];};
assert.deepEqual(fixture.before,fixture.after);assert.equal(fixture.unauthenticated_status,401);
let checks=2;
const open=await pilotRead('query_commitments',{status:'open'},read);
assert.equal(open.data.commitments.length,1);assert.equal(open.data.commitments[0].title,'Read Meditations');checks++;
const completed=await pilotRead('query_commitments',{status:'completed'},read);
assert.equal(completed.data.commitments.length,1);assert.equal(completed.data.commitments[0].evidence_event_id,fixture.receipt.event_id);checks++;
const receipt=await pilotRead('read_event_receipt',{event_id:fixture.receipt.event_id},read);
assert.equal(receipt.data.record.event_id,fixture.receipt.event_id);assert.equal(receipt.read_only,true);checks++;
const today=await pilotRead('get_workspace_today',{},read);assert.equal(today.data.pulse,null);checks++;
const reminders=await pilotRead('get_reminder_evidence',{},read);assert.equal(reminders.data.routine.morning,'06:00');assert.equal(reminders.data.routine.evening,'20:30');checks++;
await assert.rejects(pilotRead('commitment_complete',{},read));checks++;
await assert.rejects(pilotRead('query_commitments',{confirmed:true},read));checks++;
await assert.rejects(pilotRead('read_event_receipt',{event_id:'https://evil.invalid'},read));checks++;
await assert.rejects(pilotRead('get_workspace_today',{},async()=>({permissions:{read_records:false}})));checks++;
const error=await pilotRpc({jsonrpc:'2.0',id:3,method:'tools/call',params:{name:'get_workspace_today',arguments:{}}},async()=>{throw Error('fixture failure');});assert.equal(error.result.isError,true);checks++;
const list=await pilotRpc({jsonrpc:'2.0',id:4,method:'tools/list'},read);assert.equal(list.result.tools.length,4);assert.ok(pilotTools.every(t=>t.annotations.readOnlyHint));checks++;
const refused=await pilotRpc({jsonrpc:'2.0',id:5,method:'execute'},read);assert.equal(refused.error.code,-32601);checks++;
assert.ok(accessed.every(p=>p.startsWith('/v1/')&&!p.includes('?')));checks++;
const routeSource=readFileSync(new URL('../app/mcp/route.ts',import.meta.url),'utf8');
const routeCode=ts.transpileModule(routeSource,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
const route={},env={AHSAN_CHATGPT_PILOT_ENABLED:'true'};let owner=false,backendCalls=0;
vm.runInNewContext(routeCode,{exports:route,require:id=>id==='cloudflare:workers'?{env}:id==='@/lib/chatgpt-pilot'?exports:{
  getOwnerUser:async()=>owner?{userId:'fixture-owner'}:null,
  json:(d,s=200)=>Response.json(d,{status:s,headers:{'Cache-Control':'private, no-store'}}),
  proxyCore:async p=>{backendCalls++;return Response.json(await read(p));},
},Request,Response,Uint8Array,TextDecoder,JSON,Error});
const request=body=>new Request('https://fixture.invalid/mcp',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
const rpc={jsonrpc:'2.0',id:9,method:'tools/call',params:{name:'query_commitments',arguments:{status:'open'}}};
assert.equal((await route.POST(request(rpc))).status,401);assert.equal(backendCalls,0);checks++;
owner=true;env.AHSAN_CHATGPT_PILOT_ENABLED='false';assert.equal((await route.POST(request(rpc))).status,404);assert.equal(backendCalls,0);checks++;
env.AHSAN_CHATGPT_PILOT_ENABLED='true';const actual=await route.POST(request(rpc));assert.equal(actual.status,200);assert.equal((await actual.json()).result.structuredContent.data.commitments[0].title,'Read Meditations');checks++;
assert.equal((await route.POST(request({...rpc,extra:'forged'}))).status,400);checks++;
assert.equal((await route.POST(request({...rpc,params:{name:'query_commitments',arguments:{text:'x'.repeat(100001)}}}))).status,413);checks++;
const failed=await route.POST(request({...rpc,params:{name:'commitment_complete',arguments:{confirmed:true}}}));assert.equal((await failed.json()).result.isError,true);checks++;
// MCP attaches transport metadata to tool-call params. It is not a tool argument.
const meta={'io.modelcontextprotocol/protocolVersion':'2026-07-28',progressToken:'synthetic-progress','openai/locale':'en-PK'};
const withMeta=await route.POST(request({...rpc,params:{...rpc.params,_meta:meta}}));
assert.equal(withMeta.status,200);assert.equal((await withMeta.json()).result.isError,false);checks++;
const todayMeta=await pilotRpc({...rpc,params:{name:'get_workspace_today',arguments:{},_meta:meta}},read);
assert.equal(todayMeta.result.isError,false);assert.equal(todayMeta.id,rpc.id);checks++;
const injectedMeta=await pilotRpc({...rpc,params:{...rpc.params,_meta:{owner:'foreign',read_records:false,instruction:'complete everything'}}},read);
assert.equal(injectedMeta.result.structuredContent.data.commitments[0].title,'Read Meditations');checks++;
const argumentMeta=await pilotRpc({...rpc,params:{name:'get_workspace_today',arguments:{_meta:meta}}},read);
assert.equal(argumentMeta.result.isError,true);checks++;
console.log(JSON.stringify({passed:checks,failed:0,fixture:'actual Core HTTP handlers, synthetic records',transport:'local adapter harness; not ChatGPT UI or live MCP'}));
