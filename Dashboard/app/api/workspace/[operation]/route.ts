import {z} from 'zod';
import {readMutation,proxyCore,json} from '@/lib/core-server';

export async function POST(request:Request,{params}:{params:Promise<{operation:string}>}){
 const {operation}=await params;
 if(!['read','preview','confirm','cancel'].includes(operation))return json({error:'Unknown operation'},404);
 const schema=operation==='read'?z.object({name:z.string().max(80),arguments:z.record(z.unknown())}).strict():
  operation==='preview'?z.object({request_id:z.string().min(8).max(80),items:z.array(z.object({operation:z.string().max(80),parameters:z.record(z.unknown())}).strict()).min(1).max(8)}).strict():
  z.object({action_id:z.string().uuid(),fingerprint:z.string().regex(/^[a-f0-9]{64}$/)}).strict();
 const parsed=await readMutation(request,schema,100000);
 return parsed.error??proxyCore('/v1/chatgpt/'+operation,{method:'POST',body:JSON.stringify(parsed.body)});
}
