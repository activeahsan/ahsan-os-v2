import {readMutation,proxyCore} from '@/lib/core-server';
import {prayerPreferencesInput} from '@/lib/personal-contracts';
export async function PUT(request:Request){const parsed=await readMutation(request,prayerPreferencesInput);return parsed.error??proxyCore('/v1/prayers/preferences',{method:'PUT',body:JSON.stringify(parsed.body)});}
