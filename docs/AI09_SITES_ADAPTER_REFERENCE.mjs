// Local reference for the EXISTING owner-only Sites worker. Not deployed.
// Integrate only after the backend + private Site activation are approved.
const UID=/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const UID4=/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const SHA=/^[a-f0-9]{64}$/;const BEARER=/^logos_ai_[a-f0-9]{64}$/;
const MAX_JSON=768*1024,MAX_CONTENT=512*1024,MAX_RESPONSE=1024*1024;
const api='/api/integrations/logos/v1';
const obj=(properties,required=Object.keys(properties))=>({type:'object',properties,required,additionalProperties:false});
const STR=(maxLength)=>({type:'string',minLength:1,maxLength});
const U={type:'string',pattern:UID.source},U4={type:'string',pattern:UID4.source};
const V={type:'integer',minimum:0,maximum:2147483647};
const ro={readOnlyHint:true,openWorldHint:false,destructiveHint:false};
const write={readOnlyHint:false,openWorldHint:false,destructiveHint:false,idempotentHint:true};
export const logosTools=Object.freeze([
 {name:'get_site_info',description:'Проверить ограниченное подключение Logos, не изменяя статьи.',inputSchema:obj({}),annotations:ro},
 {name:'list_categories',description:'Получить имеющиеся рубрики Logos; новые не создаются.',inputSchema:obj({}),annotations:ro},
 {name:'get_draft',description:'Прочитать свой закрытый текстовый черновик по UUID. Не публикует и не читает чужие материалы.',inputSchema:obj({uid:U}),annotations:ro},
 {name:'create_draft',description:'Создать только закрытый текстовый черновик. Использовать стабильный UUIDv4; неизвестный результат повторять тем же UUID и тем же пакетом. Не публиковать.',inputSchema:obj({uid:U4,slug:STR(255),title:STR(255),content:STR(524288),category_id:U}),annotations:write},
 {name:'update_draft',description:'Сохранить текстовую редакцию своего закрытого черновика по ожидаемым версиям. При неизвестном результате повторить точный request_id и пакет; при конфликте сначала прочитать актуальный черновик. Не публиковать.',inputSchema:obj({uid:U,request_id:U4,expected_version:V,expected_state_version:V,title:STR(255),content:STR(524288),category_id:U}),annotations:write}
]);
const known=new Set(logosTools.map(t=>t.name));
const enc=new TextEncoder();
const outcome=(value,isError=false)=>({content:[{type:'text',text:JSON.stringify(value)}],...(isError?{isError:true}:{})});
const failure=(code,extra={})=>outcome({error:code,...extra},true);
const exact=(value,keys)=>value!==null&&typeof value==='object'&&!Array.isArray(value)&&Object.keys(value).length===keys.length&&keys.every(k=>Object.hasOwn(value,k));
const uid=v=>typeof v==='string'&&UID.test(v),uid4=v=>typeof v==='string'&&UID4.test(v);
// Match Python str.strip() used by _draft_title, including C0 separators
// and NEL, but NOT the ECMAScript-only BOM whitespace. Content is unchanged.
const canonicalTitle=v=>v.replace(/^[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+|[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/gu,'');
const unicode=v=>typeof v==='string'&&!v.includes('\0')&&!/[\ud800-\udfff]/u.test(v);
const title=v=>unicode(v)&&canonicalTitle(v).length>0&&[...canonicalTitle(v)].length<=255;
const content=v=>unicode(v)&&v.length>0&&enc.encode(v).length<=MAX_CONTENT;
const version=v=>Number.isSafeInteger(v)&&v>=0&&v<=2147483647;
async function digest(text){const bytes=await crypto.subtle.digest('SHA-256',enc.encode(text));return [...new Uint8Array(bytes)].map(v=>v.toString(16).padStart(2,'0')).join('')}
function configuration(env){
 // All values are server-only native environment/secret bindings. No defaults.
 if(!SHA.test(env?.LOGOS_SITES_OWNER_SHA256||'')||!BEARER.test(env?.LOGOS_API_TOKEN||''))return null;
 try{const source=env.LOGOS_API_ORIGIN;if(typeof source!=='string')return null;const u=new URL(source);
  if(u.protocol!=='https:'||u.username||u.password||u.port||u.pathname!=='/'||u.search||u.hash||u.origin!==source)return null;
  return {origin:u.origin,token:env.LOGOS_API_TOKEN,ownerHash:env.LOGOS_SITES_OWNER_SHA256};
 }catch{return null;}
}
function plan(name,args){
 if(name==='get_site_info'||name==='list_categories'){if(!exact(args,[]))return null;return {method:'GET',path:name==='get_site_info'?'/site-info':'/categories'};}
 if(name==='get_draft'){if(!exact(args,['uid'])||!uid(args.uid))return null;return {method:'GET',path:'/drafts/'+args.uid};}
 if(name==='create_draft'){
  if(!exact(args,['uid','slug','title','content','category_id'])||!uid4(args.uid)||typeof args.slug!=='string'||args.slug.length>255||!/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(args.slug)||!title(args.title)||!content(args.content)||!uid(args.category_id))return null;
  return {method:'POST',path:'/drafts',body:args};
 }
 if(name==='update_draft'){
  if(!exact(args,['uid','request_id','expected_version','expected_state_version','title','content','category_id'])||!uid(args.uid)||!uid4(args.request_id)||!version(args.expected_version)||!version(args.expected_state_version)||!title(args.title)||!content(args.content)||!uid(args.category_id))return null;
  const {uid:identity,...body}=args;return {method:'PUT',path:'/drafts/'+identity,body};
 }
 return null;
}
async function boundedJSON(response){
 const size=response.headers.get('content-length');if(size!==null&&(!/^\d+$/.test(size)||Number(size)>MAX_RESPONSE))throw Error();
 if(!(response.headers.get('content-type')||'').startsWith('application/json'))throw Error();
 const reader=response.body?.getReader();if(!reader)throw Error();const decoder=new TextDecoder('utf-8',{fatal:true});let text='',n=0;
 try{for(;;){const r=await reader.read();if(r.done)break;n+=r.value.length;if(n>MAX_RESPONSE)throw Error();text+=decoder.decode(r.value,{stream:true});}text+=decoder.decode();return JSON.parse(text);}finally{await reader.cancel().catch(()=>{});}
}
function clean(name,value,args){
 if(name==='get_site_info'){
  if(!exact(value,['site_key','site_name','client','mode','expires_at','actions'])||value.site_key!=='logos'||typeof value.site_name!=='string'||value.site_name.length>80||value.client!=='sites-personal'||!['read','drafts'].includes(value.mode)||!Number.isFinite(Date.parse(value.expires_at))||!Array.isArray(value.actions)||value.actions.some(n=>!known.has(n)))throw Error();return value;
 }
 if(name==='list_categories'){
  if(!exact(value,['items'])||!Array.isArray(value.items)||value.items.length>1000||!value.items.every(i=>exact(i,['id','title','slug','parent_id','is_visible'])&&uid(i.id)&&typeof i.title==='string'&&typeof i.slug==='string'&&(i.parent_id===null||uid(i.parent_id))&&typeof i.is_visible==='boolean'))throw Error();return value;
 }
 if(!exact(value,['publication_id','version','state_version','title','content','category_id','status'])||value.publication_id!==args.uid||!version(value.version)||!version(value.state_version)||typeof value.title!=='string'||typeof value.content!=='string'||enc.encode(value.content).length>MAX_CONTENT||!(value.category_id===null||uid(value.category_id))||value.status!=='draft')throw Error();
 // A successful HTTP status is not a trusted write receipt by itself. The
 // exact stored title/body/category must match this request. Initial creation
 // and replay can only return v1/state0. save_draft either leaves an exact
 // no-op at the expected version or increments it once, never the state.
 if(name==='create_draft'||name==='update_draft'){
  if(value.title!==canonicalTitle(args.title)||value.content!==args.content||value.category_id!==args.category_id)throw Error();
  if(name==='create_draft'&&(value.version!==1||value.state_version!==0))throw Error();
  if(name==='update_draft'&&(value.state_version!==args.expected_state_version||!(value.version===args.expected_version||value.version===args.expected_version+1)))throw Error();
 }
 return value;
}
const errors=new Set(['authorization_required','scope_denied','transport_denied','grant_limit','draft_conflict','draft_unsupported','not_found','invalid_request','unavailable','rate_limit','busy']);
const knownStatus={authorization_required:[401],scope_denied:[403],transport_denied:[403],grant_limit:[429],draft_conflict:[409],draft_unsupported:[409],not_found:[404],invalid_request:[415,422],rate_limit:[429],busy:[429]};
// Never retry a write automatically or emit a new UUID. Return only the
// original identity and instruction to retain the exact original arguments.
const uncertain=(name,args)=>failure('outcome_uncertain',{retry_same_request:true,uid:args.uid,...(name==='update_draft'?{request_id:args.request_id}:{})});
// userId is supplied only by the existing Sites runtime request header,
// never by params.arguments. Existing private Site/App/plugin IDs are retained.
export async function callLogos(name,args,userId,env,fetchImpl=fetch){
 const config=configuration(env);if(!config)return failure('connection_not_configured');
 if(typeof userId!=='string'||!userId||userId.length>512||await digest(userId)!==config.ownerHash)return failure('identity_denied');
 const request=plan(name,args);if(!request)return failure('invalid_arguments');
 const mutation=name==='create_draft'||name==='update_draft';
 const headers={'Authorization':'Bearer '+config.token,'Accept':'application/json'};let body;
 if(request.body){body=JSON.stringify(request.body);if(enc.encode(body).length>MAX_JSON)return failure('size_limit');headers['Content-Type']='application/json';}
 try{
  const response=await fetchImpl(config.origin+api+request.path,{method:request.method,headers,body,redirect:'error',signal:AbortSignal.timeout(10000),cache:'no-store'});
  const value=await boundedJSON(response);
  if(!response.ok){const code=errors.has(value?.code)?value.code:'request_failed';if(mutation&&!knownStatus[code]?.includes(response.status))return uncertain(name,args);const current=code==='draft_conflict'&&version(value?.current_version)?{current_version:value.current_version}:{};return failure(code,{status:response.status,...current});}
  if(response.status!==200&&!(name==='create_draft'&&response.status===201))return mutation?uncertain(name,args):failure('invalid_response');
  return outcome(clean(name,value,args));
 }catch{return mutation?uncertain(name,args):failure('connection_or_response_failed');}
}
