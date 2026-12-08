// The sample's street-level switch (&street=, live/sample-street-view.js) and its outside photo
// groups (&outside=groups, live/sample-api.js): mock mode only, so the street screens can be
// seen without the provider's viewer, a key or any real imagery.
const {test}=require('node:test');const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const WEB=path.join(__dirname,'..'),read=f=>fs.readFileSync(path.join(WEB,f),'utf8');
const A=require('../live/sample-api.js'),PM=require('../live/property-model.js'),SP=require('../live/sample-property.js');
const NOW=Date.parse('2026-11-23T20:00:00Z');
const make=o=>A.create({state:'assets',now:()=>NOW,fetchAsset:p=>fs.readFileSync(path.join(WEB,p)),...o});

test('capabilities: the viewer only with &street=, and its key is a placeholder of no service',async()=>{
 for(const street of [undefined,'off','yes',''])assert.equal(PM.caps((await make({street}).call('GET','/v1/capabilities')).body).streetView,false,String(street));
 for(const street of ['on','several','full','gone','fail']){
  const body=(await make({street}).call('GET','/v1/capabilities')).body,c=PM.caps(body);
  assert.equal(c.streetView,true,street);
  assert.equal(body.street_view_key,'sample-stand-in-placeholder-0');assert.doesNotMatch(body.street_view_key,/^AIza/);
 }
});
test('the saved views each variant starts with, and enabled says the viewer is on',async()=>{
 const list=async street=>{const a=make({street});return (await a.call('GET',`/v1/studies/${a.mainStudyId()}/property/street-views`)).body};
 assert.deepEqual(await list(undefined),{items:[],limit:20,enabled:false});
 assert.deepEqual([(await list('on')).items.length,(await list('several')).items.length,(await list('full')).items.length,(await list('gone')).items.length,(await list('fail')).items.length],[0,5,20,3,0]);
 assert.equal((await list('on')).enabled,true);
 const several=(await list('several')).items;
 assert.deepEqual(several.filter(v=>v.label==='fence').map(v=>v.note),['Back fence along the west lot line','Side gate in the fence']);
 assert.equal((await list('gone')).items.filter(v=>v.pano_id==='SAMPLE_GONE').length,1);
 // Each seeded view is one the API would accept as sent.
 for(const v of (await list('full')).items){const b=PM.streetViewBody(v.pano_id,{heading:v.heading_deg,pitch:v.pitch_deg},v.zoom,v.note,v.label);assert.ok(b,v.id);assert.equal(b.heading_deg,v.heading_deg)}
 // The limit is the API's: a twenty-first view is refused.
 const a=make({street:'full'});const r=await a.call('POST',`/v1/studies/${a.mainStudyId()}/property/street-views`,{body:{pano_id:'SAMPLE_PANO_C',heading_deg:0,pitch_deg:0,zoom:1}});
 assert.equal(r.status,409);assert.equal(r.body.code,'BASIS-CAPTURE-023');
});
test('&outside=groups: three more outside groups, so one label is seen in several of them',async()=>{
 const rows=async o=>{const a=make(o),id=a.mainStudyId(),s=(await a.call('GET',`/v1/studies/${id}`)).body;return (await a.call('GET',`/v1/studies/${id}/assets`,{query:{revision:s.revision,limit:500}})).body.items};
 const plain=await rows({}),groups=await rows({outside:'groups'});
 const outside=r=>r.filter(PM.streetOffer),by=r=>outside(r).reduce((m,x)=>({...m,[x.label]:(m[x.label]||0)+1}),{});
 assert.deepEqual(by(plain),{pool:1,patio:1,landscaping:1,outdoor_lighting:1,security_system:1,fence:1,porch:1});
 const g=by(groups);assert.equal(g.fence,3);assert.equal(g.driveway,3);assert.equal(g.window,3);assert.equal(g.ac_condenser,2);
 assert.deepEqual([...new Set(outside(groups).map(x=>x.room.name))],['Exterior & pool','Street','Front yard','Side yard']);
 // The rows the plain sample has are unchanged.
 const key=x=>`${x.room?.name}|${x.label}|${x.takeoff.quantity}|${x.cost.total}`;
 const extra=new Set(['Street','Front yard','Side yard']);
 assert.deepEqual(groups.filter(x=>x.room&&!extra.has(x.room.name)).map(key),plain.filter(x=>x.room).map(key));
 // A driveway is waiting for its measurement, as a fence is.
 for(const d of groups.filter(x=>x.label==='driveway')){assert.equal(d.cost.total,null);assert.deepEqual(d.review_reasons,['cross:COST_NEEDS_QUANTITY'])}
});

/* ---------- the stand-in library, in a VM with a small DOM ---------- */
function el(tag='div'){const e={tag,children:[],classList:{add(){}},style:{},dataset:{},innerHTML:'',listeners:{},clientWidth:900,clientHeight:420,
 addEventListener(n,fn){(this.listeners[n]||=[]).push(fn)},querySelector(sel){const m=/\[data-walk="(-?1)"\]/.exec(sel);if(m){this._walk||={};return this._walk[m[1]]||=Object.assign(el('button'),{disabled:false})}if(sel==='[data-standin-pic]'||sel==='[data-standin-map]')return this._pic||=el();return null},
 querySelectorAll(sel){return sel==='[data-walk]'?Object.entries(this._walk||{}).map(([k,b])=>Object.assign(b,{dataset:{walk:k}})):[]},getBoundingClientRect:()=>({left:0,top:0,width:900,height:420}),setPointerCapture(){}};return e}
function standIn(search){
 const g={location:{search},URLSearchParams,setTimeout:(fn)=>{fn();return 0},encodeURIComponent,Math,Number,String,Array,Object,Error,Promise,Map,
  BasisPropertySample:SP,document:{createElement:()=>({}),head:{appendChild(){}},querySelectorAll:()=>[]}};
 g.globalThis=g;vm.createContext(g);vm.runInContext(read('live/sample-street-view.js'),g);return g;
}
test('the stand-in: nothing outside mock mode or without the switch',()=>{
 for(const search of ['?mode=live','?mode=live&street=on','?api=sample','?api=sample&street=maybe']){const g=standIn(search);assert.equal(g.google,undefined,search);assert.equal(g.BasisStreetStandIn,undefined,search)}
});
test('the stand-in answers the lookups the page makes: the panorama nearest the pin, within the radius',async()=>{
 const g=standIn('?api=sample&street=several'),sv=await g.google.maps.importLibrary('streetView'),svc=new sv.StreetViewService();
 const ask=req=>new Promise(r=>svc.getPanorama(req,(d,status)=>r({d,status})));
 const pin={lat:SP.HOUSE.lat,lng:SP.HOUSE.lon};
 // The street is 29.2 m south of the house: nothing within 20 m, the centre panorama within 50.
 assert.equal((await ask({location:pin,radius:20})).status,'ZERO_RESULTS');
 const near=await ask({location:pin,radius:50});assert.equal(near.status,'OK');assert.equal(near.d.location.pano,'SAMPLE_PANO_C');
 assert.ok(near.d.location.latLng.lat()<pin.lat,'south of the pin');
 assert.equal(PM.monthText((await ask({pano:'SAMPLE_PANO_E2'})).d.imageDate),'October 2021');
 assert.equal((await ask({pano:'SAMPLE_GONE'})).status,'ZERO_RESULTS','a panorama no longer offered');
 // The bearing from the panorama to the house is north, as the page turns it.
 assert.ok(PM.bearingDeg(near.d.location.latLng.lat(),near.d.location.latLng.lng(),pin.lat,pin.lng)>340||PM.bearingDeg(near.d.location.latLng.lat(),near.d.location.latLng.lng(),pin.lat,pin.lng)<20);
});
test('the stand-in panorama: draws the site, turns, walks, and reports a panorama no longer offered',async()=>{
 const g=standIn('?api=sample&street=gone'),sv=await g.google.maps.importLibrary('streetView'),maps=await g.google.maps.importLibrary('maps');
 const pe=el(),me=el(),pano=new sv.StreetViewPanorama(pe,{pano:'SAMPLE_PANO_C',pov:{heading:0,pitch:0},zoom:1});
 const map=new maps.Map(me,{streetView:pano});new maps.Circle({map,center:{lat:SP.HOUSE.lat,lng:SP.HOUSE.lon},radius:3,strokeColor:'#48705c',strokeWeight:3,fillColor:'#48705c',fillOpacity:0.25});
 assert.match(pe._pic.innerHTML,/^<svg [^>]*viewBox="0 0 900 420"/);assert.match(me._pic.innerHTML,/<circle [^>]*fill="#48705c"/,'the pin on the map');
 const events=[];for(const n of ['pano_changed','position_changed','status_changed','pov_changed'])pano.addListener(n,()=>events.push(n));
 const facing=pe._pic.innerHTML;pano.setPov({heading:180,pitch:0});assert.notEqual(pe._pic.innerHTML,facing,'turned');assert.deepEqual(events,['pov_changed']);
 pe._walk['1'].listeners.click[0]();assert.equal(pano.getPano(),'SAMPLE_PANO_E1');assert.equal(pano.getStatus(),'OK');
 assert.deepEqual(events.slice(1),['pano_changed','position_changed','status_changed']);
 pano.setPano('SAMPLE_GONE');assert.equal(pano.getStatus(),'ZERO_RESULTS');assert.equal(pano.getPosition(),null);
 // The end of the street: no panorama further east.
 pano.setPano('SAMPLE_PANO_E2');assert.equal(pe._walk['1'].disabled,true);assert.equal(pe._walk['-1'].disabled,false);
});
test('the stand-in’s small pictures are drawn, never fetched; one for a panorama no longer offered fails',()=>{
 const g=standIn('?api=sample&street=gone'),T=g.BasisStreetStandIn;
 const url=T.thumbUrl({pano_id:'SAMPLE_PANO_C',heading_deg:10,pitch_deg:0,zoom:1});
 assert.match(url,/^data:image\/svg\+xml;charset=utf-8,/);assert.doesNotMatch(decodeURIComponent(url).replace('xmlns="http://www.w3.org/2000/svg"',''),/https?:|href=|<image/,'nothing is loaded from anywhere');
 assert.match(T.thumbUrl({pano_id:'SAMPLE_GONE',heading_deg:0}),/^data:image\/png;base64,/);
});
test('the stand-in that fails: the library does not start',async()=>{
 const g=standIn('?api=sample&street=fail');await assert.rejects(g.google.maps.importLibrary('streetView'),/did not start/);
});
test('the page’s small pictures come from the stand-in when it is there, and from the service otherwise',()=>{
 const src=read('live/street-view.js');
 assert.match(src,/globalThis\.BasisStreetStandIn\?\.thumbUrl\?globalThis\.BasisStreetStandIn\.thumbUrl\(v\):PM\.streetThumbUrl\(key,v\)/);
 // The stand-in is loaded in the app (after the sample API, which it leans on) and is inert outside mock mode.
 const html=read('index.html');assert.ok(html.indexOf('live/sample-street-view.js')>html.indexOf('live/sample-property.js'));
});
test('a label in words keeps its abbreviations (AC, HVAC), as a sentence does when it lower-cases the rest',()=>{
 const line=read('live/live-app.js').match(/Live\.labelName=(l=>[^;]+);/)[1],labelName=eval(line);
 assert.deepEqual(['ac_condenser','hvac_vent','hvac_unit','window','exterior_door','back_fence','',null].map(labelName),['AC condenser','HVAC vent','HVAC unit','Window','Exterior door','Back fence','','']);
 // Inside the street dialog's sentences.
 assert.match(read('live/street-view.js'),/const lower=l=>\{const w=Live\.labelName\(l\);return \/\^\[A-Z\]\{2,\}\\b\/\.test\(w\)\?w:w\.charAt\(0\)\.toLowerCase\(\)\+w\.slice\(1\)\};/);
});
