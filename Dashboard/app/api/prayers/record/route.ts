import {forwardMutation} from '@/lib/core-server';
import {prayerRecord} from '@/lib/personal-contracts';
export async function POST(request:Request){return forwardMutation(request,'/v1/prayers/record',prayerRecord);}
