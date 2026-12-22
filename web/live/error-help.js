(function(scope){
 'use strict';
 const catalogue=typeof module==='object'&&module.exports?require('./error-catalogue.js'):scope.BasisErrorCatalogue;
 const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 // Engineer-facing fixes the app can offer today, where the generated catalogue's text names a
 // route the API does not have yet (web/FRONTEND_BACKLOG.md section 13). The catalogue is unchanged.
 // An empty string means the reason's own sentence already says what to do.
 const FIX={'BASIS-ASSETS-005':'','BASIS-ASSETS-007':'','BASIS-ASSETS-010':'','BASIS-ASSETS-008':'Confirm the classification against the guidance yourself.','BASIS-CHECK-012':'Correct the asset’s category to one the firm’s cost table prices, or add a row for it to the cost table. A price override is not available yet.'};
 // One item seen in several photo groups (web/FRONTEND_BACKLOG.md 29 and 30): the catalogue's fixes
 // name the API's fields; these name the controls on the Assets page.
 // What each says, in the words the Assets page uses (the catalogue's name settings and documents).
 const WHAT={
  'BASIS-CHECK-068':'Another row may be the same item, seen in another photo group.',
  'BASIS-CHECK-069':'Basis counted this row as the same item as another row, which carries its quantity and dollars.',
  'BASIS-CHECK-070':'This row carries the item for the whole property: other rows were counted as the same item.',
  'BASIS-CHECK-071':'The count adds up several photo groups taken from the same side; views that overlap can show the same openings twice.',
  'BASIS-CHECK-072':'The count you set is below what the photographs from one side show by themselves.',
  'BASIS-CHECK-073':'The rows you decided count more, together, than the property’s count.',
  'BASIS-CHECK-074':'A row of this item holds a quantity that is not a count, so it could not be taken out of the property’s count.',
  'BASIS-CHECK-075':'This row stands on its own line with its own count; the whole-property row holds the rest.',
  'BASIS-CHECK-076':'This row reads another class or material than the row it is counted on; the item is priced and classed as that row reads it.',
  'BASIS-COST-010':'The material you set on a row of this item is not the one priced: another row carries the item’s quantity.',
  'BASIS-CORRECT-050':'A same-item link in these corrections cannot be applied: it names the row itself, a row of another revision or of the building, a row removed in the same send, or a chain that comes back to the row.',
 };
 // Starting a study (web/live/intake-view.js): the catalogue's fix names the API route; the app has a page for it.
 WHAT['BASIS-STUDY-001']='This study cannot start yet: its study inputs are not complete.';
 FIX['BASIS-STUDY-001']='Open Study inputs, add the purchase price, land value, property use, placed-in-service date and state, then start again.';
 FIX['BASIS-CORRECT-050']='Choose another row with Same item as…, or undo the link on that row, and send again.';
 Object.assign(FIX,{
  'BASIS-CHECK-068':'Answer the question about this row: Yes if it is the same item, No if it is its own.',
  'BASIS-CHECK-069':'Look at the photograph. Leave it if it is the same item; choose Keep separate if it is its own item, to be measured or counted on its own.',
  'BASIS-CHECK-070':'Measure or count the whole item on this row. To take a row out of it, choose Keep separate on that row.',
  'BASIS-CHECK-071':'Confirm the count, or type the right number on this row: what you type is what it is priced at.',
  'BASIS-CHECK-072':'Check the count against the photographs from both sides and correct it, or leave it.',
  'BASIS-CHECK-073':'Mark the rows that show the same openings as the same item, or correct their counts.',
  'BASIS-CHECK-074':'Correct the whole-property row’s count, or give that row’s quantity as a count.',
  'BASIS-CHECK-075':'Leave it. To apply your change to every opening, set it on the whole-property row instead; if this row’s openings are not among those counted there, choose Keep separate.',
  'BASIS-CHECK-076':'Leave it if they are the same openings, correct the whole-property row’s class or material, or choose Keep separate on this row.',
  'BASIS-COST-010':'Decide what the item is: correct the material on the row that carries it at the components review, or clear the material on this row. Approving as it is accepts that row’s material.',
 });
 function explain(code,message=''){
  const key=code||String(message).match(/BASIS-[A-Z]+-\d{3}/)?.[0],entry=catalogue[key];
  return {code:key||null,known:!!entry,what:(entry&&WHAT[key])||entry?.what||message||'No failure detail was recorded.',fix:FIX[key]||entry?.fix||'Review the recorded detail. If the issue persists, share the code and request ID with your administrator.',retry:entry?.retry||'unknown'};
 }
 function html(code,message=''){
  const e=explain(code,message);
  return `<div class="error-guidance"><p><strong>${esc(e.what)}</strong></p><p>${esc(e.fix)}</p>${e.code?`<code>${esc(e.code)}</code>`:''}${message&&e.known?`<details><summary>Recorded detail</summary><p>${esc(message)}</p></details>`:''}</div>`;
 }
 function reviews(reasons=[],codes=[]){
  // review_codes is deduplicated and skips unknown reasons; it is NOT parallel to reasons.
  const known=[...new Set(codes)].filter(c=>catalogue[c]);
  const hints=known.map(c=>`<li>${html(c)}</li>`);
  const details=scope.BasisReasons?scope.BasisReasons.items(reasons):reasons.map(r=>`<li>${esc(r)}</li>`).join('');
  return hints.join('')+(details?`<li><details><summary>Recorded review reasons</summary><ul>${details}</ul></details></li>`:'');
 }
 // An asset's flags, one row per recorded reason: what it says, how to fix it (from the code
 // whose signal matches the reason), and the code. Codes no reason matches get their own row.
 const fixFor=e=>e&&e.fix&&!/^Read the reason\.?$/.test(e.fix)?e.fix:'';
 // A reason may carry text after its code (site:SAME_ITEM_FOLDED:<photo group>).
 function matches(signal,raw){return !!signal&&(raw===signal||(signal.endsWith(':')?raw.startsWith(signal):raw.endsWith(':'+signal)||raw.startsWith(signal+':')))}
 // With the proposed unit_cost_override offered (GET /v1/capabilities), an unpriced asset can be priced by hand.
 const fixText=code=>code==='BASIS-CHECK-012'&&scope.BasisLive?.caps?.unitCostOverride?'Set a unit price with its source (Edit), correct the category to one the firm’s cost table prices, or add a row for it to the cost table.':code in FIX?FIX[code]:catalogue[code].fix;
 function flags(reasons=[],codes=[]){
  const R=scope.BasisReasons;if(!R)return reviews(reasons,codes);
  const known=[...new Set(codes)].filter(c=>catalogue[c]),used=new Set();
  const rows=R.explainAll(reasons).map(r=>{
   const code=known.find(c=>matches(catalogue[c].signal,r.code));if(code)used.add(code);
   const text=r.kind==='model'?(r.text?`The classification model asked for review: “${r.text}”`:'The classification model asked for review.'):r.text;
   return {text,fix:code?fixFor({fix:fixText(code)}):'',code};
  });
  for(const c of known)if(!used.has(c))rows.push({text:WHAT[c]||catalogue[c].what,fix:fixFor({fix:fixText(c)}),code:c});
  return rows.map(r=>`<li class="flag-row"><p>${esc(r.text)}</p>${r.fix?`<p class="flag-fix">${esc(r.fix)}</p>`:''}${r.code?`<p class="flag-code">For support: <code>${esc(r.code)}</code></p>`:''}</li>`).join('');
 }
 function failureState(study,progress={},memberships=[]){
  const terminal=['completed','archived'].includes(study.status),failed=!terminal&&(study.status==='failed'||!!progress.failed_stage),stalled=!terminal&&(study.status==='stalled'||!!progress.stalled);
  return {attention:failed||stalled,canRetry:failed&&memberships.some(m=>m.org_id===study.org_id&&['owner','engineer'].includes(m.role))};
 }
 const api={explain,html,reviews,flags,failureState};if(typeof module==='object'&&module.exports)module.exports=api;else scope.BasisErrorHelp=api;
})(globalThis);
