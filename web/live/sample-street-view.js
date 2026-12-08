/* The sample's stand-in for the street-level viewer's library (mock mode only).
 *
 * &api=sample&street=on|several|full|gone|fail turns the street-level viewer on in the sample:
 * GET /v1/capabilities says street_view with a placeholder key (no key of any service), and this
 * file puts a drawn library where live/street-view.js looks for the viewer's own
 * (globalThis.google.maps.importLibrary), so the page never loads the provider's script and no
 * real imagery is ever asked for. The saved views each variant starts with are seeded by
 * live/sample-property.js:
 *
 *   on        no saved view
 *   several   five saved views, two of them for the fence
 *   full      twenty: the study's limit
 *   gone      three, one of them on a panorama that is no longer offered
 *   fail      the viewer does not start ("Try again")
 *
 * What it draws is the sample's own made-up site (live/sample-property.js SITE: the house,
 * garage, drive, walk, fence, trees and the street south of the lot) in perspective from a few
 * panoramas standing on the street, turned and zoomed as the page asks, and the same site from
 * above as the map, with the pin and where the camera stands. The surface is the one the page
 * uses and web/tests/street-view.test.cjs stands in for: the lookup service (callback form),
 * the panorama, the map and its circle. The small pictures of saved views are drawn the same
 * way (BasisStreetStandIn.thumbUrl, read by live/street-view.js); a panorama no longer offered
 * draws none, as the real service then answers with an error.
 */
(function(scope){
 'use strict';
 const MODES=['on','several','full','gone','fail'];
 const modeOf=search=>{const v=new URLSearchParams(search||'').get('street');return MODES.includes(v)?v:null};
 const exported={modeOf,MODES};
 if(typeof module==='object'&&module.exports){module.exports=exported;return}
 const q=new URLSearchParams(scope.location?.search||'');
 if(q.get('api')!=='sample'||!modeOf(scope.location?.search))return;
 const mode=modeOf(scope.location.search);
 const SP=scope.BasisPropertySample;if(!SP)return;
 const {SITE,HOUSE}=SP;
 const M_PER_DEG=111195.08,COS=Math.cos(HOUSE.lat*Math.PI/180);
 const toLL=(e,n)=>({lat:HOUSE.lat+n/M_PER_DEG,lng:HOUSE.lon+e/(M_PER_DEG*COS)});
 const toEN=(lat,lng)=>[(lng-HOUSE.lon)*M_PER_DEG*COS,(lat-HOUSE.lat)*M_PER_DEG];
 const latLng=(e,n)=>{const p=toLL(e,n);return {lat:()=>p.lat,lng:()=>p.lng,toJSON:()=>p}};
 // Panoramas on the street's centre line (29.2 m south of the house), east to west, with the
 // month each was taken. SAMPLE_GONE is a saved view's panorama the service no longer offers.
 const PANOS=[['SAMPLE_PANO_W2',-36,'2023-05'],['SAMPLE_PANO_W1',-14,'2024-08'],['SAMPLE_PANO_C',4,'2024-08'],['SAMPLE_PANO_E1',22,'2024-08'],['SAMPLE_PANO_E2',44,'2021-10']]
  .map(([id,e,date],i)=>({id,e,n:-29.2,date,i}));
 const GONE='SAMPLE_GONE';
 const panoById=id=>PANOS.find(p=>p.id===id)||null;
 const nearestPano=(e,n,radius)=>{let best=null,bd=Infinity;for(const p of PANOS){const d=Math.hypot(p.e-e,p.n-n);if(d<bd){bd=d;best=p}}return bd<=radius?best:null};
 const later=fn=>setTimeout(fn,0);

 /* ---------- the street scene in perspective ---------- */
 const CAM_Z=2.5;
 // Boxes: [west, south, east, north, height, wall colour]; a gable roof along east-west on the
 // house. Neighbours stand on the lots beside and across the street.
 const BOXES=[
  {x0:-7,y0:-5,x1:5,y1:7,h:6.2,wall:'#d8cfc2',roof:'#6e5245',ridge:2.4,windows:true},
  {x0:5,y0:-5,x1:12,y1:2,h:3.1,wall:'#d1c9bc',roof:'#7b6a5d',garage:true},
  {x0:-58,y0:-4,x1:-40,y1:9,h:5.6,wall:'#cdd3d4',roof:'#5d6468',ridge:2,windows:true},
  {x0:34,y0:-3,x1:50,y1:10,h:5.4,wall:'#d9cdb8',roof:'#6b5f55',ridge:2,windows:true},
  {x0:-30,y0:-62,x1:-12,y1:-46,h:5.8,wall:'#cfd6cb',roof:'#5c5a57',ridge:2.2,windows:true,faceN:true},
  {x0:10,y0:-63,x1:28,y1:-47,h:5.2,wall:'#e1d6c4',roof:'#6f5c4f',ridge:2,windows:true,faceN:true},
 ];
 const GROUND=[
  {pts:[[-400,-34],[400,-34],[400,-24.5],[-400,-24.5]],fill:'#6d6f70'},
  {pts:[[-400,-24.5],[400,-24.5],[400,-22.8],[-400,-22.8]],fill:'#c9c6bd'},
  {pts:[[-400,-35.7],[400,-35.7],[400,-34],[-400,-34]],fill:'#c9c6bd'},
  {pts:SITE.drive,fill:'#bdb9b0'},{pts:SITE.walk,fill:'#d4cfc4'},
 ];
 function project(cam){
  const h=cam.heading*Math.PI/180,sh=Math.sin(h),ch=Math.cos(h);
  return ([e,n,z])=>{const dx=e-cam.e,dy=n-cam.n;return {depth:dx*sh+dy*ch,lat:dx*ch-dy*sh,z}};
 }
 // Clip a polygon in camera space to the part in front of the camera (depth >= near).
 function clip(poly,near=0.4){
  const out=[];for(let i=0;i<poly.length;i++){const a=poly[i],b=poly[(i+1)%poly.length],ia=a.depth>=near,ib=b.depth>=near;
   if(ia)out.push(a);if(ia!==ib){const t=(near-a.depth)/(b.depth-a.depth);out.push({depth:near,lat:a.lat+t*(b.lat-a.lat),z:a.z+t*(b.z-a.z)})}}
  return out;
 }
 function scene(cam,W,H,{mini=false}={}){
  const fov=Math.max(10,Math.min(120,180/Math.pow(2,cam.zoom??1))),f=(W/2)/Math.tan(fov*Math.PI/360),horizon=H/2+(cam.pitch||0)*f/57.3;
  const P=project(cam),scr=p=>[W/2+p.lat*f/p.depth,horizon-(p.z-CAM_Z)*f/p.depth];
  const items=[];
  const face=(pts,fill,extra='')=>{const c=clip(pts.map(P));if(c.length<3)return;const d=c.reduce((s,p)=>s+p.depth,0)/c.length;items.push({d,svg:`<polygon points="${c.map(p=>scr(p).map(v=>v.toFixed(1)).join(',')).join(' ')}" fill="${fill}" ${extra}/>`})};
  for(const g of GROUND){const c=clip(g.pts.map(([e,n])=>P([e,n,0])));if(c.length>=3)items.push({d:1e6,svg:`<polygon points="${c.map(p=>scr(p).map(v=>v.toFixed(1)).join(',')).join(' ')}" fill="${g.fill}"/>`})}
  for(const b of BOXES){
   const q=(a,c,z0,z1)=>[[a[0],a[1],z0],[c[0],c[1],z0],[c[0],c[1],z1],[a[0],a[1],z1]];
   const sw=[b.x0,b.y0],se=[b.x1,b.y0],ne=[b.x1,b.y1],nw=[b.x0,b.y1];
   for(const [a,c,shade] of [[sw,se,0],[se,ne,0.08],[ne,nw,0.14],[nw,sw,0.08]])face(q(a,c,0,b.h),shadeOf(b.wall,shade),'stroke="#8f877b" stroke-width="0.6"');
   if(b.ridge){const mid=(b.y0+b.y1)/2,z=b.h+b.ridge;face([[b.x0-0.4,b.y0-0.4,b.h],[b.x1+0.4,b.y0-0.4,b.h],[b.x1+0.4,mid,z],[b.x0-0.4,mid,z]],b.roof);face([[b.x0-0.4,b.y1+0.4,b.h],[b.x1+0.4,b.y1+0.4,b.h],[b.x1+0.4,mid,z],[b.x0-0.4,mid,z]],shadeOf(b.roof,0.12));face([[b.x0,b.y0,b.h],[b.x0,b.y1,b.h],[b.x0,mid,z]],shadeOf(b.wall,0.1));face([[b.x1,b.y0,b.h],[b.x1,b.y1,b.h],[b.x1,mid,z]],shadeOf(b.wall,0.1))}
   else face([[b.x0-0.2,b.y0-0.2,b.h],[b.x1+0.2,b.y0-0.2,b.h],[b.x1+0.2,b.y1+0.2,b.h],[b.x0-0.2,b.y1+0.2,b.h]],b.roof);
   const y=b.faceN?b.y1+0.05:b.y0-0.05,span=b.x1-b.x0;
   if(b.windows){const n=Math.max(2,Math.round(span/3.4));for(let i=0;i<n;i++){const x=b.x0+span*(i+0.5)/n;for(const [z0,z1] of [[1,2.3],[3.8,5]])face([[x-0.6,y,z0],[x+0.6,y,z0],[x+0.6,y,z1],[x-0.6,y,z1]],'#7f99a8','stroke="#f4f1ea" stroke-width="1.2"')}
    if(!b.faceN){const x=(b.x0+b.x1)/2+0.9;face([[x-0.5,y-0.01,0],[x+0.5,y-0.01,0],[x+0.5,y-0.01,2.2],[x-0.5,y-0.01,2.2]],'#4b3a31')}}
   if(b.garage)face([[b.x0+1,y,0],[b.x1-1,y,0],[b.x1-1,y,2.4],[b.x0+1,y,2.4]],'#ebe7de','stroke="#a79f92" stroke-width="0.8"');
  }
  for(let i=0;i<SITE.fence.length-1;i++){const [a,b]=[SITE.fence[i],SITE.fence[i+1]];face([[a[0],a[1],0],[b[0],b[1],0],[b[0],b[1],1.8],[a[0],a[1],1.8]],'#efe9dc','stroke="#c9c0ad" stroke-width="0.6" fill-opacity="0.9"')}
  for(const [e,n,r] of [...SITE.trees,[-46,-40,3],[40,-41,3.2],[-24,14,2.8]]){const c=P([e,n,r+3.2]);if(c.depth<1)continue;const [x,y]=scr(c),R=r*f/c.depth,[tx,ty]=scr(P([e,n,0]));
   items.push({d:c.depth,svg:`<line x1="${tx.toFixed(1)}" y1="${ty.toFixed(1)}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" stroke="#5b4636" stroke-width="${Math.max(1,0.35*f/c.depth).toFixed(1)}"/><circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${R.toFixed(1)}" fill="#4f7a43" stroke="#3a5d31" stroke-width="1"/>`})}
  items.sort((a,b)=>b.d-a.d);
  const ground=Math.max(0,Math.min(H,horizon));
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid slice"><defs><linearGradient id="sv-sky${mini?'m':''}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#a9c4d6"/><stop offset="1" stop-color="#e3ebec"/></linearGradient></defs><rect width="${W}" height="${ground.toFixed(1)}" fill="url(#sv-sky${mini?'m':''})"/><rect y="${ground.toFixed(1)}" width="${W}" height="${(H-ground).toFixed(1)}" fill="#86a865"/>${items.map(i=>i.svg).join('')}</svg>`;
 }
 function shadeOf(hex,k){const n=parseInt(hex.slice(1),16),c=[n>>16,(n>>8)&255,n&255].map(v=>Math.round(v*(1-k)));return '#'+c.map(v=>v.toString(16).padStart(2,'0')).join('')}
 const dataUrl=svg=>'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(svg);

 /* ---------- the library's surface ---------- */
 const Source={GOOGLE:'outdoor'},Preference={NEAREST:'nearest'};
 class StreetViewService{
  getPanorama(req,cb){
   later(()=>{
    if(req.pano){const p=panoById(req.pano);return p?cb({location:{pano:p.id,latLng:latLng(p.e,p.n)},imageDate:p.date},'OK'):cb(null,'ZERO_RESULTS')}
    const at=req.location,[e,n]=toEN(typeof at.lat==='function'?at.lat():at.lat,typeof at.lng==='function'?at.lng():at.lng),p=nearestPano(e,n,req.radius??50);
    return p?cb({location:{pano:p.id,latLng:latLng(p.e,p.n)},imageDate:p.date},'OK'):cb(null,'ZERO_RESULTS');
   });
  }
 }
 class Emitter{constructor(){this.on={}}addListener(name,fn){(this.on[name]||=[]).push(fn);return {remove:()=>{this.on[name]=this.on[name].filter(x=>x!==fn)}}}emit(name,arg){for(const fn of this.on[name]||[])fn(arg)}}
 let MAPS=[];
 class StreetViewPanorama extends Emitter{
  constructor(el,o){super();this.el=el;this.id=o.pano;this.pov={heading:o.pov?.heading||0,pitch:o.pov?.pitch||0};this.zoom=o.zoom??1;this.status='OK';this.wire();this.draw()}
  wire(){
   const el=this.el;el.classList.add('sv-standin');
   const chev=d=>`<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" focusable="false"><path d="${d}" fill="none" stroke="currentColor" stroke-width="1.5" vector-effect="non-scaling-stroke" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
   el.__pano=this;
   el.innerHTML=`<div class="sv-standin-pic" data-standin-pic></div><div class="sv-standin-walk"><button type="button" data-walk="-1" aria-label="Walk west along the street">${chev('M15 6l-6 6 6 6')}</button><button type="button" data-walk="1" aria-label="Walk east along the street">${chev('M9 6l6 6-6 6')}</button></div>`;
   if(typeof ResizeObserver==='function')new ResizeObserver(()=>this.draw()).observe(el);
   el.querySelector('[data-walk="-1"]').addEventListener('click',()=>this.walk(-1));
   el.querySelector('[data-walk="1"]').addEventListener('click',()=>this.walk(1));
   const pic=el.querySelector('[data-standin-pic]');let drag=null;
   pic.addEventListener('pointerdown',ev=>{drag={x:ev.clientX,h:this.pov.heading};pic.setPointerCapture?.(ev.pointerId)});
   pic.addEventListener('pointermove',ev=>{if(!drag)return;const w=pic.clientWidth||800,fov=180/Math.pow(2,this.zoom);this.setPov({heading:((drag.h-(ev.clientX-drag.x)*fov/w)%360+360)%360,pitch:this.pov.pitch})});
   pic.addEventListener('pointerup',()=>{drag=null});
  }
  walk(step){const p=panoById(this.id);if(!p)return;const next=PANOS[p.i+step];if(next)this.setPano(next.id)}
  draw(){
   const pic=this.el.querySelector('[data-standin-pic]'),p=panoById(this.id);if(!pic)return;
   const w=Math.max(320,pic.clientWidth||900),h=Math.max(240,pic.clientHeight||420);
   pic.innerHTML=p?scene({e:p.e,n:p.n,heading:this.pov.heading,pitch:this.pov.pitch,zoom:this.zoom},w,h):'';
   for(const b of this.el.querySelectorAll('[data-walk]')){const s=Number(b.dataset.walk);b.disabled=!p||!PANOS[p.i+s]}
   for(const m of MAPS)if(m.streetView===this)m.draw();
  }
  getPano(){return this.id}
  setPano(id){if(id===this.id)return;this.id=id;this.status=panoById(id)?'OK':'ZERO_RESULTS';this.draw();later(()=>{this.emit('pano_changed');this.emit('position_changed');this.emit('status_changed')})}
  getPov(){return {...this.pov}}
  setPov(p){this.pov={heading:p.heading??this.pov.heading,pitch:p.pitch??this.pov.pitch};this.draw();this.emit('pov_changed')}
  getZoom(){return this.zoom}
  setZoom(z){this.zoom=z;this.draw();this.emit('zoom_changed')}
  getPosition(){const p=panoById(this.id);return p?latLng(p.e,p.n):null}
  getStatus(){return this.status}
 }
 // The map: the site from above (the Property page's drawing), the pin as a circle, the camera
 // as a dot with the way it looks.
 const MAP_S=0.11,MAP_W=640,MAP_H=640;
 class Map extends Emitter{
  constructor(el,o){super();this.el=el;this.streetView=o.streetView||null;this.circles=[];this.center=[0,-12];MAPS.push(this);
   el.classList.add('sv-standin-map');el.innerHTML='<div data-standin-map></div>';
   if(typeof ResizeObserver==='function')new ResizeObserver(()=>this.draw()).observe(el);
   el.addEventListener('click',ev=>{const r=el.getBoundingClientRect(),k=Math.max(MAP_W/r.width,MAP_H/r.height),ox=(r.width*k-MAP_W)/2,oy=(r.height*k-MAP_H)/2;
    const px=(ev.clientX-r.left)*k-ox,py=(ev.clientY-r.top)*k-oy,e=this.center[0]+(px-MAP_W/2)*MAP_S,n=this.center[1]-(py-MAP_H/2)*MAP_S,ll=toLL(e,n);
    this.emit('click',{latLng:{lat:()=>ll.lat,lng:()=>ll.lng}})});
   this.draw()}
  panTo(){this.draw()}
  draw(){
   const host=this.el.querySelector('[data-standin-map]');if(!host)return;
   const [ce,cn]=this.center,X=e=>(MAP_W/2+(e-ce)/MAP_S),Y=n=>(MAP_H/2-(n-cn)/MAP_S);
   let over='';
   for(const c of this.circles){const [e,n]=toEN(c.center.lat,c.center.lng);over+=`<circle cx="${X(e).toFixed(1)}" cy="${Y(n).toFixed(1)}" r="${Math.max(6,c.radius/MAP_S).toFixed(1)}" fill="${c.fillColor}" fill-opacity="${c.fillOpacity}" stroke="${c.strokeColor}" stroke-width="${c.strokeWeight}"/>`}
   const sv=this.streetView,p=sv&&panoById(sv.id);
   if(p){const x=X(p.e),y=Y(p.n),h=sv.pov.heading*Math.PI/180,half=Math.PI/4,R=70,pt=a=>`${(x+R*Math.sin(a)).toFixed(1)},${(y-R*Math.cos(a)).toFixed(1)}`;
    over+=`<path d="M${x.toFixed(1)},${y.toFixed(1)} L${pt(h-half)} A${R},${R} 0 0 1 ${pt(h+half)} Z" fill="#f4c542" fill-opacity="0.35" stroke="#e0a91c" stroke-width="1.5"/><circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="9" fill="#f4c542" stroke="#fff" stroke-width="3"/>`}
   const base=SP.aerialSvg({w:MAP_W,h:MAP_H,s:MAP_S,ce,cn,date:'2026-06-18'});
   host.innerHTML=base.replace('</svg>',`${over}</svg>`).replace('<svg ','<svg preserveAspectRatio="xMidYMid slice" ');
  }
 }
 class Circle{constructor(o){Object.assign(this,o);const c=o.center;this.center={lat:typeof c.lat==='function'?c.lat():c.lat,lng:typeof c.lng==='function'?c.lng():c.lng};if(o.map){o.map.circles.push(this);o.map.draw()}}}
 const LIBS={streetView:{StreetViewService,StreetViewPanorama,StreetViewSource:Source,StreetViewPreference:Preference},maps:{Map,Circle}};
 scope.google=scope.google||{};
 scope.google.maps={importLibrary:async name=>{if(mode==='fail')throw new Error('sample: the street-level viewer did not start');if(!LIBS[name])throw new Error('sample: no library '+name);return LIBS[name]}};
 // The small picture of a saved view; none for a panorama no longer offered (the image fails).
 scope.BasisStreetStandIn={mode,thumbUrl(v){const p=panoById(v?.pano_id);if(!p)return 'data:image/png;base64,AA==';return dataUrl(scene({e:p.e,n:p.n,heading:v.heading_deg||0,pitch:v.pitch_deg||0,zoom:v.zoom??1},320,200,{mini:true}))},GONE,PANOS:PANOS.map(p=>p.id)};
 // The stand-in's own look (the real viewer brings its own): the picture fills its box, the two
 // walking arrows sit on the street at its foot.
 const style=document.createElement('style');
 style.textContent='.sv-standin,.sv-standin-map{overflow:hidden;background:#1c2b24}.sv-standin-pic,[data-standin-map]{position:absolute;inset:0;cursor:grab;touch-action:none}.sv-standin-pic>svg,[data-standin-map]>svg{display:block;width:100%;height:100%}[data-standin-map]{cursor:crosshair}'+
  '.sv-standin-walk{position:absolute;left:50%;bottom:16px;transform:translateX(-50%);display:flex;gap:12px}.sv-standin-walk button{display:grid;place-items:center;width:36px;height:36px;border-radius:50%;border:1px solid rgba(255,255,255,.7);background:rgba(20,32,26,.55);color:#fff;cursor:pointer}.sv-standin-walk button:disabled{opacity:.35;cursor:default}.sv-standin-walk button:focus-visible{outline:2px solid #fff;outline-offset:2px}';
 document.head.appendChild(style);
})(typeof globalThis==='object'?globalThis:this);
