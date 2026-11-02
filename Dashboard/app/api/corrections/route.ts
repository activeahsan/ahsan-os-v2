import {forwardMutation} from '@/lib/core-server';
import {z} from 'zod';
const input=z.object({correction_id:z.string().min(1).max(128),target_record_id:z.string().min(1).max(128),field:z.string().min(1).max(128),new_value:z.number().finite(),reason:z.string().min(1).max(2000),effective_at:z.string().datetime(),revision:z.number().int().min(1)}).strict();
export async function POST(request:Request){return forwardMutation(request,'/v1/corrections',input);}
