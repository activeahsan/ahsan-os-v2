// Loopback QA only. Production never imports this helper.
import http from 'node:http';
import {readFileSync} from 'node:fs';
const vars=Object.fromEntries(readFileSync(new URL('../.dev.vars',import.meta.url),'utf8').trim().split(/\r?\n/).map(line=>{const i=line.indexOf('=');return [line.slice(0,i),line.slice(i+1)];}));
if(vars.AHSAN_OWNER_EMAIL!=='seedy@sites.test'||vars.AHSAN_CORE_URL!=='http://127.0.0.1:4319'||vars.AHSAN_CORE_SERVICE_SECRET!=='local-qa-only')throw Error('Only the isolated in-memory repair fixture is permitted.');
const fixture=await fetch(vars.AHSAN_CORE_URL+'/healthz',{headers:{Authorization:'Bearer local-qa-only'}});
if(!fixture.ok)throw Error('Isolated fixture is unavailable.');
http.createServer(async(req,res)=>{
 try{
  let size=0;const parts=[];for await(const p of req){size+=p.length;if(size>16384){res.writeHead(413);res.end();return;}parts.push(p);}
  const headers={...req.headers,'oai-authenticated-user-id':'local_seedy','oai-authenticated-user-email':'seedy@sites.test'};delete headers.host;
  if(headers.origin==='http://127.0.0.1:4320')headers.origin='http://127.0.0.1:4318';
  const response=await fetch('http://127.0.0.1:4318'+req.url,{method:req.method,headers,body:parts.length?Buffer.concat(parts):undefined,redirect:'manual'});
  res.writeHead(response.status,Object.fromEntries([...response.headers].filter(([key])=>!['content-encoding','content-length','transfer-encoding'].includes(key))));
  res.end(Buffer.from(await response.arrayBuffer()));
 }catch{res.writeHead(503);res.end('Fixture preview unavailable.');}
}).listen(4320,'127.0.0.1',()=>console.log('Isolated fixture owner preview ready on http://127.0.0.1:4320'));
