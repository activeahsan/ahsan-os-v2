'use client';
import {useState,type ReactNode} from 'react';
import {useQuery,useQueryClient} from '@tanstack/react-query';
import {z} from 'zod';
import {request,label} from '@/lib/client';
import {Panel,Failure,Status} from './common';
import {DigitalActivity} from './digital-activity';

type Values=Record<string,unknown>;
type Field={name:string;label:string;kind?:'number'|'date'|'text'|'long'|'words'|'apps';required?:boolean;options?:{id:string;title:string}[];max?:number};
const record=z.object({record_id:z.string(),revision:z.number()}).passthrough();
const records=z.object({kind:z.string(),records:z.array(record),next_before:z.string().nullable(),server_today:z.string()});
const previewSchema=z.object({action_id:z.string(),fingerprint:z.string(),state:z.string(),preview:z.array(z.object({operation:z.string(),parameters:z.record(z.unknown())})),result:z.object({results:z.array(z.record(z.unknown()))}).optional()}).passthrough();
const journalList=z.object({journals:z.array(z.object({journal_id:z.string(),on:z.string(),components:z.array(z.string()),created_at:z.string()})),next_before:z.string().nullable()});
const string=(value:unknown)=>typeof value==='string'?value:'';
const number=(value:unknown)=>typeof value==='number'?value:undefined;
async function call<T>(operation:string,payload:unknown,schema:z.ZodType<T>){return request('/api/workspace/'+operation,schema,{method:'POST',body:JSON.stringify(payload)});}
function useRecords(kind:string){
 const [cursors,setCursors]=useState<string[]>([]),before=cursors.at(-1);
 const q=useQuery({queryKey:['workspace',kind,before],queryFn:()=>call('read',{name:'personal_records',arguments:{kind,limit:20,...(before?{before}:{})}},records),retry:false,staleTime:60000});
 return {...q,paging:<div className="cc-inline"><button className="cc-button" disabled={!cursors.length} onClick={()=>setCursors(p=>p.slice(0,-1))}>Newer</button><button className="cc-button" disabled={!q.data?.next_before} onClick={()=>{if(q.data?.next_before)setCursors(p=>[...p,q.data.next_before!]);}}>Older</button><small>Showing up to 20 records; not the complete history.</small></div>};
}
function FieldsPreview({values}:{values:Values}){return <dl className="cc-definition-list">{Object.entries(values).filter(([key])=>!key.endsWith('_id')).map(([key,value])=><div key={key}><dt>{label(key)}</dt><dd style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{typeof value==='object'?JSON.stringify(value,null,2):String(value)}</dd></div>)}</dl>;}

function Editor({operation,fields,initial={},onSaved}:{operation:string;fields:Field[];initial?:Values;onSaved?:(data:Values)=>Promise<void>}){
 const [draft,setDraft]=useState<Values>(initial),[preview,setPreview]=useState<z.infer<typeof previewSchema>|null>(null),[busy,setBusy]=useState(false),[message,setMessage]=useState(''),[requestId,setRequestId]=useState(()=>crypto.randomUUID());
 const qc=useQueryClient();
 const converted=()=>{
  const values:Values={};for(const f of fields){const value=draft[f.name];if(value===''||value===undefined||value===null)continue;
   if(f.kind==='number'){const n=Number(value);if(!Number.isSafeInteger(n)||n<0)throw new Error(f.label+' needs a whole number.');values[f.name]=n;}
   else if(f.kind==='words'||f.kind==='apps'){
    if(Array.isArray(value)){values[f.name]=value;continue;}
    values[f.name]=String(value).split('\n').filter(s=>s.trim()).map(line=>{const [left,...rest]=line.split('|');const right=rest.join('|').trim();if(!left.trim()||!right)throw new Error('Use one '+(f.kind==='words'?'word | meaning':'app | minutes')+' per line.');if(f.kind==='apps'){const minutes=Number(right);if(!Number.isInteger(minutes)||minutes<0)throw new Error('App minutes need a whole number.');return {app:left.trim(),minutes};}return {word:left.trim(),meaning:right};});
   }else values[f.name]=value;
  }
  for(const key of ['record_id','expected_revision','completed_activity_id'])if(initial[key]!==undefined)values[key]=initial[key];return values;
 };
 async function prepare(){if(busy)return;setBusy(true);setMessage('');try{const p=await call('preview',{request_id:requestId,items:[{operation,parameters:converted()}]},previewSchema);setPreview(p);setMessage('Review the exact fields below. No record has changed yet.');}catch(e){setMessage(e instanceof Error?e.message:'Not saved; draft retained.');}finally{setBusy(false);}}
 async function inspectOrConfirm(inspect=false){if(!preview||busy)return;setBusy(true);try{
  const p=await call(inspect?'read':'confirm',inspect?{name:'action_receipt',arguments:{action_id:preview.action_id}}:{action_id:preview.action_id,fingerprint:preview.fingerprint},previewSchema);
  setPreview(p);
  if(p.state==='completed'){
   await qc.invalidateQueries({queryKey:['workspace']});
   if(onSaved&&p.result?.results[0])await onSaved(p.result.results[0]);
   setMessage('Core confirmation verified. Individual destination results are shown below.');
  }else setMessage('Current action state: '+p.state+'. No later save is assumed.');
 }catch(e){setMessage((e instanceof Error?e.message:'Confirmation unavailable.')+' Outcome may be uncertain; check the existing action before trying a new submission.');}finally{setBusy(false);}}
 async function editAgain(){if(!preview||busy)return;setBusy(true);try{if(preview.state==='proposed')await call('cancel',{action_id:preview.action_id,fingerprint:preview.fingerprint},previewSchema);setPreview(null);setRequestId(crypto.randomUUID());setMessage('Draft retained. Review again before saving.');}catch{setMessage('Could not cancel the old preview. Draft retained; check its outcome.');}finally{setBusy(false);}}
 const display=(f:Field)=>{const value=draft[f.name];if(Array.isArray(value))return value.map(v=>{const r=v as Values;return f.kind==='words'?string(r.word)+' | '+string(r.meaning):string(r.app)+' | '+String(r.minutes);}).join('\n');return String(value??'');};
 return <form onSubmit={e=>{e.preventDefault();void prepare();}}><fieldset disabled={busy||preview!==null} style={{border:0,padding:0,minWidth:0}}><div className="cc-form-row">{fields.map(f=><label key={f.name}>{f.label}{f.options?<select required={f.required} value={display(f)} onChange={e=>setDraft(d=>({...d,[f.name]:e.target.value}))}><option value="">Choose…</option>{f.options.map(o=><option key={o.id} value={o.id}>{o.title}</option>)}</select>:['long','words','apps'].includes(f.kind??'')?<textarea required={f.required} rows={4} maxLength={f.max??5000} value={display(f)} onChange={e=>setDraft(d=>({...d,[f.name]:e.target.value}))}/>:<input required={f.required} type={f.kind==='date'?'date':f.kind==='number'?'number':'text'} min={f.kind==='number'?0:undefined} maxLength={f.max??500} value={display(f)} onChange={e=>setDraft(d=>({...d,[f.name]:e.target.value}))}/>}</label>)}</div><button className="cc-button primary" type="submit">Review before saving</button></fieldset>
 {preview&&<section aria-label="Save preview"><h3>{preview.state==='completed'?'Verified action results':'Review this change'}</h3>{preview.preview.map((p,i)=><div key={i}><strong>{label(p.operation)}</strong><FieldsPreview values={p.parameters}/></div>)}
 {preview.state==='proposed'&&<button type="button" className="cc-button primary" disabled={busy} onClick={()=>void inspectOrConfirm()}>Confirm these exact changes</button>}
 <button type="button" className="cc-button" disabled={busy} onClick={()=>void inspectOrConfirm(true)}>Check existing outcome</button>
 <button type="button" className="cc-link" disabled={busy} onClick={()=>void editAgain()}>{preview.state==='proposed'?'Back to edit':'Prepare another submission (keeps draft)'}</button>
 {preview.result?.results.map((r,i)=><p key={i}><Status value={string(r.state)||string(r.type)}/>{' '}{string(r.message)||string(r.notice)}{r.new_xp===0?' No new XP.':''}{r.device_state?' Device: '+String(r.device_state).replaceAll('_',' ')+'.':''}</p>)}
 </section>}
 <p role="status">{busy?'Working… ':''}{message}</p></form>;
}

function Learning(){
 const books=useRecords('learning_book'),sessions=useRecords('learning_session'),reviews=useRecords('learning_review');
 const [bookEdit,setBookEdit]=useState<Values>({}),[sessionEdit,setSessionEdit]=useState<Values>({});
 if(books.isError)return <Failure error={books.error} retry={()=>void books.refetch()}/>;
 const today=books.data?.server_today??'';
 const bookOptions=(books.data?.records??[]).map(b=>({id:b.record_id,title:string(b.title)}));
 const sessionOptions=(sessions.data?.records??[]).map(s=>({id:s.record_id,title:string(s.on)+' · '+string(s.position)}));
 const bf:Field[]=[{name:'title',label:'Book title',required:true,max:300},{name:'author',label:'Author',max:200},{name:'position',label:'Current reading position',max:200},{name:'status',label:'Status',options:['planned','reading','finished','paused'].map(id=>({id,title:label(id)}))}];
 const sf:Field[]=[{name:'book_id',label:'Book (current library page)',required:true,options:bookOptions},{name:'on',label:'Actual reading date',kind:'date',required:true},{name:'position',label:'Chapter / section reached',required:true,max:200},{name:'minutes',label:'Minutes, if measured',kind:'number'},...['read','recall','relate','respond'].map(name=>({name,label:label(name),kind:'long' as const})),{name:'vocabulary',label:'Vocabulary — word | meaning, one per line',kind:'words'},{name:'review_due',label:'Review date (optional; not a notification)',kind:'date'}];
 return <><p>Read → Recall → Relate → Respond → Review. These are learning records, not proof of comprehension or automatic XP. Link an already logged Learning completion in Assistant rather than recording it twice.</p>
 <h3>Your library</h3>{books.data?.records.map(b=><article key={b.record_id}><strong>{string(b.title)}</strong><p>{string(b.author)} · {string(b.position)} · {string(b.status)}</p><button className="cc-link" onClick={()=>setBookEdit({...b,expected_revision:b.revision})}>Correct / update this book</button></article>)}{books.paging}
 <details><summary>Add or update a book</summary><button className="cc-link" onClick={()=>setBookEdit({})}>New book</button><Editor key={string(bookEdit.record_id)+String(bookEdit.expected_revision??'new')} operation="learning_book" fields={bf} initial={bookEdit}/></details>
 <details><summary>Record a reading session</summary><button className="cc-link" onClick={()=>setSessionEdit({})}>New session</button><Editor key={string(sessionEdit.record_id)+String(sessionEdit.expected_revision??'new')+today} operation="learning_session" fields={sf} initial={{on:today,...sessionEdit}}/></details>
 <h3>Recent reading</h3>{sessions.isError?<Failure error={sessions.error} retry={()=>void sessions.refetch()}/>:sessions.data?.records.map(s=><details key={s.record_id}><summary>{string(s.on)} · {string(s.position)}{s.review_due?' · Review '+string(s.review_due):''}</summary><FieldsPreview values={s}/><button className="cc-link" onClick={()=>setSessionEdit({...s,expected_revision:s.revision})}>Correct this session</button></details>)}{sessions.paging}
 <details><summary>Record a recall / spaced review</summary><Editor key={today} operation="learning_review" initial={{on:today}} fields={[{name:'session_id',label:'Reading session (current page)',required:true,options:sessionOptions},{name:'on',label:'Actual review date',kind:'date',required:true},{name:'recall',label:'What did you recall without looking?',kind:'long',required:true},{name:'application',label:'What did you apply or change?',kind:'long'},{name:'next_review',label:'Next review date (optional)',kind:'date'}]}/></details>
 <details><summary>Recorded reviews</summary>{reviews.isError?<Failure error={reviews.error} retry={()=>void reviews.refetch()}/>:reviews.data?.records.map(r=><article key={r.record_id}><strong>{string(r.on)}</strong><p>{string(r.recall)}</p><p>{string(r.application)}</p></article>)}{reviews.paging}</details></>;
}

function ScreenTime(){
 const q=useRecords('screen_time'),[edit,setEdit]=useState<Values>({});
 if(q.isError)return <Failure error={q.error} retry={()=>void q.refetch()}/>;
 const rows=(q.data?.records??[]).slice().sort((a,b)=>string(b.on).localeCompare(string(a.on))),previous=rows[1],latest=rows[0];
 return <><p>Manual or screenshot-transcribed totals—not an automatic Apple import. Playback does not prove attention. Blank pickups/notifications remain unknown.</p>
 {latest&&<p>This page’s latest dated report: {string(latest.on)} · {number(latest.total_minutes)} minutes.{previous&&previous.provenance===latest.provenance&&<span> Change from {string(previous.on)}: {(number(latest.total_minutes)??0)-(number(previous.total_minutes)??0)} minutes (two recorded days only).</span>}</p>}
 {rows.map(r=><details key={r.record_id}><summary>{string(r.on)} · {number(r.total_minutes)} minutes · {label(string(r.provenance))}</summary><FieldsPreview values={r}/><button className="cc-link" onClick={()=>setEdit({...r,expected_revision:r.revision})}>Correct this report</button></details>)}{q.paging}
 <details><summary>Add / correct a Screen Time report</summary><button className="cc-link" onClick={()=>setEdit({})}>New report</button><Editor key={string(edit.record_id)+String(edit.expected_revision??'new')+(q.data?.server_today??'')} operation="screen_time" initial={{on:q.data?.server_today??'',provenance:'self_reported',...edit}} fields={[{name:'on',label:'Actual report date',kind:'date',required:true},{name:'total_minutes',label:'Total minutes (hours × 60 + minutes)',kind:'number',required:true},{name:'pickups',label:'Pickups (optional)',kind:'number'},{name:'notifications',label:'Notifications (optional)',kind:'number'},{name:'provenance',label:'Source',required:true,options:[{id:'self_reported',title:'My report'},{id:'screenshot_transcribed',title:'Transcribed from a screenshot'}]},{name:'source_reference',label:'Source description',required:true,max:500},{name:'apps',label:'App minutes — app | minutes, one per line',kind:'apps'}]}/></details></>;
}

function JournalPhotos(){
 const q=useQuery({queryKey:['workspace','journals'],queryFn:()=>call('read',{name:'journal_list',arguments:{limit:50}},journalList),retry:false});
 const [jid,setJid]=useState(''),[file,setFile]=useState<File|null>(null),[metadata,setMetadata]=useState<Values|null>(null),[message,setMessage]=useState(''),[busy,setBusy]=useState(false);
 const photos=useQuery({queryKey:['workspace','photos',jid],enabled:!!jid,queryFn:()=>call('read',{name:'journal_attachments',arguments:{journal_id:jid}},z.object({attachments:z.array(z.object({attachment_id:z.string(),filename:z.string(),state:z.string()}))})),retry:false});
 if(q.isError)return <Failure error={q.error} retry={()=>void q.refetch()}/>;
 async function choose(f:File|null){setFile(f);setMetadata(null);setMessage('');if(!f)return;if(!['image/jpeg','image/png','image/webp'].includes(f.type)||f.size>5242880){setMessage('Choose a JPEG, PNG or WebP up to 5 MiB. HEIC is not supported in this release.');return;}setBusy(true);try{const digest=await crypto.subtle.digest('SHA-256',await f.arrayBuffer());setMetadata({journal_id:jid,filename:f.name,media_type:f.type,byte_count:f.size,sha256:Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,'0')).join('')});}catch{setMessage('Could not verify this file. Nothing was uploaded.');}finally{setBusy(false);}}
 async function upload(result:Values){if(result.state==='saved_online'){setMessage('Existing cloud photo verified; no duplicate upload.');return;}if(!file||!metadata)throw new Error('Original file is unavailable; reservation is not a save.');const identity=string(result.attachment_id);const response=await fetch('/api/journal-attachments/'+encodeURIComponent(identity),{method:'POST',headers:{'Content-Type':'application/octet-stream','X-Upload-Token':string(result.upload_token)},body:file});const body=await response.json() as Values;if(!response.ok)throw new Error(string(body.error)||'Photo outcome uncertain; inspect its existing receipt.');if(body.state!=='saved_online')throw new Error('Online photo storage not verified.');setMessage('Original photo saved online with exact-byte readback. Obsidian device photo sync is not supported yet.');await photos.refetch();}
 return <><p>Cloud photo storage first. Originals—including their embedded metadata—stay encrypted. No public sharing, model processing or Obsidian photo-device sync. Legacy photos are not automatically recovered.</p>
 <label>Journal (up to 50 latest registered journals)<select value={jid} disabled={busy} onChange={e=>{setJid(e.target.value);setFile(null);setMetadata(null);setMessage('');}}><option value="">Choose a journal…</option>{q.data?.journals.map((j,i)=><option key={j.journal_id} value={j.journal_id}>{j.on} · journal {i+1}</option>)}</select></label>
 {jid&&<><label>Original photo<input type="file" accept="image/jpeg,image/png,image/webp" disabled={busy} onChange={e=>void choose(e.target.files?.[0]??null)}/></label>
 {metadata&&<Editor key={jid+string(metadata.sha256)} operation="attachment_reserve" initial={metadata} fields={[{name:'journal_id',label:'Selected journal',required:true,options:[{id:jid,title:q.data?.journals.find(j=>j.journal_id===jid)?.on??'Selected journal'}]},{name:'filename',label:'Exact filename',required:true},{name:'media_type',label:'Media type',required:true},{name:'byte_count',label:'Exact file bytes',kind:'number',required:true},{name:'sha256',label:'File integrity checksum',required:true,max:64}]} onSaved={upload}/>}
 {photos.isError?<Failure error={photos.error} retry={()=>void photos.refetch()}/>:photos.data?.attachments.map(p=><p key={p.attachment_id}>{p.filename} · <Status value={p.state}/>{p.state==='saved_online'&&<a className="cc-link" href={'/api/journal-attachments/'+encodeURIComponent(p.attachment_id)}> Download original</a>}</p>)}</>}
 <p role="status">{busy?'Checking file… ':''}{message}</p></>;
}

function Lazy({title,children}:{title:string;children:ReactNode}){const [visited,setVisited]=useState(false);return <Panel title={title}><details onToggle={e=>{if(e.currentTarget.open)setVisited(true);}}><summary>Open {title.toLowerCase()}</summary>{visited&&children}</details></Panel>;}
export function PersonalWorkspaces(){return <div className="cc-view-stack"><DigitalActivity/><Lazy title="Reading & Learning"><Learning/></Lazy><Lazy title="Screen Time"><ScreenTime/></Lazy><Lazy title="Journal photos"><JournalPhotos/></Lazy></div>;}
