import {z} from 'zod';
import {readMutation,proxyCore,json} from '@/lib/core-server';
export async function POST(request:Request,{params}:{params:Promise<{id:string;action:string}>}){const {id,action}=await params;const parsed=await readMutation(request,z.object({}).strict());if(parsed.error)return parsed.error;if(!/^[a-zA-Z0-9-]{1,128}$/.test(id)||!['confirm','reject'].includes(action))return json({error:'Invalid action'},400);return proxyCore('/v1/regimes/'+id+'/'+action,{method:'POST',body:'{}'});}
