import {proxyCore} from '@/lib/core-server';
export async function GET(){return proxyCore('/v1/system/jobs?limit=50');}
