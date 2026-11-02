import {z} from 'zod';
import {json,proxyCore} from '@/lib/core-server';

export const dynamic='force-dynamic';
const query=z.object({cursor:z.string().max(512).optional(),limit:z.coerce.number().int().min(1).max(100).optional(),date_from:z.string().regex(/^\d{4}-\d{2}-\d{2}$/).optional(),date_to:z.string().regex(/^\d{4}-\d{2}-\d{2}$/).optional(),source:z.string().max(64).optional(),event_type:z.string().max(128).optional(),pillar:z.string().max(64).optional(),archived:z.enum(['true','false']).optional()});
export async function GET(request:Request){const params=Object.fromEntries(new URL(request.url).searchParams);const parsed=query.safeParse(params);if(!parsed.success)return json({error:'Invalid history filters.'},422);const search=new URLSearchParams();for(const [k,v] of Object.entries(parsed.data))if(v!==undefined)search.set(k,String(v));return proxyCore(`/v1/events?${search}`);}
