import {z} from 'zod';
import {forwardMutation,json} from '@/lib/core-server';
const input=z.object({source_event_id:z.string().min(1).max(128),occurred_at:z.string().datetime(),source_timezone:z.string().max(64),answers:z.array(z.object({question_id:z.string().max(64),answer:z.string().trim().min(1).max(4000)}).strict()).min(1).max(7),abstract_context:z.array(z.never()).max(0)}).strict();
export async function POST(request:Request,{params}:{params:Promise<{id:string}>}){const {id}=await params;return /^[a-zA-Z0-9-]{1,128}$/.test(id)?forwardMutation(request,'/v1/reports/'+id+'/reflection',input):json({error:'Invalid ID'},400);}
