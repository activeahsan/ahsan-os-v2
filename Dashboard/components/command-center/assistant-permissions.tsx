'use client';
import {useEffect,useState} from 'react';
import {z} from 'zod';
import {useQueryClient} from '@tanstack/react-query';
import {assistantPermissions,permissionsOutput} from '@/lib/assistant-permissions';
import {request,useRead,refreshDashboard} from '@/lib/client';
import {useDraft} from './drafts';
const choices=[['read_records','Read my ordinary records'],['explicit_logging','Save explicit ratings and completions'],['commitment_changes','Change commitments after confirmation'],['calendar_changes','Change my dedicated Calendar after confirmation'],['note_changes','Edit registered notes/documents after confirmation'],['corrections','Apply confirmed corrections'],['routine_outreach','Send routine reminders']] as const;
type Policy=z.infer<typeof assistantPermissions>;
export function AssistantPermissions(){
 const query=useRead('/api/assistant/permissions',permissionsOutput);
 if(!query.data)return <p className="cc-meta">Assistant permission controls need a compatible Core release.{query.isError?' They are currently unavailable.':''}</p>;
 return <PermissionsForm current={query.data.permissions}/>;
}
function PermissionsForm({current}:{current:Policy}){
 const qc=useQueryClient();const [base,setBase]=useState(current);
 const [draft,setDraft,markSaved]=useDraft<Policy>('assistant-permissions',current);
 const [review,setReview]=useState(false);const [busy,setBusy]=useState(false);const [message,setMessage]=useState('');
 const changed=choices.filter(([key])=>draft[key]!==base[key]);
 useEffect(()=>{if(current.version!==base.version){setReview(false);setMessage('Permissions changed elsewhere. Your draft is retained; load the latest policy before saving.');}},[current.version,base.version]);
 async function save(){
   if(busy||!review||current.version!==base.version)return;setBusy(true);
   try{const result=await request('/api/assistant/permissions',permissionsOutput,{method:'PUT',body:JSON.stringify({permissions:draft,expected_version:base.version})});setBase(result.permissions);setDraft(result.permissions);markSaved();setReview(false);setMessage('Permissions saved. Revoked permissions also stop queued actions.');await refreshDashboard(qc);}
   catch(e){setMessage(e instanceof Error?e.message:'Not saved. Your draft is retained.');}finally{setBusy(false);}
 }
 return <details><summary>Assistant permissions</summary><p>These controls do not remove confirmations or grant access to unrelated Google files. Private recall is controlled separately above.</p>
   {choices.map(([key,title])=><label className="cc-inline" key={key}><input type="checkbox" checked={draft[key]} disabled={busy} onChange={e=>{setDraft(value=>({...value,[key]:e.target.checked}));setReview(false);}}/>{title}</label>)}
   <p className="cc-meta">Proactive anomaly questions remain unavailable until their validation and rollout are complete.</p>
   {current.version!==base.version?<button className="cc-button" disabled={busy} onClick={()=>{setBase(current);setDraft(current);markSaved();setReview(false);setMessage('Latest policy loaded.');}}>Load latest policy</button>:
    review?<div className="cc-banner"><p>{changed.map(([key,title])=>`${draft[key]?'Allow':'Disable'}: ${title}`).join('; ')}</p><button className="cc-button primary" disabled={busy} onClick={()=>void save()}>{busy?'Saving…':'Confirm permission changes'}</button><button className="cc-link" disabled={busy} onClick={()=>setReview(false)}>Keep editing</button></div>:
    <button className="cc-button" disabled={busy||!changed.length} onClick={()=>setReview(true)}>Review permission changes</button>}
   <p role="status">{message}</p>
 </details>;
}
