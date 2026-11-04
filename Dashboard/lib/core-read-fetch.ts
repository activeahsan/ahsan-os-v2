// Retry only read-only GETs. Never replay approvals, connector POST reads or writes.
export async function fetchCoreRead(url:string,init:RequestInit,request:typeof fetch=fetch){
 const attempts=(init.method??'GET').toUpperCase()==='GET'?2:1;
 for(let n=0;n<attempts;n++){
  try{
   const response=await request(url,{...init,signal:attempts===2?AbortSignal.timeout(7000):init.signal??AbortSignal.timeout(15000)});
   if(n+1<attempts&&[502,503,504].includes(response.status)){await response.body?.cancel();continue;}
   return response;
  }catch(error){if(n+1===attempts)throw error;}
 }
 throw new Error('Core read unavailable');
}
