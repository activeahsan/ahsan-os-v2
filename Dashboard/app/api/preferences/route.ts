import {z} from 'zod';
import {getOwnerUser,json,readMutation} from '@/lib/core-server';
import {readPreferences,writePreferences,normalizePreferences} from '@/db/preferences';
const input=z.object({version:z.literal(2),theme:z.enum(['dark','light']),timeFormat:z.enum(['12h','24h']).optional(),hiddenWidgets:z.array(z.string().max(64)).max(7),widgetOrder:z.record(z.array(z.string().max(64)).max(7)),revision:z.number().int().nonnegative()}).strict();
export async function GET(){const user=await getOwnerUser();if(!user)return json({error:'Unauthorized'},401);try{return json(await readPreferences(user.userId));}catch{return json({error:'Preferences are unavailable.'},503);}}
export async function PUT(request:Request){const parsed=await readMutation(request,input);if(parsed.error)return parsed.error;const user=await getOwnerUser();if(!user)return json({error:'Unauthorized'},401);try{return json(await writePreferences(user.userId,normalizePreferences(parsed.body)));}catch(e){return json({error:e instanceof Error&&e.message==='revision_conflict'?'Preferences changed on another device.':'Preferences could not be saved.'},e instanceof Error&&e.message==='revision_conflict'?409:503);}}
