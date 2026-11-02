import {json,proxyCoreRaw} from '@/lib/core-server';
export const dynamic='force-dynamic';
export async function GET(request:Request){const url=new URL(request.url);const from=url.searchParams.get('date_from');const to=url.searchParams.get('date_to');const format=url.searchParams.get('format')??'json';if(!from||!to||!/^\d{4}-\d{2}-\d{2}$/.test(from)||!/^\d{4}-\d{2}-\d{2}$/.test(to)||!['json','csv'].includes(format))return json({error:'Choose valid dates and format.'},422);return proxyCoreRaw(`/v1/privacy/export?date_from=${from}&date_to=${to}&format=${format}`);}
