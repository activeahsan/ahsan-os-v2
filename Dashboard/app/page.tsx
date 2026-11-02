import Dashboard from '@/components/command-center';
import {chatGPTSignInPath} from './chatgpt-auth';
import {getOwnerUser} from '@/lib/core-server';
import {readPreferences} from '@/db/preferences';
import {defaultPreferences} from '@/lib/widgets';
export const dynamic='force-dynamic';
export default async function Home(){
  const u=await getOwnerUser();
  const preferences=u ? await readPreferences(u.userId).catch(()=>defaultPreferences) : defaultPreferences;
  return <Dashboard signedIn={!!u} signInUrl={chatGPTSignInPath('/')} initialPreferences={preferences} displayName={u?.displayName ?? 'Ahsan'} />
}
