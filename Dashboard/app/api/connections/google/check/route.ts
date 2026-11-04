import {proxyCore} from '@/lib/core-server';
export async function POST(){return proxyCore('/v1/connections/google/check',{method:'POST'});}
