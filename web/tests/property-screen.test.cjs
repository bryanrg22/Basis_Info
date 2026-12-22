// The Property area as rendered (web/live/property.js) on the sample API through the real API
// client, in a VM: what shows for each capability set (today's API: nothing), each capture
// state, the phone, the measurement it adds to the assets review, and the 412 and 429 answers.
// What a render does in a browser (layout, focus, pointer) is checked by the captures listed in
// web/DESIGN_NOTES.md, "Property".
const {test}=require('node:test');const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const WEB=path.join(__dirname,'..'),read=f=>fs.readFileSync(path.join(WEB,f),'utf8');
const A=require('../live/sample-api.js'),PM=require('../live/property-model.js'),PS=require('../live/sample-property.js');
const NOW=Date.parse('2026-11-23T20:00:00Z');

async function boot({caps={property_capture:true,public_geo:true,traced_measurement:true},variant,state='assets',narrow=false,intercept=null,docId=null}={}){
 const sample=A.create({state,now:()=>NOW,fetchAsset:p=>fs.readFileSync(path.join(WEB,p))});if(variant)sample._inst.propertyState=variant;
 const fetchImpl=async(url,init={})=>{if(intercept){const r=await intercept(new URL(String(url)).pathname,init);if(r)return r}return sample.fetch(url,init)};
 const api=require('../live/api-client.js').createClient({baseUrl:sample.base,fetchImpl,getToken:async()=>'sample-token'});
 const study=await api.getStudy(sample.mainStudyId());
 const cache=new Map(),added=[],toasts=[],listeners={};
 const load=(key,fn)=>{if(cache.has(key))return cache.get(key);const e={done:false};cache.set(key,e);e.promise=Promise.resolve().then(fn).then(d=>{e.data=d;e.done=true},err=>{e.error=err;e.done=true});return e};
 const Live={api,caps:{objectExclusion:true,...PM.caps(caps)},state:{cache,studyId:study.id,study,docId},screens:{},actions:{},afterRender:[],load,
  invalidate:p=>{for(const k of [...cache.keys()])if(k.startsWith(p))cache.delete(k)},withStudy:fn=>fn(study),me:()=>({memberships:[{org_id:study.org_id,role:'owner'}]}),
  route:(screen,id,doc)=>`#${screen}${id?'/'+id:''}${doc?'/'+doc:''}`,when:v=>v?String(v).slice(0,16):'—',loading:t=>`<div class="live-state">${t}</div>`,failed:e=>`<div role="alert">${e?.message}</div>`,
  render(){},screen:()=>'property',labelName:l=>String(l||'').replace(/_/g,' ').replace(/^./,c=>c.toUpperCase()),gateOpen:stage=>study.current_stage===stage&&study.status==='waiting_review',
  guarded:async(name,fn)=>fn(),errorText:e=>e?.message||'',addCorrection:(stage,c)=>added.push({stage,c}),pendingCorrection:()=>null,studyTools:s=>`<section class="study-tools"><a>History</a></section>`};
 const g={BASIS_CONFIG:{mode:'live'},BasisLive:Live,BasisPropertyModel:PM,BasisReasons:require('../live/review-reasons.js'),Intl,URL,Date,Promise,Map,Set,JSON,Math,Number,String,Array,Object,Boolean,RegExp,Error,encodeURIComponent,console,
  setTimeout:()=>0,clearTimeout(){},matchMedia:()=>({matches:narrow}),icon:()=>'<svg></svg>',heading:(t,d,a)=>`<h1>${t}</h1>${a||''}`,toast:t=>toasts.push(t),
  esc:s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
  document:{addEventListener:(n,fn)=>(listeners[n]||=[]).push(fn),querySelector:()=>null,querySelectorAll:()=>[],hidden:false}};
 g.globalThis=g;vm.createContext(g);vm.runInContext(read('live/property.js'),g);
 // Render until every load the page started has answered.
 async function page(fn=()=>Live.screens.property()){let html='';for(let i=0;i<8;i++){html=fn();const open=[...cache.values()].filter(e=>!e.done);if(!open.length)break;await Promise.all(open.map(e=>e.promise))}return fn()}
 return {Live,g,api,sample,study,cache,added,toasts,page,listeners};
}
const text=html=>html.replace(/<[^>]+>/g,' ').replace(/\s+/g,' ');

test('today’s API (no capabilities): no Property area, no card, no link, no Measure',async()=>{
 const x=await boot({caps:{}});
 assert.equal(x.Live.studyProperty(x.study),'');
 assert.match(text(await x.page()),/Property pictures are not available on this server/);
 assert.doesNotMatch(x.Live.studyTools(x.study),/Property/);
 assert.equal([...x.cache.keys()].filter(k=>k.startsWith('property')).length,0,'nothing is requested');
});
test('the default sample: the house question on the wide aerial, with the pin and the parcel drawn over it',async()=>{
 const x=await boot(),html=await x.page(),t=text(html);
 assert.match(t,/Is this the right house\?/);assert.match(t,/Yes, this is the house/);assert.match(t,/No, move the pin/);
 assert.match(t,/Nothing is measured on these pictures until the pin is confirmed/);
 assert.match(html,/data-pa-stage=/);assert.match(html,/class="pa-pin"/);assert.match(html,/class="pa-parcel "/);assert.match(html,/pa-parcel is-adjacent/);
 assert.match(html,/aria-pressed="true"[^>]*>Wide aerial/);
 for(const chip of ['Close aerial','Four sides','Street level','Public image'])assert.match(t,new RegExp(chip));
 assert.match(t,/Jun 18, 2026 · Trees in leaf · 24\.5 cm a pixel/);assert.match(t,/Aerial imagery viewed online; date as the imagery shows it/);
 assert.match(t,/Dated pictures newest first/);assert.match(t,/Suggested for measuring/);assert.match(t,/At placed in service/);assert.match(t,/2021 \(year only\)/);
 assert.match(t,/Public imagery by year/);assert.match(t,/For seeing, not measuring/);assert.match(t,/Sample state orthoimagery program \(synthetic image\)/);
 assert.match(t,/Lot area 15,156 SF/);assert.match(t,/Roof peak 29\.2 ft above the ground/);assert.match(t,/including the overhangs/);
 assert.match(t,/Before and after/);
 assert.doesNotMatch(html,/google|earth\b|bing/i,'no provider named');
 const card=x.Live.studyProperty(x.study);assert.match(text(card),/House not confirmed/);assert.match(text(card),/Is this the right house\?/);
 assert.match(x.Live.studyTools(x.study),/>Property</);
});
test('public records gathered around an earlier pin say so and offer to gather again',async()=>{
 // Live check 2026-11-24: after the pin moved, the public-records cards showed the old point's
 // results with no word that they were out of date (gatherStatus never set its stale field).
 const x=await boot({intercept:async(p,init)=>{
  if((init.method||'GET')!=='GET'||!p.endsWith('/property/public'))return null;
  const r=await x.sample.fetch(`${x.sample.base}${p.replace(/^\/v1/,'')}`,init),j=await r.json();j.gather={...j.gather,stale:true};
  return new Response(JSON.stringify(j),{status:200,headers:{'content-type':'application/json'}});
 }});
 const html=await x.page(),t=text(html);
 assert.match(t,/Public records · Gathered around an earlier pin/);
 assert.match(t,/The pin moved after these records were gathered/);
 assert.match(html,/data-live="pa-gather"[^>]*>[^<]*Gather the public records again|Gather the public records again/);
});
test('street level is not available, with the reason the capture gave; the four sides say they are not for measuring',async()=>{
 const x=await boot();await x.page();
 x.Live.actions['pa-view'](null,'street');assert.match(text(x.Live.screens.property()),/Street level: not available Street-level pictures are not available yet\./);
 x.Live.actions['pa-view'](null,'sides');const t=text(x.Live.screens.property());
 for(const side of ['South face','West face','North face','East face'])assert.match(t,new RegExp(side));assert.match(t,/not for measuring/);
});
test('the capture states in plain words: paused until a time, waiting its turn, running, failed with the code for support',async()=>{
 const paused=text(await (await boot({variant:'paused'})).page());
 assert.match(paused,/Property pictures · Paused Property pictures are paused until .+; they will resume on their own\./);assert.match(paused,/BASIS-CAPTURE-009/);
 assert.match(paused,/Showing the pictures taken .+ until the new ones are ready/);
 assert.match(text(await (await boot({variant:'waiting'})).page()),/Waiting its turn/);
 assert.match(text(await (await boot({variant:'running'})).page()),/Taking pictures .*usually ready within two minutes/);
 const failed=await (await boot({variant:'failed'})).page();
 assert.match(text(failed),/Not taken Taking the pictures took too long\. Take them again later\./);assert.match(failed,/data-live="pa-capture" data-value="force"/);
 const noplace=text(await (await boot({variant:'noplace'})).page());
 assert.match(noplace,/did not lead to a place/);assert.match(noplace,/Where is the property\?/);
 assert.match(await (await boot({variant:'nopin'})).page(),/data-pa-form="address"/);
});
test('public records only: no capture status and no street level; the public image is the stage',async()=>{
 const x=await boot({caps:{public_geo:true}}),t=text(await x.page());
 assert.doesNotMatch(t,/Property pictures ·|Street level|Take the pictures again/);assert.match(t,/Public image/);assert.match(t,/Lot area/);
});
test('measuring: the fence traced on the suggested view goes to the assets review’s corrections as a measurement',async()=>{
 const x=await boot({variant:'confirmed'}),items=(await x.api.assets(x.study.id,x.study.revision)).items,f=items.find(a=>a.label==='fence');
 x.Live.state.docId=f.id;let t=text(await x.page());
 assert.match(t,/Measure Fence/);assert.match(t,/Nov 20, 2025/,'the suggested (leaf-off) view');assert.match(t,/Nothing traced yet/);
 const u=x.Live.state.property[x.study.id],v=PM.viewsOf((await x.api.request('GET',`/v1/studies/${x.study.id}/property`)).capture).history.find(h=>h.id===u.trace.viewId);
 assert.equal(u.trace.unit,'LF');assert.equal(u.trace.tool,'line');
 u.trace.shapes=[{kind:'line',path:PS.SITE.fence.map(([e,n])=>[720+e/v.pixel_size_m,450-n/v.pixel_size_m])}];
 t=text(x.Live.screens.property());assert.match(t,/209\.97 LF/);assert.match(t,/Expected error up to 0\.26 %/);
 x.Live.actions['pa-trace-save']();
 assert.equal(x.added.length,1);const c=x.added[0].c;
 assert.deepEqual([x.added[0].stage,c.entity_type,c.entity_id],['assets_review','asset',f.id]);
 assert.equal(PM.measure(c.after.measurement).quantity,'209.97');assert.equal(c.after.measurement.image.captured_on,'2025-11-20');
 assert.ok(!('quantity' in c.after),'never with a typed quantity');
 t=text(x.Live.screens.property());assert.match(t,/Fence measured 209\.97 LF is in the assets review’s corrections/);assert.match(t,/No review flag: the picture is dated no later than a year after the placed-in-service date/);assert.doesNotMatch(t,/dated before the placed-in-service/);
});
test('measuring is refused where it must be: an unconfirmed pin, a closed review, a phone',async()=>{
 let x=await boot(),f=(await x.api.assets(x.study.id,x.study.revision)).items.find(a=>a.label==='fence');x.Live.state.docId=f.id;
 assert.match(text(await x.page()),/Confirm the pin first/);
 x=await boot({variant:'confirmed',narrow:true});x.Live.state.docId=f.id;
 assert.match(text(await x.page()),/Measuring needs a larger screen/);
 x=await boot({variant:'confirmed',state:'unsigned'});const g=(await x.api.assets(x.study.id,x.study.revision)).items.find(a=>a.label==='fence');x.Live.state.docId=g.id;
 assert.match(text(await x.page()),/The assets review is not open/);
});
test('a pin write that lost the race (412) reloads and says so; a capture refused with 429 waits the time the server gave',async()=>{
 const x=await boot({intercept:(p,init)=>init.method==='PUT'&&p.endsWith('/property/pin')?new Response(JSON.stringify({type:'https://basis.invalid/problems/precondition-failed',title:'Precondition Failed',status:412,detail:'stale',code:'BASIS-CAPTURE-016'}),{status:412,headers:{'content-type':'application/problem+json'}}):p.endsWith('/property/captures')&&init.method==='POST'?new Response(JSON.stringify({title:'Too Many Requests',status:429,detail:'slow down'}),{status:429,headers:{'content-type':'application/problem+json','Retry-After':'30'}}):null});
 await x.page();await x.Live.actions['pa-pin-confirm']();
 assert.match(x.toasts.at(-1),/Someone changed the pin since this page loaded/);
 assert.ok(![...x.cache.keys()].includes('property:'+x.study.id),'the property is read again');
 await x.page();await x.Live.actions['pa-capture'](null,'force');
 assert.match(x.toasts.at(-1),/Try again in 30 seconds/);
 assert.match(x.Live.screens.property(),/disabled>(?:<svg><\/svg>)?Take the pictures again \(in 30 s\)/);
});

/* ---------- found on live run 8 (a real study through the real API) ---------- */
test('no pin yet: the address is the appraisal’s, from the extracted fields when the study has no summary (the real API)',async()=>{
 const x=await boot({variant:'nopin'});
 delete x.study.summary;// GET /v1/studies/{id} has no `summary` (the sample's is a proposal)
 const fields=[['subject.property_address','12 Sample Way'],['subject.city','Ventura'],['subject.state','CA'],['subject.zip','93001']].map(([key,value_text])=>({key,value_text}));
 let asked=0;x.Live.api.fields=async()=>{asked++;return {items:fields}};
 const html=await x.page();
 assert.match(html,/id="pa-address"[^>]*value="12 Sample Way, Ventura, CA 93001"/,'the form is filled, for the engineer to check');
 assert.match(text(html),/12 Sample Way, Ventura, CA 93001 \(from the appraisal\)/);
 assert.equal(asked,1,'through the appraisal review’s cache: one request');
 let card='';for(let i=0;i<4;i++){card=x.Live.studyProperty(x.study);await Promise.all([...x.cache.values()].filter(e=>!e.done).map(e=>e.promise))}
 assert.match(text(card),/12 Sample Way, Ventura, CA 93001 From the appraisal\. Check it, and Basis takes dated pictures of the house\. Check the address/);assert.doesNotMatch(text(card),/Add the property/);
 // still reading the appraisal: nothing is asked, nothing is invented
 const early=await boot({variant:'nopin'});delete early.study.summary;early.study.current_stage='extracting';early.Live.api.fields=async()=>{throw new Error('not asked')};
 assert.match(await early.page(),/id="pa-address"[^>]*value=""/);
});

test('confirming the house starts the public records; a busy service does not block the confirmation',async()=>{
 const posts=[];
 const x=await boot({intercept:(p,init)=>{if(init.method==='POST'&&p.endsWith('/property/public'))posts.push(JSON.parse(init.body||'{}'));return null}});
 await x.page();await x.Live.actions['pa-pin-confirm']();
 assert.deepEqual(posts,[{}],'one gather, not forced: a recent one is kept');
 assert.match(x.toasts.at(-1),/House confirmed\. Gathering the public records \(parcel, lidar, imagery\) in the background\./);
 assert.equal((await x.api.request('GET',`/v1/studies/${x.study.id}/property`)).pin.confirmed,true);
 const busy=await boot({intercept:(p,init)=>init.method==='POST'&&p.endsWith('/property/public')?new Response(JSON.stringify({title:'Service Unavailable',status:503,detail:'busy'}),{status:503,headers:{'content-type':'application/problem+json','retry-after':'30'}}):null});
 await busy.page();await busy.Live.actions['pa-pin-confirm']();
 assert.match(busy.toasts.at(-1),/Pin confirmed: the pictures are of the right house\./);
 assert.equal((await busy.api.request('GET',`/v1/studies/${busy.study.id}/property`)).pin.confirmed,true,'the pin is confirmed all the same');
 // public records off: nothing is asked
 const off=[],none=await boot({caps:{property_capture:true,traced_measurement:true},intercept:(p,init)=>{if(init.method==='POST'&&p.endsWith('/property/public'))off.push(1);return null}});
 await none.page();await none.Live.actions['pa-pin-confirm']();assert.equal(off.length,0);
});

/* ---------- Change the address of a confirmed house (EVAL_REPORT 205) ---------- */
// The submit listener a browser calls, with the form the page rendered.
const submitAddress=(x,value)=>{const form={dataset:{paForm:'address'},elements:{address:{value}}},ev={target:{closest:sel=>sel==='form[data-pa-form]'?form:null},preventDefault(){},stopPropagation(){}};for(const fn of x.listeners.submit)fn(ev)};
const settle=()=>new Promise(r=>setImmediate(r));
// Every write the page sends, in order.
const writes=()=>{const sent=[];return {sent,intercept:(p,init)=>{if(init.method&&init.method!=='GET')sent.push({method:init.method,path:p.replace(/^.*\/property/,'/property'),body:init.body?JSON.parse(init.body):null,ifMatch:init.headers?.['If-Match']||null});return null}}};

test('a confirmed house offers Change the address to an engineer, with what it does; a viewer is not offered it',async()=>{
 const x=await boot({variant:'confirmed'}),html=await x.page(),t=text(html);
 assert.match(t,/The house/);assert.match(t,/Confirmed/);
 assert.match(html,/<details class="pa-more pa-change-address"><summary>Change the address<\/summary>/);
 assert.match(t,/Use this when the pictures show the wrong property\. Basis searches the new address, takes new pictures, and asks you to confirm the house again\. The public records are gathered again after that\./);
 assert.match(html,/data-pa-form="address"/);assert.match(html,/type="submit">Change the address and take new pictures<\/button>/);
 assert.match(html,/id="pa-address"[^>]*value="1200 Harbor Boulevard, Ventura, CA 93001"/,'the form starts from the address on record');
 assert.match(html,/data-live="pa-pin-move"/,'Move the pin stays');
 const v=await boot({variant:'confirmed'});v.Live.me=()=>({memberships:[{org_id:v.study.org_id,role:'viewer'}]});
 const vh=await v.page();assert.doesNotMatch(vh,/pa-change-address/);assert.doesNotMatch(vh,/data-pa-form="address"/);
});

test('the unconfirmed house keeps its own Change the address, worded as before',async()=>{
 const html=await (await boot()).page();
 assert.match(html,/<details class="pa-more"><summary>Change the address<\/summary><form class="pa-address-form"/);
 assert.match(html,/type="submit">Save the address<\/button>/);assert.doesNotMatch(html,/pa-change-address/);
 assert.doesNotMatch(html,/Change the address and take new pictures/);
});

test('a new address on a confirmed house: the pin is written with the address alone, pictures are taken, and the house is asked about again',async()=>{
 const w=writes(),x=await boot({variant:'confirmed',intercept:w.intercept});await x.page();
 const before=(await x.api.request('GET',`/v1/studies/${x.study.id}/property`)).pin;
 assert.equal(before.confirmed,true);assert.notEqual(before.lat,null);
 submitAddress(x,'  44 Other Road, Ojai, CA 93023 ');await settle();await settle();
 assert.deepEqual(w.sent.map(s=>[s.method,s.path]),[['PUT','/property/pin'],['POST','/property/captures']]);
 assert.deepEqual(w.sent[0].body,{address:'44 Other Road, Ojai, CA 93023'},'no point and no confirmation are sent: the server drops both');
 assert.equal(w.sent[0].ifMatch,`"${before.version}"`);
 assert.deepEqual(w.sent[1].body,{},'not forced: the pin is new, so the pictures are new');
 const after=(await x.api.request('GET',`/v1/studies/${x.study.id}/property`)).pin;
 assert.equal(after.address,'44 Other Road, Ojai, CA 93023');assert.equal(after.confirmed,false,'the old confirmation is gone');assert.equal(after.confirmed_at,null);
 assert.equal(after.version,before.version+1);
 const t=text(await x.page());assert.doesNotMatch(t,/The house Confirmed/);assert.doesNotMatch(t,/Change the address and take new pictures/);
});

test('the same address on a confirmed house changes nothing, however it is typed',async()=>{
 for(const typed of ['1200 Harbor Boulevard, Ventura, CA 93001','  1200 harbor boulevard,  ventura, ca 93001. ','1200 HARBOR BOULEVARD VENTURA CA 93001']){
  const w=writes(),x=await boot({variant:'confirmed',intercept:w.intercept});await x.page();
  const before=(await x.api.request('GET',`/v1/studies/${x.study.id}/property`)).pin;
  assert.ok(PM.sameAddress(before.address,typed),`the sample address is ${before.address}`);
  submitAddress(x,typed);await settle();await settle();
  assert.deepEqual(w.sent,[],`nothing is sent for ${JSON.stringify(typed)}`);
  assert.match(x.toasts.at(-1),/That is already the address of this study\. Nothing was changed\./);
  assert.deepEqual((await x.api.request('GET',`/v1/studies/${x.study.id}/property`)).pin,before,'the point and the confirmation stand');
 }
});

test('an unconfirmed pin saves its address as before (the same-address rule is the confirmed house’s only); an empty address is refused',async()=>{
 const w=writes(),x=await boot({intercept:w.intercept});await x.page();
 const before=(await x.api.request('GET',`/v1/studies/${x.study.id}/property`)).pin;assert.equal(before.confirmed,false);
 submitAddress(x,before.address);await settle();await settle();
 assert.deepEqual(w.sent.map(s=>[s.method,s.path,s.body]),[['PUT','/property/pin',{address:before.address}]],'as on main: the write is sent, no capture for an unchanged address');
 const e=writes(),y=await boot({variant:'confirmed',intercept:e.intercept});await y.page();
 submitAddress(y,'   ');await settle();assert.deepEqual(e.sent,[]);assert.match(y.toasts.at(-1),/Give the address\./);
});

test('a change that lost the race (412) takes no pictures and says so',async()=>{
 const posts=[];
 const x=await boot({variant:'confirmed',intercept:(p,init)=>{
  if(init.method==='PUT'&&p.endsWith('/property/pin'))return new Response(JSON.stringify({type:'https://basis.invalid/problems/precondition-failed',title:'Precondition Failed',status:412,detail:'changed',code:'BASIS-CAPTURE-016'}),{status:412,headers:{'content-type':'application/problem+json',etag:'"9"'}});
  if(init.method==='POST')posts.push(p);return null}});
 await x.page();submitAddress(x,'44 Other Road, Ojai, CA 93023');await settle();await settle();
 assert.deepEqual(posts,[],'no capture after a refused write');
 assert.match(x.toasts.at(-1),/Someone changed the pin since this page loaded/);
 assert.equal((await x.api.request('GET',`/v1/studies/${x.study.id}/property`)).pin.confirmed,true);
});

test('rows measured at the old address are named before the address is changed',async()=>{
 // The page's own asset list, with a measurement stored on chosen rows.
 async function bootWith(marks){
  const x=await boot({variant:'confirmed'}),real=x.Live.api.assets.bind(x.Live.api);
  x.Live.api.assets=async(...a)=>{const r=await real(...a),out=JSON.parse(JSON.stringify(r));let i=0;
   for(const it of out.items){if(!it.label||i>=marks.length)continue;const m=marks[i++];if(m)it.takeoff={...(it.takeoff||{}),inputs:{...(it.takeoff?.inputs||{}),measurement:m}}}
   x.marked=out.items.filter(it=>it.takeoff?.inputs?.measurement).map(it=>({label:it.label,space:it.takeoff.inputs.measurement.space}));return out};
  return x;
 }
 const lonlat={space:'lonlat',unit:'SF',shapes:[{kind:'area',ring:[[0,0],[1,0],[1,1]]}]},facade={space:'facade',unit:'SF',shapes:[{kind:'area',ring:[[0,0],[1,0],[1,1]]}]},plan={space:'image',unit:'SF',shapes:[{kind:'area',ring:[[0,0],[1,0],[1,1]]}]};
 const none=await bootWith([]),t0=text(await none.page());
 assert.match(t0,/Change the address/);assert.doesNotMatch(t0,/measured at this address/,'no row measured at the place: no warning');
 const one=await bootWith([lonlat]),t1=text(await one.page());
 assert.equal(one.marked.length,1);
 assert.match(t1,new RegExp(`One row was measured at this address: ${one.Live.labelName(one.marked[0].label)}\\. It keeps that quantity until you measure it again on the new pictures\\.`));
 const three=await bootWith([lonlat,plan,facade]),t3=text(await three.page());
 const named=three.marked.filter(m=>m.space!=='image').map(m=>three.Live.labelName(m.label));assert.equal(named.length,2);
 assert.match(t3,new RegExp(`2 rows were measured at this address: ${named.join(', ')}\\. They keep that quantity until you measure them again on the new pictures\\.`),'a trace on an uploaded plan does not depend on the address');
 // measuring switched off on the server: rows a draft measured are still named (the page reads the asset list either way)
 async function bootOff(marks){const x=await boot({variant:'confirmed',caps:{property_capture:true,public_geo:true}}),real=x.Live.api.assets.bind(x.Live.api);
  x.Live.api.assets=async(...a)=>{const out=JSON.parse(JSON.stringify(await real(...a)));const it=out.items.find(i=>i.label);it.takeoff={...(it.takeoff||{}),inputs:{...(it.takeoff?.inputs||{}),measurement:marks}};x.label=it.label;return out};return x}
 const off=await bootOff(lonlat),to=text(await off.page());assert.match(to,new RegExp(`One row was measured at this address: ${off.Live.labelName(off.label)}\\.`));
});
