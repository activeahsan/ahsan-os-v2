'use client';
import {Component,type ReactNode} from 'react';
import {CircleAlert,RefreshCw} from 'lucide-react';
import {label} from '@/lib/client';
import {useEvidence} from './evidence-context';
export function Empty({children}:{children:ReactNode}){return <div className="cc-empty">{children}</div>;}
export function Failure({error,retry}:{error:unknown;retry:()=>void}){return <div className="cc-failure" role="status"><CircleAlert size={20}/><p>{error instanceof Error?error.message:'This section is unavailable.'}</p><button className="cc-button" onClick={retry}><RefreshCw size={16}/>Try again</button></div>;}
export function Skeleton({height=300}:{height?:number}){return <div className="cc-skeleton" style={{minHeight:height}} aria-label="Loading"><span/><span/><span/></div>;}
const good=new Set(['connected','healthy','completed','confirmed','active','ready','calibrated','published_enriched','complete']);
const bad=new Set(['failed','error','expired','refuted','not_connected']);
export function Status({value}:{value:string}){return <span className={'cc-status '+(good.has(value)?'good':bad.has(value)?'bad':'neutral')}>{({published_quantitative:"Published from recorded data",published_enriched:"Published with context",closed:"Closed period",proposed:"Proposal",confirmed:"Confirmed",quantitative:"Recorded data"} as Record<string,string>)[value]??label(value)}</span>;}
export function Panel({title,aside,children,className=''}:{title:string;aside?:ReactNode;children:ReactNode;className?:string}){return <section className={'cc-panel '+className}><header><h2>{title}</h2>{aside}</header><div className="cc-panel-body">{children}</div></section>;}
export class Boundary extends Component<{children:ReactNode;onReset?:()=>void},{failed:boolean}>{state={failed:false};static getDerivedStateFromError(){return {failed:true};}render(){return this.state.failed?<Failure error={new Error('This section could not be displayed. Your saved data is unaffected.')} retry={()=>{this.setState({failed:false});this.props.onReset?.();}}/>:this.props.children;}}
export function EvidenceIds({ids,title,onOpen}:{ids:string[];title:string;onOpen?:(id:string)=>void}){const open=useEvidence();const handler=onOpen??open;return <div className="cc-evidence"><strong>{title} ({ids.length})</strong>{ids.length?<ul>{ids.map(id=><li key={id}>{handler?<button className="cc-link" onClick={()=>handler(id)}><code>{id}</code></button>:<code>{id}</code>}</li>)}</ul>:<p>No linked evidence recorded.</p>}</div>;}
