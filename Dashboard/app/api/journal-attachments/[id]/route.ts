import {env} from 'cloudflare:workers';
import {getOwnerUser,json,proxyCoreRaw} from '@/lib/core-server';
const limit=5*1024*1024;
const valid=(id:string)=>/^[a-f0-9-]{36}$/.test(id);
export async function GET(_request:Request,{params}:{params:Promise<{id:string}>}){
 const {id}=await params;return valid(id)?proxyCoreRaw('/v1/journal-attachments/'+id+'/content'):json({error:'Invalid photo'},404);
}
export async function POST(request:Request,{params}:{params:Promise<{id:string}>}){
 if(!await getOwnerUser())return json({error:'Unauthorized'},401);
 if(request.headers.get('Origin')!==(env.AHSAN_SITE_ORIGIN??new URL(request.url).origin)||request.headers.get('Sec-Fetch-Site')==='cross-site')return json({error:'Origin not allowed'},403);
 const {id}=await params,token=request.headers.get('X-Upload-Token')??'';
 if(!valid(id)||token.length<20||token.length>200)return json({error:'Upload approval unavailable'},400);
 if(Number(request.headers.get('Content-Length'))>limit)return json({error:'Photo exceeds 5 MiB'},413);
 if(!env.AHSAN_CORE_URL||!env.AHSAN_CORE_SERVICE_SECRET)return json({error:'Core is not configured'},503);
 const reader=request.body?.getReader();if(!reader)return json({error:'Empty photo'},400);
 try{
  let size=0;const chunks:Uint8Array[]=[];
  for(;;){const part=await reader.read();if(part.done)break;size+=part.value.length;if(size>limit){await reader.cancel();return json({error:'Photo exceeds 5 MiB'},413);}chunks.push(part.value);}
  const bytes=new Uint8Array(size);let offset=0;for(const part of chunks){bytes.set(part,offset);offset+=part.length;}
  const response=await fetch(env.AHSAN_CORE_URL.replace(/\/$/,'')+'/v1/journal-attachments/'+id+'/content',{
   method:'POST',headers:{'Content-Type':'application/octet-stream','X-Upload-Token':token,Authorization:'Bearer '+env.AHSAN_CORE_SERVICE_SECRET},body:bytes,signal:AbortSignal.timeout(20000)});
  if(!response.ok)return json({error:'Photo not verified as saved. Inspect its existing receipt before retrying.',code:'core_'+response.status},response.status);
  return json(await response.json());
 }catch{return json({error:'Upload outcome uncertain. Check the existing photo receipt; do not create another journal.'},503);}
 finally{reader.releaseLock();}
}
