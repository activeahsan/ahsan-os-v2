import {env} from 'cloudflare:workers';
import {defaultPreferences,normalizePreferences,type Preferences} from '@/lib/widgets';
export {normalizePreferences};
export async function readPreferences(userId:string):Promise<Preferences>{
  if(!env.DB)return {...defaultPreferences};
  const row=await env.DB.prepare('SELECT data, revision FROM profiles WHERE user_id = ?').bind(userId).first<{data:string;revision:number}>();
  if(!row)return {...defaultPreferences};
  try{return {...normalizePreferences(JSON.parse(row.data).dashboardPreferences),revision:row.revision};}catch{return {...defaultPreferences,revision:row.revision};}
}
export async function writePreferences(userId:string,next:Preferences):Promise<Preferences>{
  if(!env.DB)throw new Error('preferences_unavailable');
  const row=await env.DB.prepare('SELECT data, revision FROM profiles WHERE user_id = ?').bind(userId).first<{data:string;revision:number}>();
  if((row?.revision??0)!==next.revision)throw new Error('revision_conflict');
  let data:Record<string,unknown>={};try{data=row?JSON.parse(row.data):{};}catch{}
  const normalized=normalizePreferences(next);data.dashboardPreferences=normalized;
  const query=row?env.DB.prepare('UPDATE profiles SET data = ?, revision = revision + 1 WHERE user_id = ? AND revision = ?').bind(JSON.stringify(data),userId,next.revision):env.DB.prepare('INSERT INTO profiles (user_id,data,revision) VALUES (?,?,1) ON CONFLICT(user_id) DO NOTHING').bind(userId,JSON.stringify(data));
  const result=await query.run();if(result.meta.changes!==1)throw new Error('revision_conflict');
  return {...normalized,revision:next.revision+1};
}
