// The street-level viewer (web/live/street-view.js, docs/api/PROPERTY_CAPTURE.md "Looking
// around", EVAL_REPORT 126 and 127): its rules (web/live/property-model.js), the sample API's
// saved-view routes, the Property page's Street level tab and the "Check from the street"
// dialog of an outside row, as rendered in a VM. The viewer itself (the provider's script, the
// panorama, the map) runs only in a browser and is checked live with a real key (EVAL_REPORT
// 126.1 and 127).
const {test}=require('node:test');const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const WEB=path.join(__dirname,'..'),read=f=>fs.readFileSync(path.join(WEB,f),'utf8');
const A=require('../live/sample-api.js'),PM=require('../live/property-model.js');
const NOW=Date.parse('2026-11-23T20:00:00Z');
const KEY='AIzaTestBrowserKey_0123456789abcdefghijk';

/* ---------- the rules ---------- */
test('capabilities: the viewer only with a well-formed key; it alone opens the Property area',()=>{
 assert.deepEqual([PM.caps({street_view:true,street_view_key:KEY}).streetView,PM.caps({street_view:true,street_view_key:KEY}).streetViewKey],[true,KEY]);
 for(const body of [{},{street_view:true},{street_view:true,street_view_key:'short'},{street_view:true,street_view_key:KEY+'"><script>'},{street_view:'true',street_view_key:KEY},{street_view:false,street_view_key:KEY}])
  assert.equal(PM.caps(body).streetView,false,JSON.stringify(body));
 assert.equal(PM.caps({street_view:false,street_view_key:KEY}).streetViewKey,null);
 assert.equal(PM.anyProperty(PM.caps({street_view:true,street_view_key:KEY})),true);
 assert.equal(PM.anyProperty(PM.caps({})),false);
});
test('headings: normalised to [0, 360); the bearing to the house from the camera',()=>{
 assert.deepEqual([-10,0,359.999,360,720,-360,190.123,NaN,undefined].map(PM.normHeading),[350,0,0,0,0,0,190.12,0,0]);
 // From a point to one due north, east, south and west of it (about 11 m away).
 const [lat,lon]=[41.6,-93.6];
 assert.equal(PM.bearingDeg(lat,lon,lat+0.0001,lon),0);
 assert.equal(Math.round(PM.bearingDeg(lat,lon,lat,lon+0.0001)),90);
 assert.equal(PM.bearingDeg(lat,lon,lat-0.0001,lon),180);
 assert.equal(Math.round(PM.bearingDeg(lat,lon,lat,lon-0.0001)),270);
 // Equal steps of latitude and longitude are not north-east at 41.6 N: a degree of longitude
 // is cos(41.6) as long, so the bearing is atan(cos 41.6) = 36.79 degrees, not 45.
 const ne=PM.bearingDeg(lat,lon,lat+0.0001,lon+0.0001);assert.ok(Math.abs(ne-Math.atan(Math.cos(lat*Math.PI/180))*180/Math.PI)<0.01,String(ne));
});
test('distance from the pin: said only past the viewer’s own 150 m search',()=>{
 // A degree of a great circle on the mean radius is 2 pi 6,371,008.8 / 360 = 111,195.08 m;
 // half the world is pi times the radius (the asin guard keeps it finite).
 assert.ok(Math.abs(PM.distanceM(0,0,1,0)-111195.08)<0.01);
 assert.ok(Math.abs(PM.distanceM(0,0,0,1)-111195.08)<0.01);
 assert.ok(Math.abs(PM.distanceM(0,0,0,180)-Math.PI*6371008.8)<0.01);
 assert.equal(PM.distanceM(41.6,-93.6,41.6,-93.6),0);
 assert.deepEqual([NaN,0,100,150].map(PM.awayText),['','','','']);
 assert.equal(PM.awayText(151),'about 500 ft from the house');
 assert.equal(PM.awayText(1000),'about 3,300 ft from the house');
 assert.equal(PM.awayText(1609.344),'about 1 mile from the house');
 assert.equal(PM.awayText(2414),'about 1.5 miles from the house');
 assert.equal(PM.awayText(6.8e6),'about 4,225 miles from the house');
});
test('the body to save: clamped and normalised; a visitor’s photo or a bad id is not saved',()=>{
 assert.deepEqual(PM.streetViewBody('tu510ie_z4ptBZYo2BGEJg',{heading:-90.004,pitch:120},7,'  the  porch\n steps '),{pano_id:'tu510ie_z4ptBZYo2BGEJg',heading_deg:270,pitch_deg:90,zoom:5,note:'the porch steps'});
 assert.deepEqual(PM.streetViewBody('p',{heading:10,pitch:-3.333},1.2,'   '),{pano_id:'p',heading_deg:10,pitch_deg:-3.33,zoom:1.2,note:null});
 assert.equal(PM.streetViewBody('p',{},1,'x'.repeat(400)).note.length,300);
 for(const id of ['CIHM0ogKEICAgICE7ZqT0gE','AF1QipN3x','',null,'a b','a/b','x'.repeat(201)])assert.equal(PM.streetViewBody(id,{heading:0,pitch:0},1,null),null,String(id));
});
test('the small picture of a saved view: zoom as field of view, the address encoded, nothing without a key',()=>{
 assert.deepEqual([0,1,2,3,4,5,9,-1].map(PM.fovOfZoom),[120,90,45,23,11,10,10,120]);
 const url=new URL(PM.streetThumbUrl(KEY,{pano_id:'tu510ie_z4ptBZYo2BGEJg',heading_deg:359.999,pitch_deg:-4,zoom:2}));
 assert.equal(url.origin+url.pathname,'https://maps.googleapis.com/maps/api/streetview');
 assert.deepEqual(Object.fromEntries(url.searchParams),{size:'320x200',pano:'tu510ie_z4ptBZYo2BGEJg',heading:'0',pitch:'-4',fov:'45',return_error_code:'true',key:KEY});
 assert.equal(PM.streetThumbUrl(null,{pano_id:'p'}),null);assert.equal(PM.streetThumbUrl('bad key',{pano_id:'p'}),null);assert.equal(PM.streetThumbUrl(KEY,{}),null);
});
test('the panorama’s month in words',()=>{
 assert.deepEqual(['2019-05','2024-12','2019-13','2019-00','2019','',null].map(PM.monthText),['May 2019','December 2024',null,null,null,null,null]);
});

/* ---------- the sample API's routes ---------- */
function instance(){
 const a=A.create({state:'assets',now:()=>NOW,fetchAsset:p=>fs.readFileSync(path.join(WEB,p))}),P=`/v1/studies/${a.mainStudyId()}/property/street-views`;
 return {a,P,get:()=>a.call('GET',P),post:body=>a.call('POST',P,{body}),del:id=>a.call('DELETE',`${P}/${id}`)};
}
const good={pano_id:'tu510ie_z4ptBZYo2BGEJg',heading_deg:212.5,pitch_deg:4,zoom:1};
test('sample routes: save, list oldest first, remove; the same refusals as the API',async()=>{
 const x=instance();
 assert.deepEqual((await x.get()).body,{items:[],limit:20,enabled:false});
 const one=await x.post({...good,note:' Front porch '});assert.equal(one.status,201);assert.equal(one.body.note,'Front porch');
 const two=await x.post({...good,heading_deg:0});
 assert.deepEqual((await x.get()).body.items.map(v=>v.id),[one.body.id,two.body.id]);
 for(const bad of [{...good,heading_deg:360},{...good,pitch_deg:-91},{...good,zoom:6},{...good,pano_id:'a b'},{...good,note:''},{...good,extra:1},{heading_deg:0,pitch_deg:0,zoom:1}])
  assert.equal((await x.post(bad)).status,422,JSON.stringify(bad));
 const visitor=await x.post({...good,pano_id:'AF1QipXYZ'});assert.equal(visitor.status,422);assert.equal(visitor.body.code,'BASIS-CAPTURE-024');
 const left=await x.del(one.body.id);assert.equal(left.status,200);assert.deepEqual(left.body.items.map(v=>v.id),[two.body.id]);
 assert.equal((await x.del(one.body.id)).status,404);
 for(let i=0;i<19;i++)assert.equal((await x.post(good)).status,201);
 const full=await x.post(good);assert.equal(full.status,409);assert.equal(full.body.code,'BASIS-CAPTURE-023');
});

/* ---------- the panel as rendered ---------- */
async function boot({caps={property_capture:true,street_view:true,street_view_key:KEY},role='owner',variant}={}){
 const sample=A.create({state:'assets',now:()=>NOW,fetchAsset:p=>fs.readFileSync(path.join(WEB,p))});if(variant)sample._inst.propertyState=variant;
 const api=require('../live/api-client.js').createClient({baseUrl:sample.base,fetchImpl:(u,i)=>sample.fetch(u,i),getToken:async()=>'sample-token'});
 const study=await api.getStudy(sample.mainStudyId());
 const cache=new Map(),toasts=[],listeners={};
 const load=(key,fn)=>{if(cache.has(key))return cache.get(key);const e={done:false};cache.set(key,e);e.promise=Promise.resolve().then(fn).then(d=>{e.data=d;e.done=true},err=>{e.error=err;e.done=true});return e};
 const Live={api,caps:PM.caps(caps),state:{cache,studyId:study.id,study,docId:null},screens:{},actions:{},afterRender:[],load,
  invalidate:p=>{for(const k of [...cache.keys()])if(k.startsWith(p))cache.delete(k)},withStudy:fn=>fn(study),me:()=>({memberships:[{org_id:study.org_id,role}]}),
  route:(screen,id)=>`#${screen}${id?'/'+id:''}`,when:v=>v?String(v).slice(0,16):'—',loading:t=>`<div class="live-state">${t}</div>`,failed:e=>`<div role="alert">${e?.message}</div>`,
  render(){},screen:()=>'property',labelName:l=>String(l||''),guarded:async(name,fn)=>fn(),errorText:e=>e?.message||'',pendingCorrection:()=>null,studyTools:()=>'<section></section>'};
 const g={BASIS_CONFIG:{mode:'live'},BasisLive:Live,BasisPropertyModel:PM,BasisReasons:require('../live/review-reasons.js'),Intl,URL,URLSearchParams,Date,Promise,Map,Set,JSON,Math,Number,String,Array,Object,Boolean,RegExp,Error,encodeURIComponent,console,
  setTimeout:()=>0,clearTimeout(){},matchMedia:()=>({matches:false}),icon:()=>'<svg></svg>',heading:(t,d,a)=>`<h1>${t}</h1>${a||''}`,toast:t=>toasts.push(t),
  esc:s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
  document:{addEventListener:(n,fn)=>(listeners[n]||=[]).push(fn),querySelector:()=>null,querySelectorAll:()=>[],hidden:false,head:{appendChild(){throw new Error('no script is loaded in a test')}}}};
 g.globalThis=g;vm.createContext(g);vm.runInContext(read('live/property.js'),g);vm.runInContext(read('live/street-view.js'),g);
 async function page(){let html='';for(let i=0;i<8;i++){html=Live.screens.property();const open=[...cache.values()].filter(e=>!e.done);if(!open.length)break;await Promise.all(open.map(e=>e.promise))}return Live.screens.property()}
 return {Live,g,sample,study,cache,toasts,page,listeners};
}
const text=html=>html.replace(/<[^>]+>/g,' ').replace(/\s+/g,' ');
const look=x=>x.Live.actions['pa-view'](null,'street');

test('the Street level tab: one tab for the street, the viewer’s slots, the saved views, the picture kept with the study, no provider in Basis’s words',async()=>{
 const x=await boot();
 const first=await x.page();
 assert.equal((first.match(/data-value="street"/g)||[]).length,1,'one tab for the street');assert.doesNotMatch(first,/Look around|data-value="look"/);
 look(x);const html=await x.page(),t=text(html);
 assert.match(html,/aria-pressed="true" >Street level/);
 // The sample capture took no street picture: the viewer, and why no picture is kept.
 assert.doesNotMatch(html,/pa-kept|Street level: not available/);assert.match(t,/The property pictures include no street-level picture, so none is kept with the study\./);assert.doesNotMatch(t,/not available yet/);
 // With one, the live viewer comes first, then the one picture the capture stored.
 const cap=x.cache.get('property:'+x.study.id).data.capture;
 cap.views.push({...cap.views[0],id:'5a3f0011-0000-4000-8000-0000000000ff',kind:'street',label:'street-front',heading_deg:200});cap.notes=[];
 const kept=await x.page();
 assert.ok(kept.indexOf('data-sv-slot="pano"')>0&&kept.indexOf('data-sv-slot="pano"')<kept.indexOf('The picture kept with the study'),'the viewer, then the kept picture');
 assert.match(kept,/<section class="pa-kept"[^>]*>.*<figure class="pa-street">/s);assert.doesNotMatch(text(kept),/No street-level picture is kept/);
 assert.match(html,/data-sv-slot="pano"/);assert.match(html,/data-sv-slot="map"/);
 assert.match(t,/Opening the street view/);assert.match(t,/Saved views 0 of 20/);
 assert.match(t,/Turn to what matters/);assert.match(t,/never for measuring/);
 assert.doesNotMatch(t,/google|earth\b|bing/i,'no provider named in what the engineer reads');
 // The other views are still there.
 for(const chip of ['Close aerial','Four sides','Street level'])assert.match(t,new RegExp(chip));
});
test('the Street level tab without the viewer is what it was: the stored picture, or why there is none',async()=>{
 const x=await boot({caps:{property_capture:true}});look(x);let html=await x.page();
 assert.match(text(html),/Street level: not available/);assert.doesNotMatch(html,/data-sv-slot|pa-kept|Saved views|No street-level picture is kept/);
 const cap=x.cache.get('property:'+x.study.id).data.capture;
 cap.views.push({...cap.views[0],id:'5a3f0011-0000-4000-8000-0000000000ff',kind:'street',label:'street-front',heading_deg:200});
 html=await x.page();assert.match(html,/<figure class="pa-street">/);assert.match(text(html),/The front looking south/);assert.doesNotMatch(html,/data-sv-slot|pa-kept/);
});
test('saved views list with their live pictures, open and remove; a viewer gets neither save nor remove',async()=>{
 const x=await boot();
 const sid=x.study.id,post=b=>x.sample.call('POST',`/v1/studies/${sid}/property/street-views`,{body:b});
 await post({...good,note:'Front porch <b>'});await post({...good,heading_deg:90});
 look(x);const html=await x.page(),t=text(html);
 assert.match(t,/Saved views 2 of 20/);assert.match(t,/Front porch &lt;b&gt;/,'the note is escaped');
 assert.match(t,/Looking southwest/);assert.match(t,/Looking east/);assert.match(t,/Saved view/);
 assert.equal((html.match(/data-sv-thumb/g)||[]).length,2);
 assert.match(html,/src="https:\/\/maps\.googleapis\.com\/maps\/api\/streetview\?size=320x200&amp;pano=tu510ie_z4ptBZYo2BGEJg&amp;heading=212\.5/);
 assert.equal((html.match(/data-live="sv-remove"/g)||[]).length,2);
 assert.match(html,/data-live="sv-open"[^>]*disabled/,'opening waits for the viewer');
 const v=await boot({role:'viewer'});await v.sample.call('POST',`/v1/studies/${v.study.id}/property/street-views`,{body:good});
 look(v);const vh=await v.page();
 assert.doesNotMatch(vh,/sv-remove|data-sv-form/);assert.match(text(vh),/Saved views 1 of 20/);
});
test('a small picture that did not load is not asked for again this visit',async()=>{
 const x=await boot(),sid=x.study.id,post=b=>x.sample.call('POST',`/v1/studies/${sid}/property/street-views`,{body:b});
 const gone=(await post({...good,pano_id:'GONE',note:'gone'})).body,fine=(await post({...good,note:'fine'})).body;
 look(x);let html=await x.page();
 assert.match(html,new RegExp(`<img data-sv-thumb="${gone.id}" src="[^"]*pano=GONE`));assert.equal((html.match(/<img data-sv-thumb=/g)||[]).length,2);
 // The browser reports the picture's failure: the page's own handler runs.
 const handlers=[],img={dataset:{svThumb:gone.id},addEventListener:(n,fn)=>handlers.push(fn),closest:()=>null,remove(){}};
 x.g.document.querySelectorAll=sel=>sel==='img[data-sv-thumb]'?[img]:[];for(const f of x.Live.afterRender)f();
 assert.equal(handlers.length,1);handlers[0]();x.g.document.querySelectorAll=()=>[];
 html=await x.page();
 assert.doesNotMatch(html,/pano=GONE/,'not requested again');assert.match(html,/<span class="pa-look-gone">Picture not available<\/span>/);
 assert.match(html,new RegExp(`<img data-sv-thumb="${fine.id}"`),'the other picture is still drawn');
});
test('removing a view asks the API and refreshes the list',async()=>{
 const x=await boot(),sid=x.study.id;
 const saved=(await x.sample.call('POST',`/v1/studies/${sid}/property/street-views`,{body:good})).body;
 look(x);await x.page();
 await x.Live.actions['sv-remove'](null,saved.id);
 assert.deepEqual(x.toasts,['Saved view removed.']);
 assert.match(text(await x.page()),/Saved views 0 of 20/);
});
test('without the capability, or without a key, there is no tab; with no pin the panel says to place it',async()=>{
 for(const caps of [{property_capture:true},{property_capture:true,street_view:true},{property_capture:true,street_view:false,street_view_key:KEY}]){
  const x=await boot({caps});look(x);assert.doesNotMatch(await x.page(),/data-sv-slot|Saved views/,JSON.stringify(caps));
 }
 const only=await boot({caps:{street_view:true,street_view_key:KEY},variant:'nopin'});
 const t=text(await only.page());assert.match(t,/Street level/,'the viewer alone opens the Property area, with its tab');
 look(only);assert.match(text(await only.page()),/Place the pin on the house first/);
});

/* ---------- starting the viewer, with a stand-in for the viewer's library ---------- */
// The library's surface the page uses: the lookup service (callback form), the panorama, the
// map and its circle. `answers` scripts each lookup: 'fail' (an error status), 'none', or a
// panorama standing `northM` metres north of the pin.
function fakeViewer(x,answers){
 const pin=x.Live.propertyPin(x.study),calls=[],panos=[];let pos=null;
 const at=northM=>({lat:()=>pin.lat+northM/111195.08,lng:()=>pin.lon});
 class Service{getPanorama(req,cb){const a=answers.shift()??{northM:20};calls.push(req);
  if(a==='fail')cb(null,'UNKNOWN_ERROR');else if(a==='none')cb(null,'ZERO_RESULTS');
  else{const here=req.location?at(a.northM):pos;if(req.location)pos=here;cb({location:{pano:'P1',latLng:here},imageDate:'2025-08'},'OK')}}}
 class Panorama{constructor(el,o){this.o=o;this.id=o.pano;this.on={};panos.push(this)}addListener(n,fn){this.on[n]=fn}getPano(){return this.id}setPano(id){this.id=id}setPov(p){this.o.pov=p}setZoom(){}getPov(){return {heading:this.o.pov.heading,pitch:0}}getPosition(){return pos}getStatus(){return this.id==='GONE'?'ZERO_RESULTS':'OK'}getZoom(){return 1}}
 const libs={streetView:{StreetViewService:Service,StreetViewPanorama:Panorama,StreetViewSource:{GOOGLE:'google'},StreetViewPreference:{NEAREST:'nearest'}},
  maps:{Map:class{addListener(){}panTo(){}},Circle:class{}}};
 x.g.google={maps:{importLibrary:async n=>libs[n]}};
 const slot=()=>({appendChild(el){el.parentNode=this}});const slots={'[data-sv-slot="pano"]':slot(),'[data-sv-slot="map"]':slot(),'[data-sv-date]':{innerHTML:''}};
 x.g.document.querySelector=sel=>slots[sel]||null;x.g.document.createElement=()=>({className:'',parentNode:null});
 return {calls,pin,panos,slots};
}
const settle=async()=>{for(let i=0;i<20;i++)await new Promise(r=>setImmediate(r))};
const after=async x=>{for(const f of x.Live.afterRender)f();await settle()};
test('a start that fails offers Try again, which starts a fresh viewer; the date and distance read from the panorama',async()=>{
 const x=await boot();look(x);await x.page();
 const f=fakeViewer(x,['fail']);await after(x);
 let html=await x.page(),t=text(html);
 assert.match(t,/The street-level viewer is unavailable/);assert.match(t,/Try again; if it keeps failing/);
 assert.match(html,/data-live="sv-retry"/);assert.doesNotMatch(html,/data-sv-form/);
 x.Live.actions['sv-retry']();await after(x);
 html=await x.page();t=text(html);
 assert.doesNotMatch(t,/unavailable/);assert.match(html,/data-sv-form/,'the save form once the viewer is ready');
 assert.match(t,/Taken August 2025 · looking south/,'turned to the house, which is south of a panorama north of it');
 assert.doesNotMatch(t,/from the house/,'20 m away is not worth saying');
 assert.equal(f.calls.length,3,'the failed lookup, the new one at 50 m, the date of P1');
 // Turning repaints the direction in place, once per frame, without a render.
 const frames=[];x.g.requestAnimationFrame=fn=>frames.push(fn);const p=f.panos.at(-1);
 p.o.pov.heading=90;p.on.pov_changed();p.on.pov_changed();assert.equal(frames.length,1,'one repaint for a burst of turns');
 frames.shift()();assert.match(f.slots['[data-sv-date]'].innerHTML,/looking east/);
 p.o.pov.heading=270;p.on.pov_changed();frames.shift()();assert.match(f.slots['[data-sv-date]'].innerHTML,/looking west/);
 // A panorama farther out than the search reaches (a saved id elsewhere) says how far.
 const y=await boot();look(y);await y.page();fakeViewer(y,[{northM:5000}]);await after(y);
 assert.match(text(await y.page()),/Taken August 2025 · looking south · about 3.1 miles from the house/);
 // Nothing within 150 m: the plain answer, no button.
 const z=await boot();look(z);await z.page();fakeViewer(z,['none','none']);await after(z);
 const zh=await z.page();assert.match(text(zh),/No street-level imagery near the pin/);assert.doesNotMatch(zh,/sv-retry/);
});
test('a saved panorama no longer offered: the nearest opens looking the same way, and the notice lasts until the engineer walks on',async()=>{
 const x=await boot(),sid=x.study.id;
 const gone=(await x.sample.call('POST',`/v1/studies/${sid}/property/street-views`,{body:{...good,pano_id:'GONE',heading_deg:45}})).body;
 look(x);await x.page();const f=fakeViewer(x,[]);await after(x);const p=f.panos.at(-1);
 assert.match(await x.page(),/data-sv-form/,'ready');
 x.Live.actions['sv-open'](null,gone.id);assert.equal(p.getPano(),'GONE');
 p.on.status_changed();await settle();p.on.pano_changed();
 assert.equal(p.getPano(),'P1','the nearest panorama to the pin');assert.equal(p.getPov().heading,45,'looking the way the view was saved');
 const noticed=await x.page();assert.match(text(noticed),/no longer offered; the nearest one to the pin is shown, looking the same way/);
 assert.ok(noticed.indexOf('data-sv-notice')<noticed.indexOf('data-sv-slot="pano"'),'the notice above the picture, where the engineer is looking');
 // The viewer reports the dead id once more after the replacement (seen with the real viewer).
 p.setPano('GONE');p.on.pano_changed();p.setPano('P1');p.on.pano_changed();
 assert.match(text(await x.page()),/no longer offered/,'the dead id again is not walking on');
 p.setPano('P2');p.on.pano_changed();
 assert.doesNotMatch(text(await x.page()),/no longer offered/,'walking on clears it');
});

/* ---------- checking a row from the street (EVAL_REPORT 127) ---------- */
test('the rows offered: a component outside the building; the body carries the row’s label only when given',()=>{
 const room=t=>({room_type:t,name:t});
 assert.deepEqual([{label:'fence',room:room('exterior')},{label:'driveway',room:room('parking')},{label:'retaining_wall',room:null},{label:'sink',room:room('kitchen')},{label:null,room:null},{label:'',room:room('exterior')},null,undefined].map(PM.streetOffer),[true,true,true,false,false,false,false,false]);
 const pov={heading:10,pitch:0};
 assert.deepEqual(PM.streetViewBody('p',pov,1,'n','fence'),{pano_id:'p',heading_deg:10,pitch_deg:0,zoom:1,note:'n',label:'fence'});
 for(const none of [undefined,null,'',7])assert.equal('label' in PM.streetViewBody('p',pov,1,'n',none),false,String(none));
 const items=[{id:1,label:'fence'},{id:2,label:null},{id:3,label:'pool'},{id:4,label:'fence'},{id:5}];
 assert.deepEqual(PM.streetViewsFor(items,{label:'fence'}).map(v=>v.id),[1,4]);
 assert.deepEqual([PM.streetViewsFor(items,{label:null}),PM.streetViewsFor(null,{label:'fence'}),PM.streetViewsFor(items,null)],[[],[],[]],'a row without a label has no views; never the unlabelled ones');
});
test('sample routes: a view saved for a row keeps its label; a label no component carries is refused and nothing is written',async()=>{
 const x=instance();
 const plain=await x.post(good);assert.equal(plain.body.label,null);
 const row=await x.post({...good,label:'fence'});assert.equal(row.status,201);assert.equal(row.body.label,'fence');
 const unknown=await x.post({...good,label:'moat'});assert.equal(unknown.status,422);assert.equal(unknown.body.code,'BASIS-CAPTURE-025');
 for(const bad of ['',' ','x'.repeat(201),'two\nlines',7,{}])assert.equal((await x.post({...good,label:bad})).status,422,JSON.stringify(bad));
 assert.deepEqual((await x.get()).body.items.map(v=>v.label),[null,'fence']);
});
// Renders one of the module's pieces once everything it loads has arrived.
async function shown(x,fn){let html='';for(let i=0;i<8;i++){html=fn();const open=[...x.cache.values()].filter(e=>!e.done);if(!open.length)break;await Promise.all(open.map(e=>e.promise))}return fn()}
// The study's rows, loaded as the Assets pages load them (the same cache entry).
const rows=async x=>{const e=x.Live.load(`assets:${x.study.id}:${x.study.revision}`,()=>x.Live.api.assets(x.study.id,x.study.revision));await e.promise;return e.data.items};
const check=(x,a,view)=>x.Live.actions['sv-check'](view?{dataset:{view}}:{dataset:{}},a.id);
test('Check from the street: offered on outside rows only, and only with the viewer on',async()=>{
 const x=await boot(),items=await rows(x),fence=items.find(a=>a.label==='fence'),sink=items.find(a=>a.label==='sink'),structure=items.find(a=>!a.label);
 assert.match(x.Live.streetButton(x.study,fence),/data-live="sv-check" data-value="[^"]+">Check from the street/);
 for(const a of [sink,structure]){assert.equal(x.Live.streetButton(x.study,a),'');assert.equal(x.Live.streetRef(x.study,a),'');assert.equal(x.Live.streetTag(x.study,a),'')}
 // Asking for the dialog on a row that is not offered opens nothing.
 for(const a of [sink,structure]){check(x,a);assert.equal(x.Live.state.svDialog??null,null);assert.equal(await shown(x,()=>x.Live.streetDialog()),'')}
 const off=await boot({caps:{property_capture:true}}),f2=(await rows(off)).find(a=>a.label==='fence');
 assert.equal(off.Live.streetButton(off.study,f2),'');assert.equal(off.Live.streetRef(off.study,f2),'');assert.equal(off.Live.streetTag(off.study,f2),'');
 check(off,f2);assert.equal(off.Live.state.svDialog??null,null);assert.equal(off.Live.streetDialog(),'');
});
test('the dialog: the row’s name and quantity, the viewer, a form that saves for the row, and only the row’s saved views',async()=>{
 const x=await boot(),sid=x.study.id,items=await rows(x),fence=items.find(a=>a.label==='fence');
 const post=b=>x.sample.call('POST',`/v1/studies/${sid}/property/street-views`,{body:b});
 await post({...good,note:'The front'});await post({...good,heading_deg:90,note:'Fence along the east side',label:'fence'});await post({...good,note:'Pool gate',label:'pool'});
 check(x,fence);
 let html=await shown(x,()=>x.Live.streetDialog()),t=text(html);
 assert.match(html,/role="dialog" aria-modal="true" aria-labelledby="sv-dialog-title"/);
 assert.match(t,/Check fence from the street/);assert.match(t,/Exterior &amp; pool · Basis’s quantity 1 EA/);
 assert.match(html,/data-sv-slot="pano"/);assert.match(html,/data-sv-slot="map"/);assert.match(html,/data-live="sv-close"/);
 assert.match(t,/Saved for fence 1 here · 3 of 20 in the study/);assert.doesNotMatch(t,/outside rows of fence/,'one fence row: nothing shared');
 assert.match(t,/Fence along the east side/);assert.doesNotMatch(t,/The front|Pool gate/,'another row’s views, and the study’s unlabelled ones, are not this row’s');
 assert.doesNotMatch(t,/google|earth\b|bing/i);
 // Ready: the form names the row's label, and the submit sends it.
 const f=fakeViewer(x,[]);await after(x);
 html=await shown(x,()=>x.Live.streetDialog());
 assert.match(html,/<form class="pa-look-save" data-sv-form data-sv-label="fence">/);assert.match(html,/>Save for fence</);assert.match(html,/Note \(optional\) <input [^>]*placeholder="What it shows of the fence"/);
 const form={dataset:{svLabel:'fence'},elements:{note:{value:' gate  latch '}},closest:sel=>sel==='form[data-sv-form]'?form:null};
 let prevented=false;for(const fn of x.listeners.submit)fn({target:form,preventDefault(){prevented=true}});await settle();
 assert.equal(prevented,true);assert.deepEqual(x.toasts,['View saved for fence.']);
 const all=(await x.sample.call('GET',`/v1/studies/${sid}/property/street-views`)).body.items,last=all.at(-1);
 assert.deepEqual([last.label,last.note,last.pano_id],['fence','gate latch','P1']);
 assert.match(text(await shown(x,()=>x.Live.streetDialog())),/Saved for fence 2 here · 4 of 20 in the study/);
 // The same views on the asset page (each opens the dialog at that view), the tag on the list,
 // and "For fence" in the Property page's list of every saved view.
 const ref=await shown(x,()=>x.Live.streetRef(x.study,fence));
 assert.match(text(ref),/From the street/);assert.equal((ref.match(/data-live="sv-check"[^>]*data-view="/g)||[]).length,2);assert.doesNotMatch(ref,/Check from the street/);
 assert.match(x.Live.streetRef(x.study,fence,{button:true}),/Check from the street/);
 assert.match(x.Live.streetTag(x.study,fence),/title="2 views saved from the street for fence">From the street</);
 assert.equal(x.Live.streetTag(x.study,items.find(a=>a.label==='patio')),'','no view saved for the patio');
 assert.match(text(x.Live.streetRef(x.study,items.find(a=>a.label==='patio'))),/No view saved for patio yet/);
 look(x);const prop=text(await x.page());assert.match(prop,/Saved views 4 of 20/);assert.equal((prop.match(/For fence/g)||[]).length,2);assert.match(prop,/For pool/);
 // The plain form on the Property page still saves without a label.
 const plain={dataset:{},elements:{note:{value:''}},closest:sel=>sel==='form[data-sv-form]'?plain:null};
 for(const fn of x.listeners.submit)fn({target:plain,preventDefault(){}});await settle();
 assert.equal((await x.sample.call('GET',`/v1/studies/${sid}/property/street-views`)).body.items.at(-1).label,null);assert.equal(x.toasts.at(-1),'View saved.');
});
test('the dialog opened from a saved view shows that view once the viewer is ready; closing, Escape and leaving the Assets pages close it',async()=>{
 const x=await boot(),sid=x.study.id,fence=(await rows(x)).find(a=>a.label==='fence');
 const saved=(await x.sample.call('POST',`/v1/studies/${sid}/property/street-views`,{body:{...good,pano_id:'SAVED1',heading_deg:123,label:'fence'}})).body;
 x.Live.screen=()=>'asset-detail';
 check(x,fence,saved.id);assert.equal(x.Live.state.svDialog.openView,saved.id);
 assert.match(x.Live.state.svDialog.opener,new RegExp(`\\[data-view="${saved.id}"\\]$`));
 await shown(x,()=>x.Live.streetDialog());const f=fakeViewer(x,[]);await after(x);
 // The start is asynchronous: the render after it is ready applies the saved view.
 await shown(x,()=>x.Live.streetDialog());await after(x);const p=f.panos.at(-1);
 assert.equal(p.getPano(),'SAVED1');assert.equal(p.getPov().heading,123);assert.equal(x.Live.state.svDialog.openView,null,'once');
 x.Live.actions['sv-close']();assert.equal(x.Live.state.svDialog,null);assert.equal(x.Live.streetDialog(),'');
 // The button's own opener is the one without a view.
 check(x,fence);assert.match(x.Live.state.svDialog.opener,/:not\(\[data-view\]\)$/);
 let stopped=false;const key=(k,pd=()=>{})=>{for(const fn of x.listeners.keydown)fn({key:k,target:{closest:()=>null},preventDefault:pd,stopPropagation(){}})};key('a');assert.ok(x.Live.state.svDialog,'another key leaves it open');
 x.g.document.fullscreenElement={};key('Escape');assert.ok(x.Live.state.svDialog,'Escape in full screen only leaves full screen');
 x.g.document.fullscreenElement=null;key('Escape',()=>{stopped=true});assert.equal(x.Live.state.svDialog,null);assert.equal(stopped,true);
 // Leaving for another page, or another study, drops it before the next render.
 for(const [hash,stays] of [[`#asset-detail/${sid}/${fence.id}`,true],[`#asset-detail/${sid}`,true],[`#assets/${sid}`,true],[`#asset-detail/${sid}/another-row`,false],[`#property/${sid}`,false],['#assets/another-study',false],['',false]]){
  check(x,fence);x.g.location={hash};for(const fn of x.Live.beforeRender)fn();assert.equal(!!x.Live.state.svDialog,stays,hash);x.Live.state.svDialog=null;
 }
});
test('the viewer starts on the Assets pages only while the dialog is open; with no pin the dialog says where to place it; a viewer cannot save',async()=>{
 const x=await boot(),fence=(await rows(x)).find(a=>a.label==='fence');
 x.Live.screen=()=>'asset-detail';await x.page();
 const f=fakeViewer(x,[]);await after(x);assert.equal(f.panos.length,0,'no dialog, no viewer (a panorama is billed)');
 check(x,fence);await shown(x,()=>x.Live.streetDialog());await after(x);assert.equal(f.panos.length,1);
 const n=await boot({variant:'nopin'}),nf=(await rows(n)).find(a=>a.label==='fence');
 check(n,nf);const html=await shown(n,()=>n.Live.streetDialog());
 assert.match(text(html),/this study has no pin yet\. Place the pin on the Property page/);assert.match(html,new RegExp(`href="#property/${n.study.id}"`));assert.doesNotMatch(html,/data-sv-slot/);
 const v=await boot({role:'viewer'}),vf=(await rows(v)).find(a=>a.label==='fence');
 await v.sample.call('POST',`/v1/studies/${v.study.id}/property/street-views`,{body:{...good,label:'fence'}});
 check(v,vf);await shown(v,()=>v.Live.streetDialog());fakeViewer(v,[]);await after(v);
 const vh=await shown(v,()=>v.Live.streetDialog());assert.match(vh,/data-sv-slot="pano"/);assert.doesNotMatch(vh,/data-sv-form|sv-remove/);assert.match(text(vh),/Saved for fence 1 here/);
});

/* ---------- the Assets pages with the viewer module loaded ---------- */
// The Assets list (live/new-design.js) and the asset page (live/live-review.js) in a VM, with the
// measure tool and the viewer module beside them, as index.html loads them. `views` are the
// study's saved street views, already loaded.
async function bootAssets({state='assets',caps={property_capture:true,traced_measurement:true,street_view:true,street_view_key:KEY},views=[],module=true}={}){
 const sample=A.create({state,now:()=>NOW,fetchAsset:p=>fs.readFileSync(path.join(WEB,p))});
 const api=require('../live/api-client.js').createClient({baseUrl:sample.base,fetchImpl:(u,i)=>sample.fetch(u,i),getToken:async()=>'t'});
 const study=await api.getStudy(sample.mainStudyId()),assets=await api.assets(study.id,study.revision),prop=await api.request('GET',`/v1/studies/${study.id}/property`);
 const cache=new Map([[`assets:${study.id}:${study.revision}`,{done:true,data:assets}],['street-views:'+study.id,{done:true,data:{items:views,limit:20,enabled:true}}],['property:'+study.id,{done:true,data:prop}]]);
 const Live={api,caps:PM.caps(caps),gates:require('../live/gates.js'),STAGE:{},state:{cache,studyId:study.id,study,docId:null,corrections:{}},screens:{},actions:{},afterRender:[],beforeRender:[],
  load:(k,fn)=>cache.get(k)||(cache.set(k,{done:false,promise:new Promise(()=>{})}),cache.get(k)),invalidate(){},withStudy:fn=>fn(study),steps:()=>'',me:()=>({memberships:[]}),route:(s,id,doc)=>`#${s}/${id}${doc?'/'+doc:''}`,
  render(){},screen:()=>'assets',labelName:l=>String(l||'').replace(/_/g,' ').replace(/^./,c=>c.toUpperCase()),gateOpen:st=>study.current_stage===st&&study.status==='waiting_review',loading:()=>'',failed:()=>'',when:v=>String(v||''),
  pendingCorrection:()=>null,decisionBar:()=>'',photo:()=>'',ensureAssetsDraft(){},errorText:e=>e?.message||''};
 const g={BASIS_CONFIG:{mode:'live'},BasisLive:Live,BasisPropertyModel:PM,BasisReviewOrganization:require('../review-organization.js'),BasisResultView:require('../live/result-view.js'),BasisReport:require('../live/report.js'),BasisGates:require('../live/gates.js'),
  BasisAppraisalSource:require('../live/appraisal-source.js'),BasisApi:{newKey:()=>'k'},BasisManualAdd:require('../live/manual-add.js'),BasisVision:require('../vision-model.js'),RoomPresentation:require('../room-model.js'),BasisCitations:{list:()=>''},BasisReasons:require('../live/review-reasons.js'),
  Intl,URL,URLSearchParams,Date,Promise,Map,Set,JSON,Math,Number,String,Array,Object,Boolean,RegExp,Error,encodeURIComponent,decodeURIComponent,console,setTimeout:()=>0,clearTimeout(){},matchMedia:()=>({matches:false}),
  icon:()=>'',heading:t=>t,toast(){},modal(){},closeBtn:'',render(){},location:{hash:'#assets'},esc:s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
  root:{addEventListener(){},querySelector:()=>null,querySelectorAll:()=>[]},state:{screen:'assets'},document:{addEventListener(){},querySelector:()=>null,querySelectorAll:()=>[],getElementById:()=>null,documentElement:{classList:{toggle(){}}}},
  viewer(){},appraisal(){},rooms(){},assets(){},assetDetail(){},complete(){}};
 g.globalThis=g;vm.createContext(g);
 for(const f of ['live/live-review.js','live/new-design.js','live/property.js',...(module?['live/street-view.js']:[])])vm.runInContext(read(f),g);
 const detail=id=>{Live.state.docId=id;g.state.screen='asset-detail';return g.assetDetail()};
 return {g,Live,study,items:assets.items,list:()=>g.assets(),detail};
}
const rowOf=(html,label)=>html.split('<tr').find(r=>new RegExp(`>${label}</a>`).test(r))||'';
const view=(n,label)=>({id:`5a3f00ff-0000-4000-8000-00000000000${n}`,pano_id:'tu510ie_z4ptBZYo2BGEJg',heading_deg:90,pitch_deg:0,zoom:1,note:`view ${n}`,label,saved_by:'u',saved_at:'2026-12-06T10:00:00Z'});
test('the Assets list: a row with a saved street view carries the tag, which opens the dialog on the list; without the viewer the list is what it was',async()=>{
 const x=await bootAssets({views:[view(1,'fence'),view(2,'fence'),view(3,null)]}),fence=x.items.find(a=>a.label==='fence');
 let html=x.list();
 assert.equal((html.match(/class="nd-tag sv-tag"/g)||[]).length,1,'only the fence has views saved for it');
 assert.match(rowOf(html,'Fence'),new RegExp(`<button class="nd-tag sv-tag" type="button" data-live="sv-check" data-value="${fence.id}" title="2 views saved from the street for fence">From the street</button>`));
 assert.doesNotMatch(html,/sv-dialog/);
 x.Live.actions['sv-check']({dataset:{}},fence.id);html=x.list();
 assert.match(html,/<section class="mt-dialog sv-dialog" role="dialog"/);assert.match(text(html),/Check fence from the street/);assert.match(html,/data-sv-slot="pano"/);
 assert.equal((html.match(/data-live="sv-open"/g)||[]).length,2,'the row’s two views in the dialog');
 assert.doesNotMatch(html,/outside rows of fence/);
 x.Live.actions['sv-close']();assert.doesNotMatch(x.list(),/sv-dialog/);
 // Two outside rows of one component share its views: the tag on both, and the dialog says so.
 const twin={...fence,id:'5a3f00ff-0000-4000-8000-0000000000aa',room:{...fence.room,name:'Back yard'}},inside={...fence,id:'5a3f00ff-0000-4000-8000-0000000000ab',room:{id:'r',name:'Garage',room_type:'garage'}};
 x.items.push(twin,inside);html=x.list();
 assert.equal((html.match(/class="nd-tag sv-tag"/g)||[]).length,2,'both outside fence rows, not the one indoors');
 x.Live.actions['sv-check']({dataset:{}},twin.id);html=x.list();
 assert.match(text(html),/This study has 2 outside rows of fence; a view saved here is shown with each of them\./);assert.match(text(html),/Back yard/);
 x.Live.actions['sv-close']();
 // The viewer off, and the module not loaded at all, give the same list.
 const off=await bootAssets({caps:{property_capture:true,traced_measurement:true},views:[view(1,'fence')]}),none=await bootAssets({caps:{property_capture:true,traced_measurement:true},module:false});
 assert.equal(off.list(),none.list());assert.doesNotMatch(off.list(),/sv-tag|sv-check/);
});
test('the asset page: Check from the street beside Measure on an outside row, the row’s saved views beside the photo evidence, the dialog over the page',async()=>{
 const x=await bootAssets({views:[view(1,'fence'),view(3,null),view(4,'pool')]}),fence=x.items.find(a=>a.label==='fence'),sink=x.items.find(a=>a.label==='sink');
 let html=x.detail(fence.id);
 assert.equal((html.match(/data-live="sv-check"[^>]*>Check from the street/g)||[]).length,1,'one opener: the action row’s');
 assert.ok(html.indexOf('data-live="mt-open"')<html.indexOf('>Check from the street'),'after Measure');
 const ref=/<aside class="reference-panel">[\s\S]*<\/aside>/.exec(html)[0];
 assert.match(text(ref),/Photo evidence.*From the street Open this view: view 1 view 1/);assert.equal((ref.match(/data-view="/g)||[]).length,1);assert.doesNotMatch(ref,/view 3|view 4/);
 x.Live.actions['sv-check']({dataset:{view:view(1).id}},fence.id);html=x.detail(fence.id);
 assert.match(html,/<section class="mt-dialog sv-dialog" role="dialog"/);
 // An inside row has neither, with the viewer on.
 x.Live.actions['sv-close']();const inside=x.detail(sink.id);assert.doesNotMatch(inside,/sv-check|From the street|sv-dialog/);
 // After the review closed: no action row, so the opener sits with the saved views.
 const closed=await bootAssets({state:'unsigned',views:[view(1,'fence')]}),cf=closed.items.find(a=>a.label==='fence'),ch=closed.detail(cf.id);
 assert.doesNotMatch(ch,/data-live="edit-asset"/);assert.equal((ch.match(/data-live="sv-check"[^>]*>Check from the street/g)||[]).length,1);
 assert.match(/<aside class="reference-panel">[\s\S]*<\/aside>/.exec(ch)[0],/Check from the street/);
 // The viewer off: the page is what it was without the module.
 const off=await bootAssets({caps:{property_capture:true,traced_measurement:true}}),none=await bootAssets({caps:{property_capture:true,traced_measurement:true},module:false});
 assert.equal(off.detail(off.items.find(a=>a.label==='fence').id),none.detail(none.items.find(a=>a.label==='fence').id));
});
test('names: the viewer’s two boxes are labelled groups; a small picture’s button says what it opens in text, so a picture that did not load keeps its words in the name',async()=>{
 const x=await boot(),sid=x.study.id;
 await x.sample.call('POST',`/v1/studies/${sid}/property/street-views`,{body:{...good,note:'Front porch'}});
 look(x);const html=await x.page();
 assert.match(html,/<div class="pa-look-slot is-pano" data-sv-slot="pano" role="group" aria-label="Street-level view; drag to look around">/);
 assert.match(html,/<div class="pa-look-slot is-map" data-sv-slot="map" role="group" aria-label="Map: /);
 assert.match(html,/<button class="pa-look-thumb" data-live="sv-open"[^>]*><span class="sr-only">Open this view: Front porch<\/span><img /);
 assert.doesNotMatch(html,/pa-look-thumb[^>]*aria-label=/,'no aria-label to hide the visible words');
});
test('at the study’s limit of saved views the form says so where Save would be; one fewer and Save is back',async()=>{
 const x=await boot(),sid=x.study.id,P=`/v1/studies/${sid}/property/street-views`;
 for(let i=0;i<20;i++)assert.equal((await x.sample.call('POST',P,{body:good})).status,201);
 look(x);await x.page();fakeViewer(x,[]);await after(x);
 let html=await x.page();
 assert.doesNotMatch(html,/data-sv-form/);assert.match(text(html),/This study has 20 of 20 saved views\. Remove one you no longer need to save this one\./);
 const first=x.cache.get('street-views:'+sid).data.items[0].id;await x.Live.actions['sv-remove'](null,first);
 html=await x.page();assert.match(html,/data-sv-form/);assert.doesNotMatch(text(html),/20 of 20 saved views/);
});
