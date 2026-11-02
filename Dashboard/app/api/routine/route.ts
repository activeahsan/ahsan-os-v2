import {proxyCore,readMutation} from '@/lib/core-server';
import {routineSchema} from '@/lib/repair-contracts';
export async function GET(){return proxyCore('/v1/routine');}
export async function PUT(request:Request){const parsed=await readMutation(request,routineSchema);return parsed.error??proxyCore('/v1/routine',{method:'PUT',body:JSON.stringify(parsed.body)});}
