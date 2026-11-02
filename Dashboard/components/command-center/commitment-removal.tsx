'use client';
import {useState} from 'react';
import {z} from 'zod';
import {useQueryClient} from '@tanstack/react-query';
import {Dialog,DialogContent,DialogHeader,DialogTitle,DialogDescription} from '@/components/ui/dialog';
import {commandOutput} from '@/lib/contracts';
import {request,refreshDashboard,useRead} from '@/lib/client';
import {useDraft} from './drafts';

type Target={id:string;title:string;revision:number};
const removedSchema=z.object({commitments:z.array(z.object({id:z.string(),title:z.string(),revision:z.number().int(),status:z.string(),removed_at:z.string()}))});

function RemovalDialog({target,restore=false,open,onOpenChange}:{target:Target;restore?:boolean;open:boolean;onOpenChange:(v:boolean)=>void}){
 const qc=useQueryClient();const [busy,setBusy]=useState(false);const [message,setMessage]=useState('');
 const [pending,setPending,clearPending]=useDraft<{revision:number;id:string}|null>((restore?'restore:':'remove:')+target.id,null);
 async function confirm(){if(busy)return;setBusy(true);setMessage('');const submission=pending?.revision===target.revision?pending:{revision:target.revision,id:(restore?'restore:':'remove:')+crypto.randomUUID()};setPending(submission);
  try{const result=await request('/api/commands',commandOutput,{method:'POST',body:JSON.stringify({operation:restore?'commitment_restore':'commitment_remove',parameters:{commitment_id:target.id,revision:target.revision},confirmed:true,source_event_id:submission.id})});
   window.dispatchEvent(new CustomEvent('ahsan-action-receipt',{detail:result.message??'Saved.'}));clearPending();onOpenChange(false);await refreshDashboard(qc);
  }catch(e){setMessage(e instanceof Error?e.message:'Not saved. The retry ID is preserved.');}finally{setBusy(false);}}
 return <Dialog open={open} onOpenChange={value=>{if(!busy)onOpenChange(value);}}><DialogContent className="cc-dialog"><DialogHeader><DialogTitle>{restore?'Restore commitment?':'Remove commitment?'}</DialogTitle><DialogDescription>{target.title}</DialogDescription></DialogHeader>
  <div className="cc-sheet-body">{restore?<p>Put this item back with its original status. No new XP. Cancelled Calendar entries and expired reminders are not automatically recreated; you can schedule it again.</p>:<><p>This item will disappear from active lists and its reminders will stop. Any linked Ahsan OS Calendar event will be cancelled separately.</p><p>It will not be marked complete or earn XP. Existing evidence, awards and reports remain unchanged. You can restore it in Calendar → Removed commitments.</p></>}
  <div className="cc-inline"><button className="cc-button primary" disabled={busy} onClick={()=>void confirm()}>{busy?'Saving…':restore?'Confirm restore':'Confirm removal'}</button><button className="cc-button" disabled={busy} onClick={()=>onOpenChange(false)}>Keep unchanged</button></div><p role="status">{message}</p></div>
 </DialogContent></Dialog>;
}

export function RemoveCommitmentButton({commitment}:{commitment:Omit<Target,'revision'>&{revision?:number}}){
 const [open,setOpen]=useState(false);const capabilities=useRead('/api/capabilities',z.object({features:z.array(z.string())}));
 const ready=capabilities.data?.features.includes('commitment_removal')&&commitment.revision!==undefined;
 return <><button className="cc-button" disabled={!ready} aria-label={'Remove commitment: '+commitment.title} title="Remove this mistaken commitment without marking it complete" onClick={()=>setOpen(true)}><span aria-hidden="true">× </span>Remove</button>{commitment.revision!==undefined&&<RemovalDialog target={{...commitment,revision:commitment.revision}} open={open} onOpenChange={setOpen}/>}</>;
}

export function RemovedCommitments(){
 const caps=useRead('/api/capabilities',z.object({features:z.array(z.string())}));const ready=!!caps.data?.features.includes('commitment_removal');
 const data=useRead('/api/commitments/removed',removedSchema,ready);const [selected,setSelected]=useState<Target|null>(null);
 if(!ready)return null;
 return <details><summary>Removed commitments{data.data?` (${data.data.commitments.length})`:''}</summary><p className="cc-meta">Recoverable removals only. Original evidence and XP are retained.</p>{data.isError?<p role="status">Removed items could not be loaded. Refresh to try again.</p>:data.data?.commitments.length?<div className="cc-record-list">{data.data.commitments.map(item=><article key={item.id}><strong>{item.title}</strong><button className="cc-button" onClick={()=>setSelected(item)}>Restore</button></article>)}</div>:<p>No removed commitments.</p>}{selected&&<RemovalDialog target={selected} restore open onOpenChange={v=>{if(!v)setSelected(null);}}/>}</details>;
}
