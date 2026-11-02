'use client';
import {createContext,useContext,useEffect,useRef,useState,type ReactNode,type Dispatch,type SetStateAction} from 'react';

type DraftStore={values:Map<string,unknown>;dirty:Set<string>};
const Context=createContext<DraftStore|null>(null);
// Session memory only: no private text is written to localStorage or cookies.
export function DraftProvider({children}:{children:ReactNode}){
  const store=useRef<DraftStore>({values:new Map(),dirty:new Set()});
  useEffect(()=>{const warn=(event:BeforeUnloadEvent)=>{if(store.current.dirty.size){event.preventDefault();event.returnValue='';}};window.addEventListener('beforeunload',warn);return()=>window.removeEventListener('beforeunload',warn);},[]);
  return <Context.Provider value={store.current}>{children}</Context.Provider>;
}
export function useDraft<T>(key:string,initial:T):[T,Dispatch<SetStateAction<T>>,()=>void,()=>boolean]{
  const store=useContext(Context);
  const [value,setValue]=useState<T>(()=>store?.values.has(key)?store.values.get(key) as T:initial);
  const activeKey=useRef(key);
  useEffect(()=>{if(activeKey.current!==key){activeKey.current=key;setValue(store?.values.has(key)?store.values.get(key) as T:initial);}},[key,store]);
  const update:Dispatch<SetStateAction<T>>=next=>{const previous=store?.values.has(key)?store.values.get(key) as T:value;const result=typeof next==='function'?(next as (p:T)=>T)(previous):next;store?.values.set(key,result);store?.dirty.add(key);setValue(result);};
  const saved=()=>{store?.dirty.delete(key);};
  return [value,update,saved,()=>store?.dirty.has(key)??false];
}
