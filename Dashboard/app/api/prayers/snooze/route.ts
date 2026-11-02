import {z} from 'zod';
import {forwardMutation} from '@/lib/core-server';
import {prayerNames} from '@/lib/personal-contracts';
export async function POST(request:Request){return forwardMutation(request,'/v1/prayers/snooze',z.object({name:z.enum(prayerNames),minutes:z.number().int().min(5).max(120),source_id:z.string().min(1).max(128)}).strict());}
