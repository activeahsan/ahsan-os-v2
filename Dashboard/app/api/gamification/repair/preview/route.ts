import {z} from 'zod';
import {forwardMutation} from '@/lib/core-server';
export async function POST(request:Request){return forwardMutation(request,'/v1/gamification/repair/preview',z.object({}).strict());}
