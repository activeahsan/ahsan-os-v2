// Loopback-only QA identity. Production never imports this helper.
import http from 'node:http';
http.createServer(async(req,res)=>{
  if(!['GET','HEAD'].includes(req.method)&&!req.url.startsWith('/api/assistant')&&!req.url.startsWith('/api/preferences')){res.writeHead(405,{'Content-Type':'application/json'});res.end(JSON.stringify({error:'This local preview is read-only. No real record was changed.'}));return;}
  const parts=[];for await(const p of req)parts.push(p);
  const headers={...req.headers,'oai-authenticated-user-id':'local_seedy','oai-authenticated-user-email':'seedy@sites.test'};delete headers.host;
  try{const response=await fetch('http://127.0.0.1:4318'+req.url,{method:req.method,headers,body:parts.length?Buffer.concat(parts):undefined,redirect:'manual'});res.writeHead(response.status,Object.fromEntries([...response.headers].filter(([key])=>!['content-encoding','content-length','transfer-encoding'].includes(key))));res.end(Buffer.from(await response.arrayBuffer()));}catch{res.writeHead(503);res.end('Local preview unavailable.');}
}).listen(4320,'127.0.0.1',()=>console.log('Read-only owner preview ready on http://127.0.0.1:4320'));
