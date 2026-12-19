// Standalone TypeScript management client. Supply a scoped token at runtime.
export type JSONValue = null | boolean | number | string | JSONValue[] | {[key:string]:JSONValue};
export interface Release { id:string; app:string; name:string; status:string; version:number|null; base_version:number; }
export interface Job {done:boolean; ok:boolean; count:number; messages:string[]; result:JSONValue; error?:string;}
export class HoshikoClient {
  private base:string;
  constructor(baseUrl:string,private token:string){
    const url=new URL(baseUrl);
    if(!['http:','https:'].includes(url.protocol)||url.username||url.password||url.search||url.hash)throw new Error('Invalid admin URL');
    if(url.protocol!=='https:'&&!['localhost','127.0.0.1','[::1]'].includes(url.hostname))throw new Error('Use HTTPS remotely');
    this.base=baseUrl.replace(/\/$/,'');
  }
  private async request<T>(path:string,payload?:Record<string,JSONValue>):Promise<T>{
    const response=await fetch(this.base+path,{method:payload?'POST':'GET',redirect:'error',headers:{Authorization:`Bearer ${this.token}`,'Content-Type':'application/json'},...(payload?{body:JSON.stringify(payload)}:{})});
    if(!response.ok)throw new Error(`Hoshiko HTTP ${response.status}`);
    return await response.json() as T;
  }
  call<T=Record<string,JSONValue>>(feature:string,payload:Record<string,JSONValue>):Promise<T>{
    if(!['releases','catalog','explorer','resources','queues','cache','rpc','playground','previews','workflows','access','developer'].includes(feature))throw new Error('Unknown platform feature');
    return this.request<T>('/api/platform/'+feature,payload);
  }
  releases(app:string,limit=30,cursor?:string){return this.call<{items:Release[];cursor:string|null;has_more:boolean}>('releases',{app,action:'list',limit,...(cursor?{cursor}:{})});}
  release(app:string,id:string){return this.call<Release>('releases',{app,id,action:'get'});}
  createRelease(app:string,name:string,notes='',request_key?:string){return this.call<Release>('releases',{app,action:'create',name,notes,...(request_key?{request_key}:{})});}
  releaseOperation(app:string,id:string,action:'build'|'verify'|'promote'|'rollback',expected_version?:number){
    if(['promote','rollback'].includes(action)&&expected_version===undefined)throw new Error('expected_version required');
    return this.call<{job:string;release:string}>('releases',{app,id,action,...(expected_version!==undefined?{expected_version}:{})});
  }
  job(id:string,after=0){if(!/^[a-zA-Z0-9_-]{1,128}$/.test(id)||!Number.isInteger(after)||after<0)throw new Error('Invalid job selector');return this.request<Job>(`/api/jobs/${id}?after=${after}`);}
}
