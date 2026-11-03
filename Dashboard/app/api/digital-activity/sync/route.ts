import {z} from 'zod';
import {readMutation,proxyCore} from '@/lib/core-server';
export async function POST(request:Request){
 const parsed=await readMutation(request,z.object({device_id:z.string().uuid()}).strict());
 if(parsed.error)return parsed.error;
 const body=parsed.body as {device_id:string};
 return proxyCore('/v1/digital-activity/sync/'+encodeURIComponent(body.device_id),{method:'POST'});
}
