import {forwardMutation} from '@/lib/core-server';
import {pulseInput} from '@/lib/contracts';
export async function POST(request:Request){return forwardMutation(request,'/v1/check-ins/daily-pulse',pulseInput);}
