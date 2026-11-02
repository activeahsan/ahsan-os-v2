import {proxyCore,json} from '@/lib/core-server';
export async function GET(_request:Request,{params}:{params:Promise<{id:string}>}){const {id}=await params;if(!/^[a-f0-9-]{36}$/.test(id))return json({error:'Receipt unavailable'},404);return proxyCore('/v1/delivery/'+encodeURIComponent(id));}
