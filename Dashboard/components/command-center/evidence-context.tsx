'use client';
import {createContext,lazy,Suspense,useContext,useState,type ReactNode} from 'react';
const EvidenceDrawer=lazy(()=>import('./records').then(module=>({default:module.EvidenceDrawer})));
const Context=createContext<((id:string)=>void)|undefined>(undefined);
export const useEvidence=()=>useContext(Context);
export function EvidenceProvider({children}:{children:ReactNode}){const [id,setId]=useState<string|null>(null);return <Context.Provider value={setId}>{children}<Suspense fallback={null}>{id&&<EvidenceDrawer eventId={id} onClose={()=>setId(null)}/>}</Suspense></Context.Provider>;}
