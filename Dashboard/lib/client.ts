import {z} from 'zod';
import {useQuery} from '@tanstack/react-query';
import type {QueryClient} from '@tanstack/react-query';
export function refreshDashboard(client:QueryClient){return client.invalidateQueries({predicate:query=>typeof query.queryKey[0]==='string'&&String(query.queryKey[0]).startsWith('/api/')&&query.queryKey[0]!=='/api/preferences'});}
export class ApiError extends Error{constructor(message:string,public status:number){super(message);}}
export async function request<T>(path:string,schema:z.ZodType<T>,init:RequestInit={}){
  const response=await fetch(path,{...init,cache:'no-store',headers:{'Content-Type':'application/json',...init.headers}});
  const body:unknown=await response.json().catch(()=>null);
  if(!response.ok)throw new ApiError(body&&typeof body==='object'&&'error' in body&&typeof body.error==='string'?body.error:'The request could not be completed.',response.status);
  const parsed=schema.safeParse(body);if(!parsed.success)throw new ApiError('Unexpected data format. No substitute values were used.',502);
  return parsed.data;
}
export function useRead<T>(path:string,schema:z.ZodType<T>,enabled=true){return useQuery({queryKey:[path],enabled,queryFn:({signal})=>request(path,z.unknown(),{signal}),select:(body:unknown)=>{const parsed=schema.safeParse(body);if(!parsed.success)throw new ApiError('Unexpected data format. No substitute values were used.',502);return parsed.data;},staleTime:30000,gcTime:300000,refetchInterval:enabled?60000:false,refetchIntervalInBackground:false,retry:(count,error)=>count<1&&(!(error instanceof ApiError)||error.status>=500)});}
export const label=(value:string)=>value==='personal'?'Personal / No pillar':value.replace(/[._-]+/g,' ').replace(/\b\w/g,l=>l.toUpperCase());
export const formatNumber=(value:number|null|undefined,maximumFractionDigits=1)=>value==null?'Unknown':new Intl.NumberFormat('en-GB',{maximumFractionDigits}).format(value);
export function formatTime(value:string|null|undefined,timezone='Asia/Karachi',display?:'12h'|'24h'){if(!value)return 'Not recorded';try{const mode=display??(typeof window!=='undefined'&&new URLSearchParams(window.location.search).get('clock')==='24'?'24h':'12h');return new Intl.DateTimeFormat('en-US',{timeZone:timezone,day:'numeric',month:'short',hour:'numeric',minute:'2-digit',hourCycle:mode==='24h'?'h23':'h12'}).format(new Date(value));}catch{return 'Unknown time';}}
