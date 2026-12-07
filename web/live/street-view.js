/* Live mode: "Look around", the street-level viewer on the Property page
 * (docs/api/PROPERTY_CAPTURE.md "Looking around", EVAL_REPORT section 126).
 *
 * The engineer walks the street in the official street-level viewer, embedded in the page with
 * the deployment's browser key (GET /v1/capabilities `street_view_key`), beside a linked
 * satellite map of the same service (its terms allow the viewer only with its own map). The
 * viewer opens at the panorama nearest the pin, turned to the house; the engineer drags to look,
 * clicks the arrows to walk, or clicks the map to stand somewhere else, and saves the views that
 * matter (GET/POST .../property/street-views, DELETE .../street-views/{id}). A saved view keeps
 * only the panorama's id and the engineer's direction, zoom and note; it is shown live again
 * (and as a small live picture in the list), never downloaded or stored. When a saved
 * panorama is no longer offered, the panorama nearest the pin opens instead, and the engineer
 * is told.
 *
 * The viewer's two boxes are made once per visit and moved into each render's slots, so a
 * re-render of the page does not reload them (every panorama load is billed past the free
 * monthly allowance). Basis's own text never names the provider; the viewer shows its own
 * logo and terms, which its terms require. The rules without the DOM are in
 * live/property-model.js (normHeading, bearingDeg, streetViewBody, streetThumbUrl, monthText).
 */
(function(){
 'use strict';
 const C=globalThis.BASIS_CONFIG;if(!C||C.mode!=='live')return;
 const Live=globalThis.BasisLive,PM=globalThis.BasisPropertyModel;if(!Live||!PM)return;
 const {api,state:L}=Live;
 const enc=encodeURIComponent,base=id=>`/v1/studies/${enc(id)}/property/street-views`;
 const caps=()=>Live.caps||{};
 const canEdit=s=>{const role=((Live.me?.()?.memberships)||[]).find(m=>m.org_id===s.org_id)?.role;return role?role!=='viewer':true};
 // How far from the pin to look for a panorama: the street in front first, then further out.
 const RADII_M=[50,150];
 // A start that failed (a lookup that timed out, the script that did not load) can be tried
 // again in place; a refused key cannot, so it gets no button.
 const FAILED='The street-level viewer could not start. Try again; if it keeps failing, tell Basis support.';
 const REFUSED='The street-level viewer is not set up for this site. Tell Basis support.';

 /* ---------- state: one viewer per study visit ---------- */
 let SV=null;
 function state(s){
  if(SV&&SV.studyId===s.id)return SV;
  SV={studyId:s.id,status:'idle',msg:null,notice:null,panoEl:null,mapEl:null,pano:null,map:null,svc:null,lib:null,pin:null,dates:new Map(),panoId:null,restoring:null,saving:false,povFrame:0,noticePano:null,goneId:null};
  return SV;
 }
 const listEntry=s=>Live.load('street-views:'+s.id,()=>api.request('GET',base(s.id)));

 /* ---------- loading the viewer (once per page) ---------- */
 let loading=null,authFailed=false;
 function loadViewer(key){
  if(authFailed)return Promise.reject(new Error('key refused'));
  if(globalThis.google?.maps?.importLibrary)return Promise.resolve(globalThis.google.maps);
  if(loading)return loading;
  loading=new Promise((resolve,reject)=>{
   globalThis.__basisStreetReady=()=>resolve(globalThis.google.maps);
   // Called by the viewer when the key is refused (wrong key, wrong site, API not enabled).
   globalThis.gm_authFailure=()=>{authFailed=true;if(SV){SV.status='error';SV.msg=REFUSED}Live.reportError?.(new Error('street view key refused'),{action:'street-view-load'});Live.render()};
   const tag=document.createElement('script');tag.async=true;
   tag.src='https://maps.googleapis.com/maps/api/js?'+new URLSearchParams({key,v:'weekly',loading:'async',callback:'__basisStreetReady'}).toString();
   tag.onerror=()=>{loading=null;tag.remove();reject(new Error('viewer script did not load'))};
   document.head.appendChild(tag);
  });
  return loading;
 }

 // One lookup, in the service's callback form with a time limit: once the key is refused the
 // service answers nothing at all (EVAL_REPORT 126: getPanorama returned undefined, no promise),
 // and the page must never wait on it for ever. Null when there is no panorama there.
 const LOOKUP_MS=15000;
 function lookup(sv,req){
  return new Promise((resolve,reject)=>{
   let done=false;const t=setTimeout(()=>{if(!done){done=true;reject(new Error('street view lookup timed out'))}},LOOKUP_MS);
   const answer=(data,status)=>{if(done)return;done=true;clearTimeout(t);if(status==='OK'&&data?.location?.pano)resolve(data);else if(status==='ZERO_RESULTS'||status==='OK')resolve(null);else reject(new Error('street view lookup: '+status))};
   try{const p=sv.svc.getPanorama(req,answer);if(p&&typeof p.catch==='function')p.catch(()=>{})}catch(e){done=true;clearTimeout(t);reject(e)}
  });
 }
 async function nearest(sv,lat,lng){
  const {StreetViewSource,StreetViewPreference}=sv.lib;
  for(const radius of RADII_M){const d=await lookup(sv,{location:{lat,lng},radius,sources:[StreetViewSource.GOOGLE],preference:StreetViewPreference.NEAREST});if(d)return d}
  return null;
 }
 const towardHouse=(sv,data)=>{const p=data.location.latLng;return p?PM.bearingDeg(p.lat(),p.lng(),sv.pin.lat,sv.pin.lon):0};

 async function start(s,pin){
  const sv=state(s);if(sv.status!=='idle')return;
  sv.status='loading';sv.pin={lat:pin.lat,lon:pin.lon};Live.render();
  try{
   const maps=await loadViewer(caps().streetViewKey);
   const [streetLib,mapsLib]=await Promise.all([maps.importLibrary('streetView'),maps.importLibrary('maps')]);
   if(SV!==sv)return;// the engineer left for another study meanwhile
   sv.lib=streetLib;sv.svc=new streetLib.StreetViewService();
   const found=await nearest(sv,pin.lat,pin.lon);
   if(SV!==sv)return;
   if(!found){sv.status='none';Live.render();return}
   sv.pano=new streetLib.StreetViewPanorama(sv.panoEl,{pano:found.location.pano,pov:{heading:towardHouse(sv,found),pitch:0},zoom:1,addressControl:false,motionTracking:false,motionTrackingControl:false,fullscreenControl:true,showRoadLabels:true,clickToGo:true});
   sv.map=new mapsLib.Map(sv.mapEl,{center:{lat:pin.lat,lng:pin.lon},zoom:19,mapTypeId:'satellite',tilt:0,streetView:sv.pano,streetViewControl:false,mapTypeControl:false,fullscreenControl:false,clickableIcons:false,keyboardShortcuts:false});
   new mapsLib.Circle({map:sv.map,center:{lat:pin.lat,lng:pin.lon},radius:3,strokeColor:'#48705c',strokeWeight:3,fillColor:'#48705c',fillOpacity:0.25,clickable:false});
   sv.pano.addListener('pano_changed',()=>onPano(sv));
   sv.pano.addListener('position_changed',()=>{const p=sv.pano.getPosition();if(p)sv.map.panTo(p);paintBar(sv)});
   sv.pano.addListener('status_changed',()=>onStatus(sv));
   // Turning fires many times a second: one repaint of the direction per frame.
   sv.pano.addListener('pov_changed',()=>{if(sv.povFrame)return;sv.povFrame=(globalThis.requestAnimationFrame||(f=>setTimeout(f,16)))(()=>{sv.povFrame=0;paintBar(sv)})});
   // Stand somewhere else: the panorama nearest the click, turned to the house.
   sv.map.addListener('click',ev=>Live.guarded('sv-move',async()=>{const at=ev.latLng;if(!at)return;const d=await nearest(sv,at.lat(),at.lng());if(!d){toast('No street-level imagery near that spot.');return}sv.pano.setPano(d.location.pano);sv.pano.setPov({heading:towardHouse(sv,d),pitch:0})}));
   sv.status='ready';onPano(sv);Live.render();
  }catch(e){
   if(SV!==sv)return;
   sv.status='error';sv.msg=FAILED;Live.reportError?.(e,{action:'street-view-start'});Live.render();
  }
 }

 // A new panorama: its month (from the same service; one lookup per panorama, kept for the visit).
 function onPano(sv){
  const id=sv.pano?.getPano();if(!id||id===sv.panoId)return;sv.panoId=id;
  // A notice is about the panorama it was given for: walking on to another one clears it. The
  // viewer reports the dead id once more after the replacement is set (EVAL_REPORT 126.1), so
  // that id does not count as walking on.
  if(sv.notice&&id!==sv.noticePano&&id!==sv.goneId){sv.notice=null;sv.noticePano=null;sv.goneId=null}
  if(!sv.dates.has(id)){sv.dates.set(id,null);lookup(sv,{pano:id}).then(d=>{sv.dates.set(id,d?.imageDate||'');paintBar(sv)},()=>{sv.dates.set(id,'');paintBar(sv)})}
  paintBar(sv);
 }
 // A saved panorama that is no longer offered: open the one nearest the pin, with the saved
 // direction, and say so.
 function onStatus(sv){
  const r=sv.restoring;if(!r||!sv.pano)return;sv.restoring=null;
  if(sv.pano.getStatus()==='OK'){sv.notice=null;paintBar(sv);return}
  Live.guarded('sv-fallback',async()=>{const d=await nearest(sv,sv.pin.lat,sv.pin.lon);if(!d){sv.notice='This saved view is no longer offered, and there is no street-level imagery near the pin now.';paintBar(sv);return}
   sv.noticePano=d.location.pano;sv.goneId=r.pano_id;sv.pano.setPano(d.location.pano);sv.pano.setPov({heading:r.heading_deg,pitch:r.pitch_deg});sv.pano.setZoom(r.zoom);
   sv.notice='This saved view’s panorama is no longer offered; the nearest one to the pin is shown, looking the same way.';paintBar(sv)});
 }

 /* ---------- the panel ---------- */
 function dateLine(sv){
  if(sv.status!=='ready')return '';
  const d=sv.dates.get(sv.panoId);
  const when=d==null?'Reading the date…':PM.monthText(d)?`Taken ${PM.monthText(d)}`:'Date not given';
  const heading=sv.pano?PM.compass?.(PM.normHeading(sv.pano.getPov()?.heading)):'';
  const p=sv.pano?.getPosition?.(),away=p&&sv.pin?PM.awayText(PM.distanceM(p.lat(),p.lng(),sv.pin.lat,sv.pin.lon)):'';
  return `${esc(when)}${heading?` · looking ${esc(heading)}`:''}${away?` · ${esc(away)}`:''}${PM.isVisitorPano(sv.panoId)?' · a visitor’s own photo, which cannot be saved':''}`;
 }
 // Updates the line in place: a re-render would take the note the engineer is typing.
 function paintBar(sv){
  if(SV!==sv)return;// a viewer left behind when the pin moved paints nothing
  const el=document.querySelector('[data-sv-date]');if(el)el.innerHTML=dateLine(sv);
  const n=document.querySelector('[data-sv-notice]');if(n){n.textContent=sv.notice||'';n.hidden=!sv.notice}
 }
 function savedList(s,sv,engineer){
  const e=listEntry(s);
  if(!e.done)return Live.loading('Loading the saved views…');
  if(e.error)return Live.failed(e.error,'sv-reload');
  const items=e.data.items||[],key=caps().streetViewKey;
  const head=`<header><h3 id="pa-look-saved">Saved views</h3><span class="pa-muted">${items.length} of ${e.data.limit}</span></header>`;
  if(!items.length)return `<section class="pa-look-saved" aria-labelledby="pa-look-saved">${head}<p class="pa-muted">${engineer?'Turn to what matters (the front, the porch, the roof line, a detached garage) and save it. A saved view opens again here, looking the same way.':'No views saved yet.'}</p></section>`;
  return `<section class="pa-look-saved" aria-labelledby="pa-look-saved">${head}<ol>${items.map(v=>{const url=key?PM.streetThumbUrl(key,v):null,dir=PM.compass?.(v.heading_deg)||'';
   return `<li><button class="pa-look-thumb" data-live="sv-open" data-value="${esc(v.id)}" ${sv.status==='ready'?'':'disabled'} aria-label="Open this view${v.note?': '+esc(v.note):''}">${url?`<img data-sv-thumb src="${esc(url)}" alt="" width="160" height="100" loading="lazy" decoding="async">`:''}</button><div><strong>${esc(v.note||'Saved view')}</strong><span class="pa-muted">${dir?`Looking ${esc(dir)} · `:''}saved ${esc(Live.when(v.saved_at))}</span>${engineer?`<button class="button small ghost" data-live="sv-remove" data-value="${esc(v.id)}">Remove</button>`:''}</div></li>`}).join('')}</ol></section>`;
 }
 Live.lookPanel=(s,prop)=>{
  const sv=state(s),engineer=canEdit(s),pin=prop?.pin;
  if(!pin||pin.lat==null)return `<div class="pa-empty-view"><h3>Look around</h3><p>Place the pin on the house first (or give the address and take the pictures): the street view opens at the pin.</p></div>`;
  const body=sv.status==='none'?`<div class="pa-empty-view"><h3>No street-level imagery near the pin</h3><p>Nothing was found within ${RADII_M[RADII_M.length-1]} m. If the pin is off the house, move it and look again.</p></div>`
   :sv.status==='error'?`<div class="pa-empty-view" role="alert"><h3>Look around is unavailable</h3><p>${esc(sv.msg||FAILED)}</p>${authFailed?'':'<button class="button" type="button" data-live="sv-retry">Try again</button>'}</div>`
   :`<div class="pa-look-views${sv.status==='ready'?'':' is-loading'}"><div class="pa-look-slot is-pano" data-sv-slot="pano" aria-label="Street-level view; drag to look around"></div><div class="pa-look-slot is-map" data-sv-slot="map" aria-label="Map: the pin is the house; click to stand somewhere else"></div>${sv.status==='ready'?'':`<div class="pa-look-wait">${Live.loading('Opening the street view…')}</div>`}</div>
<div class="pa-look-bar"><p class="pa-muted" data-sv-date>${dateLine(sv)}</p>${engineer&&sv.status==='ready'?`<form class="pa-look-save" data-sv-form><label>Note <input name="note" maxlength="300" autocomplete="off" placeholder="What this view shows (optional)"></label><button class="button primary" type="submit" ${sv.saving?'disabled':''}>${sv.saving?'Saving…':'Save this view'}</button></form>`:''}</div>
<p class="pa-note" data-sv-notice role="status" ${sv.notice?'':'hidden'}>${esc(sv.notice||'')}</p>
<p class="pa-muted pa-look-help">Drag to look around, click the arrows to walk along the street, or click the map to stand somewhere else. For reading the property, never for measuring.</p>`;
  return `<section class="pa-look" aria-label="Look around">${body}${savedList(s,sv,engineer)}</section>`;
 };

 /* ---------- after each render: the viewer's boxes into their slots ---------- */
 Live.afterRender.push(()=>{
  if(Live.screen?.()!=='property'||!L.study||!caps().streetView){return}
  const panoSlot=document.querySelector('[data-sv-slot="pano"]'),mapSlot=document.querySelector('[data-sv-slot="map"]');
  for(const img of document.querySelectorAll('img[data-sv-thumb]'))img.addEventListener('error',()=>{const b=img.closest('.pa-look-thumb');img.remove();if(b&&!b.querySelector('.pa-look-gone'))b.insertAdjacentHTML('afterbegin','<span class="pa-look-gone">Picture not available</span>')},{once:true});
  if(!panoSlot||!mapSlot)return;
  const s=L.study,sv=state(s);
  if(!sv.panoEl){sv.panoEl=document.createElement('div');sv.panoEl.className='pa-look-pano';sv.mapEl=document.createElement('div');sv.mapEl.className='pa-look-map'}
  if(sv.panoEl.parentNode!==panoSlot)panoSlot.appendChild(sv.panoEl);
  if(sv.mapEl.parentNode!==mapSlot)mapSlot.appendChild(sv.mapEl);
  const pin=Live.propertyPin?.(s);
  if(sv.status==='idle'&&pin&&pin.lat!=null)start(s,pin);
  // The pin moved since the viewer opened: start again at the new point.
  else if(sv.pin&&pin&&pin.lat!=null&&(sv.pin.lat!==pin.lat||sv.pin.lon!==pin.lon)&&sv.status!=='loading'){SV=null;Live.render()}
 });

 /* ---------- actions ---------- */
 const A=Live.actions;
 A['sv-reload']=()=>{Live.invalidate('street-views:'+L.study.id);Live.render()};
 // A fresh viewer (new boxes, new listeners): the failed one may hold a half-made panorama.
 A['sv-retry']=()=>{if(authFailed)return;SV=null;Live.render()};
 A['sv-open']=(el,id)=>{
  const s=L.study,sv=state(s),v=(listEntry(s).data?.items||[]).find(x=>x.id===id);if(!v||!sv.pano)return;
  sv.notice=null;sv.restoring=v;sv.pano.setPano(v.pano_id);sv.pano.setPov({heading:v.heading_deg,pitch:v.pitch_deg});sv.pano.setZoom(v.zoom);
  paintBar(sv);document.querySelector('.pa-look-views')?.scrollIntoView?.({block:'nearest',behavior:'smooth'});
 };
 A['sv-remove']=(el,id)=>Live.guarded('sv-remove',async()=>{
  const s=L.study;await api.request('DELETE',`${base(s.id)}/${enc(id)}`);
  Live.invalidate('street-views:'+s.id);toast('Saved view removed.');Live.render();
 });
 document.addEventListener('submit',ev=>{
  const f=ev.target.closest?.('form[data-sv-form]');if(!f||!L.study)return;ev.preventDefault();
  const s=L.study,sv=state(s);if(!sv.pano||sv.saving)return;
  const body=PM.streetViewBody(sv.pano.getPano(),sv.pano.getPov(),sv.pano.getZoom(),f.elements.note?.value);
  if(!body){toast('This picture is a visitor’s own photo, not one taken from the street. Step to a panorama on the street and save that one.');return}
  sv.saving=true;
  Live.guarded('sv-save',async()=>{
   try{await api.request('POST',base(s.id),{body});Live.invalidate('street-views:'+s.id);toast('View saved.')}
   finally{sv.saving=false;Live.render()}
  });
 },true);
})();
