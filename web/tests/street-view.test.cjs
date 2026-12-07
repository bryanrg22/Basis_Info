// "Look around", the street-level viewer on the Property page (web/live/street-view.js,
// docs/api/PROPERTY_CAPTURE.md "Looking around", EVAL_REPORT 126): its rules
// (web/live/property-model.js), the sample API's saved-view routes, and the panel as rendered in
// a VM. The viewer itself (the provider's script, the panorama, the map) runs only in a browser
// and is checked live with a real key (EVAL_REPORT 126).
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
const look=x=>x.Live.actions['pa-view'](null,'look');

test('the Look around tab: offered with the capability, the viewer’s slots, the saved views, no provider in Basis’s words',async()=>{
 const x=await boot();
 assert.match(text(await x.page()),/Look around/);
 look(x);const html=await x.page(),t=text(html);
 assert.match(html,/data-sv-slot="pano"/);assert.match(html,/data-sv-slot="map"/);
 assert.match(t,/Opening the street view/);assert.match(t,/Saved views 0 of 20/);
 assert.match(t,/Turn to what matters/);assert.match(t,/never for measuring/);
 assert.doesNotMatch(t,/google|earth\b|bing/i,'no provider named in what the engineer reads');
 // The other views are still there.
 for(const chip of ['Close aerial','Four sides','Street level'])assert.match(t,new RegExp(chip));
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
  const x=await boot({caps});assert.doesNotMatch(text(await x.page()),/Look around/,JSON.stringify(caps));
 }
 const only=await boot({caps:{street_view:true,street_view_key:KEY},variant:'nopin'});
 const t=text(await only.page());assert.match(t,/Look around/,'the viewer alone opens the Property area');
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
 assert.match(t,/Look around is unavailable/);assert.match(t,/Try again; if it keeps failing/);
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
 assert.match(text(await x.page()),/no longer offered; the nearest one to the pin is shown, looking the same way/);
 // The viewer reports the dead id once more after the replacement (seen with the real viewer).
 p.setPano('GONE');p.on.pano_changed();p.setPano('P1');p.on.pano_changed();
 assert.match(text(await x.page()),/no longer offered/,'the dead id again is not walking on');
 p.setPano('P2');p.on.pano_changed();
 assert.doesNotMatch(text(await x.page()),/no longer offered/,'walking on clears it');
});
