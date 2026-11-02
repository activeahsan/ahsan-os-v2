import {proxyCore,readMutation} from '@/lib/core-server';
import {permissionsInput} from '@/lib/assistant-permissions';
export async function GET(){return proxyCore('/v1/assistant/permissions');}
export async function PUT(request:Request){const parsed=await readMutation(request,permissionsInput);return parsed.error??proxyCore('/v1/assistant/permissions',{method:'PUT',body:JSON.stringify(parsed.body)});}
