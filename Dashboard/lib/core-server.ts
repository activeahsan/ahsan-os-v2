import {routineSchema,healthStatusSchema,xpPreviewSchema,xpRepairResult} from './repair-contracts';
import {env} from 'cloudflare:workers';
import {safeConnectorFailure} from './chatgpt-workspace';
import {z} from 'zod';
import {getChatGPTUser} from '@/app/chatgpt-auth';
import {assistantOutput,commandOutput,eventPageSchema,gamificationSchema,historySchema,pulseOutput,reportSchema,revisionSchema,viewSchemas} from './contracts';
export const json=(data:unknown,status=200)=>Response.json(data,{status,headers:{'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'}});
export async function getOwnerUser(){const user=await getChatGPTUser();const owner=env.AHSAN_OWNER_EMAIL?.trim().toLowerCase();return user&&owner&&user.email.toLowerCase()===owner?user:null;}
function outputSchema(path:string):z.ZodTypeAny|undefined{
  path=path.split('?')[0];
  if(path.startsWith('/v1/dashboard/'))return viewSchemas[path.split('/').pop() as keyof typeof viewSchemas];
  if(path==='/v1/gamification')return gamificationSchema;
  if(path==='/v1/routine')return routineSchema;
  if(path==='/v1/health/capabilities')return healthStatusSchema;
  if(path==='/v1/gamification/repair/preview')return xpPreviewSchema;
  if(path==='/v1/gamification/repair/confirm')return xpRepairResult;
  if(path.startsWith('/v1/check-ins/daily-pulse/history'))return historySchema;
  if(path==='/v1/check-ins/daily-pulse')return pulseOutput;
  if(path==='/v1/assistant/query')return assistantOutput;
  if(path==='/v1/commands')return commandOutput;
  if(path.startsWith('/v1/events')&&!path.match(/^\/v1\/events\/[^/]+$/))return eventPageSchema;
  if(/^\/v1\/events\/[^/]+$/.test(path))return z.object({record:eventPageSchema.shape.events.element,latest_record:eventPageSchema.shape.events.element,revisions:z.array(eventPageSchema.shape.events.element).max(1000),metrics:z.array(viewSchemas.today.shape.metrics.element).max(1000),local_content_available_in_browser:z.literal(false),lifecycle:z.object({archived:z.boolean(),revision:z.number().int(),receipt_id:z.string().optional()}).optional()});
  if(path==='/v1/capabilities')return z.object({build:z.string(),contract_version:z.number().int(),features:z.array(z.string()),private_recall_in_dashboard:z.literal(false)});
  if(path==='/v1/system/jobs')return z.object({jobs:z.array(z.object({job_id:z.string().uuid(),event_id:z.string().uuid().nullable(),target:z.string(),status:z.string(),attempts:z.number().int(),error_category:z.string().nullable(),created_at:z.string(),available_at:z.string(),retryable:z.boolean()})).max(100),limit:z.number().int(),possibly_truncated:z.boolean()});
  if(path==='/v1/corrections')return z.object({correction_id:z.string(),status:z.string(),created:z.boolean(),event_id:z.string().nullable()});
  if(path==='/v1/connections/google/authorize')return z.object({authorization_url:z.string().url().refine(v=>new URL(v).hostname==='accounts.google.com')});
  if(path.endsWith('/reflection'))return z.object({reflection_id:z.string(),created:z.boolean(),operational_date:z.string().optional()});
  if(/^\/v1\/reports\/[^/]+\/revisions$/.test(path))return z.object({revisions:z.array(revisionSchema)});
  if(/^\/v1\/reports\/[^/]+$/.test(path))return reportSchema;
  if(path.endsWith('/evidence'))return z.object({factor_key:z.string(),supporting_event_ids:z.array(z.string()),counterevidence_event_ids:z.array(z.string()),confidence:z.number().finite(),coverage:z.number().finite(),model_version:z.string(),validation:z.record(z.unknown())});
  return undefined;
}
export async function proxyCore(path:string,init:RequestInit={}){
  if(!await getOwnerUser())return json({error:'This private workspace requires the owner’s ChatGPT account.'},401);
  const origin=env.AHSAN_CORE_URL?.replace(/\/$/,'');
  if(!origin||!env.AHSAN_CORE_SERVICE_SECRET)return json({error:'Core is not configured.',code:'core_not_configured'},503);
  try{
    const response=await fetch(`${origin}${path}`,{...init,headers:{'Content-Type':'application/json',Authorization:`Bearer ${env.AHSAN_CORE_SERVICE_SECRET}`},signal:AbortSignal.timeout(path==='/v1/assistant/query'?45000:15000),cache:'no-store'});
    if(!response.ok){
      if(path.startsWith('/v1/chatgpt/')){
        const body=await response.json().catch(()=>null) as {detail?:unknown}|null;
        const detail=safeConnectorFailure(body?.detail);
        if(detail)return json({error:detail.message,detail,code:`core_${response.status}`},response.status);
      }
      return json({error:response.status===409?'This submission conflicts with an existing record.':response.status===422?'Some submitted values are invalid.':'Core could not complete this request.',code:`core_${response.status}`},response.status);
    }
    const data=await response.json(); const schema=outputSchema(path);
    if(schema){const parsed=schema.safeParse(data);if(!parsed.success)return json({error:'Core returned an unexpected data format. Please refresh later.',code:'invalid_response'},502);return json(parsed.data);}
    return json(data);
  }catch{return json({error:'Core is temporarily unreachable. No sample values are substituted.',code:'core_unreachable'},503);}
}
export async function proxyCoreRaw(path:string,init:RequestInit={}){
  if(!await getOwnerUser())return json({error:'This private workspace requires the owner’s ChatGPT account.'},401);
  const origin=env.AHSAN_CORE_URL?.replace(/\/$/,'');
  if(!origin||!env.AHSAN_CORE_SERVICE_SECRET)return json({error:'Core is not configured.',code:'core_not_configured'},503);
  try{
    const response=await fetch(`${origin}${path}`,{...init,headers:{'Content-Type':'application/json',Authorization:`Bearer ${env.AHSAN_CORE_SERVICE_SECRET}`},signal:AbortSignal.timeout(10000),cache:'no-store'});
    if(!response.ok)return json({error:'Core could not complete this request.',code:`core_${response.status}`},response.status);
    const body=await response.arrayBuffer();
    return new Response(body,{status:response.status,headers:{'Content-Type':response.headers.get('Content-Type')??'application/octet-stream','Content-Disposition':response.headers.get('Content-Disposition')??'attachment','Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'}});
  }catch{return json({error:'Core is temporarily unreachable. No sample values are substituted.',code:'core_unreachable'},503);}
}
async function discardBody(request:Request,limit:number){
  // Keep rejection paths bounded and drain small bodies before reusing the connection.
  const reader=request.body?.getReader();if(!reader)return;
  try{let size=0;for(;;){const part=await reader.read();if(part.done)break;size+=part.value.length;if(size>limit){await reader.cancel();break;}}}catch{}finally{reader.releaseLock();}
}
export async function readMutation(request:Request,schema:z.ZodTypeAny,limit=16384):Promise<{body?:unknown;error?:Response}>{
  const reject=async(error:Response)=>{await discardBody(request,limit);return {error};};
  if(!await getOwnerUser())return reject(json({error:'Unauthorized'},401));
  const origin=request.headers.get('Origin');const expected=env.AHSAN_SITE_ORIGIN??new URL(request.url).origin;
  if(origin!==expected||request.headers.get('Sec-Fetch-Site')==='cross-site')return reject(json({error:'Request origin is not allowed.'},403));
  if(!request.headers.get('Content-Type')?.startsWith('application/json'))return reject(json({error:'JSON is required.'},415));
  if(Number(request.headers.get('Content-Length'))>limit)return reject(json({error:'Request is too large.'},413));
  try{
    const reader=request.body?.getReader();if(!reader)return {error:json({error:'Empty request'},400)};
    let size=0;const chunks:Uint8Array[]=[];
    for(;;){const {done,value}=await reader.read();if(done)break;size+=value.length;if(size>limit){await reader.cancel();return {error:json({error:'Request is too large.'},413)};}chunks.push(value);}
    const bytes=new Uint8Array(size);let offset=0;for(const chunk of chunks){bytes.set(chunk,offset);offset+=chunk.length;}
    const parsed=schema.safeParse(JSON.parse(new TextDecoder().decode(bytes)));
    return parsed.success?{body:parsed.data}:{error:json({error:'Check the submitted fields.'},422)};
  }catch{return {error:json({error:'Invalid request'},400)};}
}
export async function forwardMutation(request:Request,path:string,schema:z.ZodTypeAny){const parsed=await readMutation(request,schema);return parsed.error??proxyCore(path,{method:'POST',body:JSON.stringify(parsed.body)});}
