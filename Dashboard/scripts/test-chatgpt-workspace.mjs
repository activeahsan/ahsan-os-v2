import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const require=createRequire(import.meta.url),ts=require('typescript');
const exports={};
vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../lib/chatgpt-workspace.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,{exports,require,Date,Object,JSON,Error});
let checks=0;
for(const phrase of ['Discord is the default proactive channel','coaching_context','preview_coaching_review_save','preview_quest_change','named device acknowledgement','no standing authorization exists']){
  assert.ok(exports.workspaceInstructions.includes(phrase));checks++;
}
for(const stale of ['Telegram only pushes','Core runs cloud reminders independently']){
  assert.ok(!exports.workspaceInstructions.includes(stale));checks++;
}
for(const name of ['coaching_context','quests']){
  assert.ok(exports.workspaceTools.find(t=>t.name===name)?.annotations.readOnlyHint);checks++;
}
for(const name of ['coaching_review_save','quest_change']){
  assert.ok(exports.workspaceTools.find(t=>t.name==='preview_'+name)?.inputSchema.properties.parameters);checks++;
}
const domainTool=exports.workspaceTools.find(t=>t.name==='digital_domain_audit');
assert.ok(domainTool?.annotations.readOnlyHint);checks++;
assert.deepEqual(Array.from(domainTool.inputSchema.required),['date_from','date_to']);checks++;
assert.equal(domainTool.inputSchema.properties.limit.maximum,200);checks++;
for(const name of ['checkin_context','notification_status','finance_questions']){
  assert.ok(exports.workspaceTools.find(t=>t.name===name)?.annotations.readOnlyHint);checks++;
}
for(const name of ['checkin_submit','notification_policy','notification_control','finance_question','journal_equivalent']){
  assert.ok(exports.workspaceTools.find(t=>t.name==='preview_'+name)?.inputSchema.properties.parameters);checks++;
}
assert.ok(exports.workspaceTools.find(t=>t.name==='preview_journal_summary'));checks++;
assert.ok(exports.workspaceTools.find(t=>t.name==='preview_log').inputSchema.properties.parameters.properties.occurred_on);checks++;
assert.equal(new Set(exports.workspaceTools.map(t=>t.name)).size,exports.workspaceTools.length);checks++;
const calls=[];const call=async(op,payload)=>{calls.push({op,payload});return {state:op==='preview'?'proposed':'completed',synthetic:true};};
for(const name of ['coaching_context','quests']){
 await exports.workspaceCall(name,{date_from:'2026-10-20',date_to:'2026-10-22'},call);
 assert.equal(calls.at(-1).op,'read');assert.equal(calls.at(-1).payload.name,name);checks++;
}
for(const name of ['coaching_review_save','quest_change']){
 await exports.workspaceCall('preview_'+name,{request_id:'synthetic-coaching',parameters:{}},call);
 assert.equal(calls.at(-1).op,'preview');assert.equal(calls.at(-1).payload.items[0].operation,name);checks++;
}
await exports.workspaceCall('digital_domain_audit',{date_from:'2026-10-20',date_to:'2026-10-22',limit:2,cursor:'opaque'},call);
assert.equal(calls.at(-1).op,'read');assert.equal(calls.at(-1).payload.name,'digital_domain_audit');assert.equal(calls.at(-1).payload.arguments.cursor,'opaque');checks++;
for(const operation of ['commitment_create','commitment_complete','commitment_remove','commitment_reschedule','obsidian_save','canonical_correction','journal_save','journal_edit','dated_context','note_edit','learning_book','learning_session','learning_review','screen_time','attachment_reserve','prayer_record','prayer_preferences','prayer_snooze','routine_update']){
  const result=await exports.workspaceCall('preview_'+operation,{request_id:'synthetic-stable-id',parameters:{synthetic:'validated by Core'}},call);
  assert.equal(calls.at(-1).op,'preview');assert.equal(calls.at(-1).payload.items[0].operation,operation);assert.equal(result.data.state,'proposed');checks++;
}
await exports.workspaceCall('confirm_workspace_action',{action_id:'exact-action',fingerprint:'f'.repeat(64)},call);
assert.equal(calls.at(-1).op,'confirm');assert.equal(calls.at(-1).payload.action_id,'exact-action');checks++;
await assert.rejects(exports.workspaceCall('confirm_workspace_action',{action_id:'exact-action',fingerprint:'f'.repeat(64),owner:'forged'},call));checks++;
await exports.workspaceCall('read_conversation_context',{limit:12},call);assert.equal(calls.at(-1).payload.name,'conversation_context');checks++;
await exports.workspaceCall('resolve_commitment_selection',{selection_id:'stored-order',position:2},call);assert.equal(calls.at(-1).payload.name,'resolve_selection');checks++;
await exports.workspaceCall('read_journal',{journal_id:'exact-journal',component:'original'},call);assert.equal(calls.at(-1).payload.name,'journal_read');checks++;
for(const [name,core] of [['personal_records','personal_records'],['read_existing_note','vault_document_read'],['journal_photos','journal_attachments'],['list_journals','journal_list']]){
 await exports.workspaceCall(name,{},call);assert.equal(calls.at(-1).payload.name,core);checks++;
}
await assert.rejects(exports.workspaceCall('run_arbitrary_command',{},call));checks++;
for(const [name,core] of [['workspace_controls','workspace_controls'],['workspace_xp','get_gamification'],['workspace_prayers','prayer_history'],['workspace_prayer_timings','prayer_timings'],['workspace_health_sources','get_health_status'],['workspace_coverage','get_data_coverage']]){
 await exports.workspaceCall(name,{},call);assert.equal(calls.at(-1).payload.name,core);checks++;
}
for(const operation of ['finance_account','finance_transaction','finance_transfer','finance_reverse','finance_reconcile','finance_budget','finance_goal','finance_obligation']){
 await exports.workspaceCall('preview_'+operation,{request_id:'synthetic-finance',parameters:{}},call);assert.equal(calls.at(-1).payload.items[0].operation,operation);checks++;
}
for(const name of ['finance','finance_import_preview']){await exports.workspaceCall(name,{},call);assert.equal(calls.at(-1).payload.name,name);checks++;}
console.log(JSON.stringify({passed:checks,tool_count:exports.workspaceTools.length,kind:'scripted transport mapping; Core validation/persistence tested separately, not a model or ChatGPT UI test'}));
