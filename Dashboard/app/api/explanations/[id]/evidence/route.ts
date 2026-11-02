import {proxyCore,json} from '@/lib/core-server';
export async function GET(_r:Request,{params}:{params:Promise<{id:string}>}){const {id}=await params;return /^[a-zA-Z0-9-]{1,128}$/.test(id)?proxyCore('/v1/insights/explanations/'+id+'/evidence'):json({error:'Invalid ID'},400);}
