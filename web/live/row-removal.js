/* Removing a row at the assets review, and the rows the report waits for (EVAL_REPORT 114;
 * docs/api/REVIEW_RULES.md 7.2; web/FRONTEND_BACKLOG.md section 26).
 *
 * The assets review is where the engineer sees that a row has no price or does not belong in the
 * study (furniture, an item the photos could not name). Until now a row could only be removed at
 * the components review, so on a real study (live run 8: 89 unpriced rows) the report stayed
 * withheld with no way forward from this page. The API takes a `component_remove` correction at
 * `assets_review`: `entity_id` the asset's `component_id`, `after` exactly `{}`, a reason
 * required; the row's asset is not built in the next revision. Never with an `asset` correction
 * of the same row (the API refuses the pair), so queuing a removal drops that row's pending edit.
 *
 * The pure part (which rows are unpriced and why, grouped by kind; the correction; the texts) is
 * exported for node tests; in live mode the same file adds the panel on the Assets page
 * (Live.unpricedRows), the row's state (Live.rowRemoval) and the actions.
 */
(function(scope){
 'use strict';
 const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const KEY='component_remove:';
 const keyOf=a=>a?.component_id?KEY+a.component_id:null;
 const human=l=>globalThis.BasisLive?.labelName?globalThis.BasisLive.labelName(l):String(l||'').replace(/_/g,' ').replace(/^./,c=>c.toUpperCase());
 const plural=(n,one,many)=>`${n} ${n===1?one:(many||one+'s')}`;

 /* ---------- which rows, and why ---------- */
 // A concealed row of the structure model has no component: it is a share of the building's
 // cost, never removed. A row whose removal is already queued is not offered again.
 const removable=a=>!!a?.component_id;
 const unpriced=a=>removable(a)&&(a.cost==null||a.cost.total==null);
 const pendingRemoval=(a,corrections)=>{const k=keyOf(a);return k&&corrections?.get?corrections.get(k)||null:null};
 // What the row needs: the unit the cost table prices it per (measure it), an input the takeoff
 // lacks (enter it), a cost row for its material (the table prices the label in other materials
 // only: EVAL_REPORT 117, docs/api/COST_MATERIALS.md; the material is corrected at the components
 // review), or a cost row the table does not have at all (price it or remove it).
 const NO_MATERIAL_ROW='cost:MATERIAL_ROW_MISSING';
 // The blockers that withhold the report for a row with no price (GET .../result `blockers`).
 const holdsReport=b=>b.code==='unpriced'||b.code==='cost_material'||String(b.code||'').startsWith('input:');
 const priceAnswers=kind=>kind==='no-row'||kind==='no-material-row';
 function need(a){
  const t=a?.cost?.trail||{},reasons=a?.review_reasons||[],input=reasons.find(r=>r.startsWith('input:'));
  if(['SF','LF','SY'].includes(t.priced_per))return {kind:'measure',unit:t.priced_per,text:`priced per ${t.priced_per}: measure ${t.priced_per==='LF'?'its length':'its area'}`};
  if(input)return {kind:'input',unit:null,text:'a quantity the takeoff could not work out: enter it'};
  if(reasons.includes(NO_MATERIAL_ROW))return {kind:'no-material-row',unit:null,text:'the cost table has no row for this material: correct the material, set a price, or remove it'};
  return {kind:'no-row',unit:null,text:'no row in the cost table: set a price, or remove it'};
 }
 // A row the engineer has already answered in the pending corrections: a quantity (typed or
 // traced) where one was missing, or a price where the cost table has no row (for the label, or
 // for the row's material). A price never
 // stands in for a missing quantity (docs/api/REVIEW_RULES.md 7.2), so it does not count there.
 function pendingFix(a,corrections){
  const c=corrections?.get?corrections.get(a.id)?.after:null;if(!c)return false;
  const quantity=c.quantity!==undefined||c.measurement!==undefined,price=typeof c.unit_cost==='number';
  return priceAnswers(need(a).kind)?price:quantity;
 }
 // The unpriced rows by kind (the label), most rows first, then by name.
 function kinds(items,corrections){
  const by=new Map();
  for(const a of items||[]){
   if(!unpriced(a))continue;
   const label=a.label||a.category||'other',g=by.get(label)||{label,name:human(label),rows:[],removed:0,fixed:0,need:need(a)};
   g.rows.push(a);if(pendingRemoval(a,corrections))g.removed++;else if(pendingFix(a,corrections))g.fixed++;by.set(label,g);
  }
  return [...by.values()].sort((x,y)=>y.rows.length-x.rows.length||x.name.localeCompare(y.name));
 }

 /* ---------- the correction ---------- */
 function removalCorrection(a,reason,{title}={}){
  const text=String(reason??'').trim();if(!removable(a)||!text||text.length>500)return null;
  return {key:keyOf(a),entity_type:'component_remove',entity_id:a.component_id,before:{label:a.label||null,category:a.category||null,room:a.room?.name||null,quantity:a.takeoff?.quantity??null,quantity_unit:a.takeoff?.unit??null,total:a.cost?.total??null},after:{},reason:text,title:title||human(a.label)||a.category,summary:'Remove the row from the study'};
 }

 /* ---------- what each piece renders ---------- */
 // The panel on the Assets page: the kinds of rows with no price, what each needs, and removing
 // a whole kind at once (one reason for all of them), or undoing that before it is sent.
 function panelHtml(items,{open=false,corrections=null,blockers=[]}={}){
  const list=kinds(items,corrections),total=list.reduce((n,g)=>n+g.rows.length,0);if(!total)return '';
  const gone=list.reduce((n,g)=>n+g.removed,0),fixed=list.reduce((n,g)=>n+g.fixed,0),left=total-gone-fixed;
  const holds=blockers.some(holdsReport);
  const li=g=>{const all=g.removed===g.rows.length,open_=g.rows.length-g.removed-g.fixed,done=!open_;
   const state=[g.removed&&!all?`${g.removed} removed`:'',g.fixed?`${g.fixed} ${priceAnswers(g.need.kind)?'priced':'measured'}`:''].filter(Boolean).join(' · ');
   const show=`<button class="button small" data-nd="asset-filter-kind" data-value="${esc(g.label)}">Show</button>`;
   const act=!open?'':all?`<span class="nd-status nd-status-ok">Removed · Review &amp; send</span><button class="button small" data-live="rows-remove-undo" data-value="${esc(g.label)}">Undo</button>`
    :done?`<span class="nd-status nd-status-ok">Answered · Review &amp; send</span>${show}`
    :`${show}<button class="button small" data-live="rows-remove" data-value="${esc(g.label)}">Remove ${open_===1?'it':`all ${open_}`}</button>`;
   return `<li class="rr-kind${all?' is-removed':''}"><div><strong>${esc(g.name)}</strong> <span class="pa-muted">${plural(g.rows.length,'row')}${state?` · ${state}`:''}</span><span class="rr-need">${esc(g.need.text.replace(/^./,c=>c.toUpperCase()))}.</span></div>${act}</li>`};
  const answered=[gone?`${plural(gone,'row is','rows are')} set to be removed`:'',fixed?`${plural(fixed,'row is','rows are')} measured or priced`:''].filter(Boolean).join(' and ');
  return `<section class="nd-panel rr-panel" aria-labelledby="rr-title"><header><h2 id="rr-title">${left===total?`${plural(total,'row has','rows have')} no price yet`:left?`${left} of ${plural(total,'row')} still ${left===1?'has':'have'} no price`:`Every row without a price is answered`}</h2></header>
<p>${holds?'The report is withheld until each one is priced or removed. ':''}${answered?`${answered}; ${left?plural(left,'row is','rows are')+' left':'none are left: send them with Review &amp; send'}.`:'Measure the ones the cost table prices by area or length, set a price where you have one, and remove what does not belong in the study.'}</p>
<ul class="rr-list">${list.map(li).join('')}</ul></section>`;
 }
 // A row whose removal is queued, as the Assets table shows it.
 const removedCell=(a,c)=>`<s>${esc(human(a.label)||a.category)}</s><small class="live-edited-chip is-removed">Removed by you · pending</small>${c?.reason?`<small class="live-row-reason">“${esc(c.reason)}”</small>`:''}`;

 const api={KEY,keyOf,removable,unpriced,pendingRemoval,pendingFix,need,kinds,removalCorrection,panelHtml,removedCell,human,holdsReport,NO_MATERIAL_ROW};
 if(typeof module==='object'&&module.exports){module.exports=api;return}
 scope.BasisRowRemoval=api;

 /* ---------- live mode ---------- */
 const C=scope.BASIS_CONFIG;if(!C||C.mode!=='live'||!scope.BasisLive)return;
 const Live=scope.BasisLive,L=Live.state,STAGE='assets_review';
 const name=a=>a.label?Live.labelName(a.label):a.category;
 const assetsOf=s=>Live.load(`assets:${s.id}:${s.revision}`,()=>Live.api.assets(s.id,s.revision)).data?.items||[];
 const pendingMap=()=>L.corrections?.[STAGE]||null;
 Live.rowRemoval=a=>pendingRemoval(a,pendingMap());
 Live.unpricedRows=(s,items)=>{const r=Live.load(`result:${s.id}:${s.revision}`,()=>Live.api.result(s.id,s.revision));
  return panelHtml(items,{open:Live.gateOpen(STAGE),corrections:pendingMap(),blockers:r.data?.blockers||[]})};
 // One reason for every row of the kind (or the one row): the reason is required and kept with
 // each removal, as the components review's Remove row keeps it.
 function ask(title,lead,rows){
  const m=modal(title,`<p>${lead}</p><div class="field"><label for="rr-reason">Why <small>(required; kept with the study’s record)</small></label><textarea id="rr-reason" maxlength="500" rows="3" placeholder="Furniture: not part of the real property"></textarea></div>`,`<button class="button" data-close>Cancel</button><button class="button danger" id="rr-go">Remove ${rows.length===1?'the row':`${rows.length} rows`}</button>`);
  const input=m.querySelector('#rr-reason');input?.focus();
  m.querySelector('#rr-go').onclick=()=>{const reason=input.value.trim();if(!reason){toast('Say why, so the record shows it.');input.focus();return}
   const map=pendingMap();for(const a of rows){const c=removalCorrection(a,reason,{title:name(a)});if(!c)continue;map?.delete(a.id);Live.addCorrection(STAGE,c)}
   m.remove();toast(`${plural(rows.length,'row')} set to be removed. Send with Review & send.`);Live.render()};
 }
 Live.actions['rows-remove']=(el,label)=>{const s=L.study;if(!Live.gateOpen(STAGE))return;
  const rows=assetsOf(s).filter(a=>unpriced(a)&&(a.label||a.category||'other')===label&&!Live.rowRemoval(a)&&!pendingFix(a,pendingMap()));if(!rows.length)return;
  ask(`Remove ${rows.length===1?'this row':`${rows.length} rows`}: ${esc(human(label))}`,`${rows.length===1?'This row is':`These ${rows.length} rows are`} left out of the study from the next revision. Nothing is deleted from the photos, and you can undo this until you send it.`,rows)};
 Live.actions['row-remove']=(el,id)=>{const s=L.study,a=assetsOf(s).find(x=>x.id===id);if(!a||!removable(a)||!Live.gateOpen(STAGE))return;
  ask(`Remove ${esc(name(a))} from the study`,`${esc(name(a))}${a.room?.name?` (${esc(a.room.name)})`:''} is left out of the study from the next revision. Nothing is deleted from the photos, and you can undo this until you send it.`,[a])};
 const undo=rows=>{for(const a of rows)Live.dropCorrection(STAGE,keyOf(a));Live.render()};
 Live.actions['rows-remove-undo']=(el,label)=>undo(assetsOf(L.study).filter(a=>(a.label||a.category||'other')===label&&Live.rowRemoval(a)));
 Live.actions['row-remove-undo']=(el,id)=>undo(assetsOf(L.study).filter(a=>a.id===id));
})(typeof globalThis==='object'?globalThis:this);
