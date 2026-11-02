import {dashboardViews} from '@/lib/core';
import {json, proxyCore} from '@/lib/core-server';

export const dynamic = 'force-dynamic';

export async function GET(request: Request, context: {params: Promise<{view: string}>}) {
  const {view} = await context.params;
  if (!dashboardViews.includes(view as (typeof dashboardViews)[number])) {
    return json({error: 'Unknown dashboard view.'}, 404);
  }

  const days=new URL(request.url).searchParams.get('days');
  if(days&&!['7','30','90'].includes(days))return json({error:'Unsupported window'},422);
  return proxyCore(`/v1/dashboard/${view}${view==='trends'&&days?'?days='+days:''}`);
}
