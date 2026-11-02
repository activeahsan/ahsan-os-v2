import {forwardMutation} from '@/lib/core-server';
import {assistantInput} from '@/lib/contracts';
export async function POST(request:Request){return forwardMutation(request,'/v1/assistant/query',assistantInput);}
