import {forwardMutation} from '@/lib/core-server';
import {xpConfirmSchema} from '@/lib/repair-contracts';
export async function POST(request:Request){return forwardMutation(request,'/v1/gamification/repair/confirm',xpConfirmSchema);}
