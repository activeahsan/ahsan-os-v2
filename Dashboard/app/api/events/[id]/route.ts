import {proxyCore} from '@/lib/core-server';
export const dynamic='force-dynamic';
export async function GET(_request:Request,context:{params:Promise<{id:string}>}){const {id}=await context.params;return proxyCore(`/v1/events/${encodeURIComponent(id)}`);}
