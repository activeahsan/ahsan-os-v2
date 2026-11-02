'use client';
import {useEffect,useRef,useState} from 'react';
import {Area,AreaChart,CartesianGrid,Tooltip,XAxis,YAxis} from 'recharts';
export default function SignalChart({points,unit}:{points:Array<{date:string;value:number|null}>;unit:string}){
 const ref=useRef<HTMLDivElement>(null);const [size,setSize]=useState({width:0,height:0});
 useEffect(()=>{const element=ref.current;if(!element)return;const observer=new ResizeObserver(entries=>{const {width,height}=entries[0].contentRect;setSize({width:Math.floor(width),height:Math.floor(height)});});observer.observe(element);return()=>observer.disconnect();},[]);
 return <div ref={ref} className="cc-chart" role="img" aria-label={'Observed '+unit+' by operational date. Missing dates are gaps.'}>{size.width>0&&size.height>0&&<AreaChart width={size.width} height={size.height} data={points} margin={{top:16,right:16,left:0,bottom:8}}><CartesianGrid stroke="var(--cc-line)" vertical={false}/><XAxis dataKey="date" tickFormatter={v=>String(v).slice(5)} stroke="var(--cc-muted)" fontSize={12} axisLine={false} tickLine={false} minTickGap={26}/><YAxis stroke="var(--cc-muted)" fontSize={12} axisLine={false} tickLine={false} width={55}/><Tooltip contentStyle={{background:'var(--cc-surface)',border:'1px solid var(--cc-line)',borderRadius:12,color:'var(--cc-text)'}} formatter={v=>[v==null?'Unknown':String(v)+' '+unit,'Observed']}/><Area dataKey="value" type="linear" stroke="var(--cc-accent)" fill="var(--cc-accent)" fillOpacity={.1} strokeWidth={2.5} connectNulls={false} isAnimationActive={false}/></AreaChart>}</div>;
}
