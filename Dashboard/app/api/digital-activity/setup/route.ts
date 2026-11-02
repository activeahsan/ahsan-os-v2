import {proxyCoreRaw} from '@/lib/core-server';
export async function GET(){return proxyCoreRaw('/v1/digital-activity/installer');}
