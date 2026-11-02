import {proxyCore} from '@/lib/core-server';
export const dynamic='force-dynamic';
export async function GET(){return proxyCore('/v1/capabilities');}
