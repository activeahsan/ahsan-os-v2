import {readMutation,proxyCore} from '@/lib/core-server';
import {prayerPreferences} from '@/lib/personal-contracts';
import {z} from 'zod';
export async function POST(request:Request){const parsed=await readMutation(request,z.object({preferences:prayerPreferences}).strict());return parsed.error??proxyCore('/v1/prayers/timings/preview',{method:'POST',body:JSON.stringify(parsed.body)});}
