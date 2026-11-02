import {forwardMutation} from '@/lib/core-server';
import {commandInput,typedActionInput} from '@/lib/contracts';
export async function POST(request:Request){return forwardMutation(request,'/v1/commands',commandInput.or(typedActionInput));}
