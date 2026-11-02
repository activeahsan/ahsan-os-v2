import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const require=createRequire(import.meta.url),ts=require('typescript');
function load(file,dependencies={},globals={}){
 const exports={};const source=readFileSync(new URL(file,import.meta.url),'utf8');
 const code=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
 vm.runInNewContext(code,{exports,require:id=>Object.hasOwn(dependencies,id)?dependencies[id]:require(id),Response,Request,Headers,AbortSignal,TextEncoder,TextDecoder,Date,JSON,Error,console,...globals});return exports;
}
const workspace=load('../lib/chatgpt-workspace.ts');
const pilot=load('../lib/chatgpt-pilot.ts',{'./chatgpt-workspace':workspace});
const env={AHSAN_CHATGPT_PILOT_ENABLED:'true',AHSAN_CORE_URL:'https://synthetic-core.invalid',AHSAN_CORE_SERVICE_SECRET:'synthetic',AHSAN_OWNER_EMAIL:'owner@example.invalid'};
let code='preview_expired';
const core=load('../lib/core-server.ts',{
 'cloudflare:workers':{env},'./chatgpt-workspace':workspace,'./repair-contracts':{},'./contracts':{},
 '@/app/chatgpt-auth':{getChatGPTUser:async()=>({email:env.AHSAN_OWNER_EMAIL})}},
 {fetch:async()=>Response.json({detail:{code,stage:'confirm',transaction_state:'rolled_back',message:'PRIVATE_BACKEND_TEXT_MUST_NOT_ESCAPE',extra:'PRIVATE'}},{status:409})});
const route=load('../app/mcp/route.ts',{'cloudflare:workers':{env},'@/lib/core-server':core,'@/lib/chatgpt-pilot':pilot,'@/lib/chatgpt-workspace':workspace});
async function call(){return (await route.POST(new Request('https://synthetic-site.invalid/mcp',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({jsonrpc:'2.0',id:1,method:'tools/call',params:{name:'confirm_workspace_action',arguments:{action_id:'synthetic-action',fingerprint:'a'.repeat(64)}}})}))).json();}
let checks=0;
for(code of ['preview_expired','journal_text_restricted','database_failure','internal_error']){
 const result=await call();assert.equal(result.result.isError,true);assert.equal(result.result.structuredContent.error.code,code);
 assert.equal(result.result.structuredContent.error.transaction_state,'rolled_back');assert.ok(!JSON.stringify(result).includes('PRIVATE'));checks++;
}
code='unknown_private_error';const unknown=await call();assert.equal(unknown.result.isError,true);assert.ok(!unknown.result.structuredContent);checks++;
assert.equal(workspace.safeConnectorFailure({code:'preview_expired',transaction_state:'uncertain'}),null);checks++;
assert.equal(workspace.safeConnectorFailure({code:'outcome_uncertain',transaction_state:'uncertain',stage:'confirm'}).transaction_state,'uncertain');checks++;
assert.ok(workspace.workspaceTools.find(x=>x.name==='read_existing_note').description.includes('confirmed-save:'));checks++;
console.log(JSON.stringify({passed:checks,kind:'Actual Core-proxy/MCP error forwarding with synthetic responses; no model/provider or canonical writes'}));
