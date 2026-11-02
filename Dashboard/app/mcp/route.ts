import {env} from 'cloudflare:workers';
import {getOwnerUser,json,proxyCore} from '@/lib/core-server';
import {pilotRpc,pilotRequestDiagnostic} from '@/lib/chatgpt-pilot';
import {safeConnectorFailure,WorkspaceRequestError} from '@/lib/chatgpt-workspace';

export const dynamic='force-dynamic';
export async function POST(request:Request){
  // Sites verifies its MCP client and injects identity; Core additionally checks owner.
  if(!await getOwnerUser())return json({error:'Owner authentication required'},401);
  if(env.AHSAN_CHATGPT_PILOT_ENABLED!=='true')return json({error:'Pilot is not active'},404);
  if(!request.headers.get('Content-Type')?.startsWith('application/json'))return json({error:'JSON required'},415);
  const reader=request.body?.getReader();if(!reader)return json({error:'Empty request'},400);
  let size=0;const chunks:Uint8Array[]=[];let body:unknown;
  try{
    for(;;){const next=await reader.read();if(next.done)break;size+=next.value.length;
      if(size>100000){await reader.cancel();return json({error:'Request too large'},413);}chunks.push(next.value);}
    const bytes=new Uint8Array(size);let offset=0;for(const c of chunks){bytes.set(c,offset);offset+=c.length;}
    body=JSON.parse(new TextDecoder().decode(bytes));
    const result=await pilotRpc(body,async path=>{
      const response=await proxyCore(path);if(!response.ok)throw new Error('core_read_failed');
      return response.json();
    },async(operation,payload)=>{
      const response=await proxyCore('/v1/chatgpt/'+operation,{method:'POST',body:JSON.stringify(payload)});
      if(!response.ok){
        const body=await response.json().catch(()=>null) as {detail?:unknown}|null;
        const detail=safeConnectorFailure(body?.detail);
        if(detail)throw new WorkspaceRequestError(detail);
        throw new Error('core_request_rejected');
      }
      return response.json();
    });
    return result===null?new Response(null,{status:204,headers:{'Cache-Control':'private, no-store'}}):json(result);
  }catch{
    // Content-free shape diagnostics; no request text, metadata values or tokens.
    console.warn(JSON.stringify(pilotRequestDiagnostic(body)));
    return json({jsonrpc:'2.0',id:null,error:{code:-32600,message:'Invalid MCP request'}},400);
  }
  finally{reader.releaseLock();}
}
