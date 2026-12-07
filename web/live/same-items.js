/* One item seen in several photo groups, at the assets review (docs/api/REVIEW_RULES.md 7.6 and
 * 7.7, docs/api/OVERRIDES.md 9, docs/api/REVISIONS.md 8; web/FRONTEND_BACKLOG.md 28 to 30).
 *
 * The API folds rows that are one item onto the row that carries it, asks about rows that may be,
 * and takes the engineer's answer as two fields of an `asset` correction:
 *   takeoff.inputs.same_item            {role:"with", asset, component, by, rule} on a folded row,
 *                                       {role:"carrier", components, by} on the row that carries
 *   takeoff.inputs.same_item_suggested  {asset, component}: probably the same item as that row
 *   takeoff.inputs.counted_once         the property's count of an opening, on the row carrying it
 *   takeoff.inputs.item_link            the engineer's standing link ({own:true} or
 *                                       {same_as_component}, with reason and revision)
 *   takeoff.inputs.measured_with_asset  a row at 0 whose quantity another row carries
 *   takeoff.inputs.material_not_priced  the sentence for cost:ENGINEER_MATERIAL_NOT_PRICED
 *   correction after {same_item_as: id | null}, {own_item: true | false}, {reset: true}
 *
 * What this file shows: a folded row under the row that carries it (never as a row at 0 and
 * $0.00), the carrying row as the property's item, a suggestion as a question with Yes and No,
 * Keep separate, Same item as… with a picker, Undo, what a correction on a row means, and the
 * queued fields in words. The pure part is exported for node tests; in live mode the same file
 * adds Live hooks the Assets page, the asset page and the Correct dialog call.
 */
(function(scope){
 'use strict';
 const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const human=l=>scope.BasisLive?.labelName?scope.BasisLive.labelName(l):String(l||'').replace(/_/g,' ').replace(/\b(ac|hvac|ev|led|gfci)\b/gi,w=>w.toUpperCase()).replace(/^./,c=>c.toUpperCase());
 // A label inside a sentence: lower case, abbreviations kept (an AC condenser).
 const lower=l=>{const w=human(l);return /^[A-Z]{2,}\b/.test(w)?w:w.charAt(0).toLowerCase()+w.slice(1)};
 const pluralWord=w=>/(s|sh|ch|x)$/.test(w)?w+'es':w+'s';
 const noun=(label,n)=>n===1?lower(label):pluralWord(lower(label));
 const count=(n,label)=>`${Number(n).toLocaleString('en-US')} ${noun(label,Number(n))}`;
 const groups=n=>`${n} ${n===1?'group':'groups'}`;
 const list=xs=>xs.length<2?xs.join(''):`${xs.slice(0,-1).join(', ')} and ${xs[xs.length-1]}`;
 const money=v=>v==null||v===''?null:Number(v).toLocaleString('en-US',{style:'currency',currency:'USD',minimumFractionDigits:0,maximumFractionDigits:0});
 const OPENINGS=new Set(['window','exterior_door','garage_door']);
 // The API's side of a photo group (basis.domain.counted_items side_of): exterior and parking are
 // outside, other, ambiguous and mechanical have no side, every other room type is inside.
 const sideOf=a=>{const t=a?.room?.room_type;return !t||['other','ambiguous','mechanical'].includes(t)?null:['exterior','parking'].includes(t)?'outside':'inside'};

 /* ---------- what the API says about a row ---------- */
 const inputs=a=>a?.takeoff?.inputs&&typeof a.takeoff.inputs==='object'?a.takeoff.inputs:{};
 const item=a=>{const s=inputs(a).same_item;return s&&typeof s==='object'?s:null};
 const isFolded=a=>item(a)?.role==='with'&&typeof item(a).asset==='string';
 const isCarrier=a=>item(a)?.role==='carrier';
 const suggestion=a=>{const s=inputs(a).same_item_suggested;return s&&typeof s.asset==='string'?s:null};
 const counted=a=>{const c=inputs(a).counted_once;return c&&typeof c==='object'&&Number.isFinite(Number(c.count))?c:null};
 const linkOf=a=>{const l=inputs(a).item_link;return l&&typeof l==='object'?l:null};
 // A row at 0 whose quantity another row carries, other than a folded row (a second roof row).
 const measuredWith=a=>!isFolded(a)&&typeof inputs(a).measured_with_asset==='string'?inputs(a).measured_with_asset:null;
 const materialNotPriced=a=>typeof inputs(a).material_not_priced==='string'?inputs(a).material_not_priced:null;
 const group=a=>a?.room?.name||'no room';
 const isOpening=a=>OPENINGS.has(a?.label);
 // The row an item is carried on, following folded rows (a row folded into a folded row).
 function hostOf(a,byId){let at=a,seen=new Set();while(at&&isFolded(at)&&!seen.has(at.id)){seen.add(at.id);at=byId.get(item(at).asset)||null}return at===a?null:at}

 // Folded rows go under the row that carries them, when that row is shown too; otherwise they
 // stand alone and say which row carries them. `shown`: the ids on screen.
 function nest(items,shown){
  const byId=new Map(items.map(a=>[a.id,a])),under=new Map(),nested=new Set();
  for(const a of items){
   if(!isFolded(a)||(shown&&!shown.has(a.id)))continue;
   const host=hostOf(a,byId);if(!host||(shown&&!shown.has(host.id)))continue;
   if(!under.has(host.id))under.set(host.id,[]);under.get(host.id).push(a);nested.add(a.id);
  }
  return {under,nested,byId};
 }

 /* ---------- the carrying row: the property's item ---------- */
 function title(a){return isOpening(a)||counted(a)?`${pluralWord(human(a.label))}, whole property`:`${human(a.label)}, whole property`}
 // "12 counted outside in 3 groups; 4 seen again from inside", with the engineer's count, the rows
 // standing apart and the rows folded in.
 function carrierLine(a,folded=[],byId=new Map()){
  const c=counted(a);
  if(c){
   const other=c.counted_on==='outside'?'inside':'outside',n=c.counted_on==='outside'?c.outside_rows:c.inside_rows,m=c.counted_on==='outside'?c.inside_rows:c.outside_rows;
   const otherCount=c.counted_on==='outside'?c.inside:c.outside,seen=c.photographs||c;
   const parts=[];
   if(c.engineer_count!=null)parts.push(`priced at your count, ${c.engineer_count}; the photographs count ${seen.outside} from outside and ${seen.inside} from inside`);
   else parts.push(`${c.count} counted ${c.counted_on} in ${groups(n)}`,`${otherCount} seen again from ${other}${m?` in ${groups(m)}`:''}`);
   for(const x of c.apart||[]){const row=[...byId.values()].find(r=>r.component_id===x.component);parts.push(`${x.count} on ${row?`the ${group(row)}’s`:'another'} own line`)}
   if(c.apart?.length&&c.engineer_count==null)parts.push(`this line holds the other ${c.carried}`);
   return parts.join('; ');
  }
  const names=[group(a),...folded.map(group)];
  return `seen in ${list([...new Set(names)])}`;
 }
 // A folded row under its carrying row: where it was seen and what it showed.
 function foldedLine(f){
  const n=Number(inputs(f).count);
  if(isOpening(f)&&Number.isFinite(n))return `${count(n,f.label)} seen here`;
  return `the same ${lower(f.label)}${item(f)?.by==='engineer'?', as you said':''}`;
 }

 /* ---------- suggestions: a question with Yes and No ---------- */
 function question(a,named){return `The same ${lower(a.label)} as the ${named?group(named):'other'} row?`}
 // Every row asked about, with the row it names, grouped by label (Yes to all of this label).
 function questions(items,{pendingOf=()=>null}={}){
  const byId=new Map(items.map(a=>[a.id,a])),out=new Map();
  for(const a of items){
   const s=suggestion(a);if(!s)continue;
   const named=byId.get(s.asset)||null,p=pendingOf(a.id)?.after||{};
   const answer='same_item_as' in p&&p.same_item_as!=null?'yes':p.own_item===true?'no':null;
   if(!out.has(a.label))out.set(a.label,[]);
   out.get(a.label).push({a,named,answer,priced:a.cost?.total!=null&&named?.cost?.total!=null&&Number(a.cost.total)>0&&Number(named.cost.total)>0});
  }
  return [...out].map(([label,rows])=>({label,rows}));
 }
 // What Yes takes off the schedule, when both rows are priced.
 const dollars=q=>q.priced?{here:money(q.a.cost.total),there:money(q.named.cost.total)}:null;

 /* ---------- what an engineer's correction on this row means ---------- */
 // The sentence at the top of the Correct dialog (null: nothing to say).
 function scope_(a,items){
  const byId=new Map(items.map(x=>[x.id,x])),it=item(a),c=counted(a),host=isFolded(a)?hostOf(a,byId):null;
  if(c){
   const total=c.engineer_count??c.count;
   return {kind:'line',text:`This row is the ${title(a).toLowerCase().replace(/, whole property$/,'')} line for the whole property. A count, class, price or material you set here is the whole line’s: all ${count(total,a.label)}${c.apart?.length?', other than the rows standing apart':''}.`};
  }
  if(isCarrier(a))return {kind:'line',text:`This row carries the ${lower(a.label)} for the whole property (${carrierLine(a,(it.components||[]).map(id=>items.find(x=>x.component_id===id)).filter(Boolean),byId)}). A quantity, class or price you set here is the item’s.`};
  if(host&&it.by==='engineer')return {kind:'linked',host,text:`You marked this row as the same item as the ${group(host)} row: it holds no quantity or dollars while that stands. To give it a quantity of its own, undo the link first.`};
  if(host&&isOpening(a)){const n=Number(inputs(a).count);return {kind:'room',host,text:`This row’s ${Number.isFinite(n)?count(n,a.label):lower(a.label)} ${n===1?'is':'are'} counted on the ${title(host)} row. A change you make here is the ${group(a)}’s only: this row then stands apart on its own line with its own count, and the whole-property row keeps the rest. To change every ${lower(a.label)}, correct the whole-property row.`}}
  if(host)return {kind:'folded',host,text:`Basis counted this row as the same item as the ${group(host)} row, which carries its quantity and dollars. A class, price or material you set here moves the item to this row.`};
  if(isOpening(a)&&items.some(x=>x.label===a.label&&counted(x))){const carrier=items.find(x=>x.label===a.label&&counted(x));return {kind:'apart',host:carrier,text:`This row stands apart from the ${title(carrier)} row with its own count. A change here is the ${group(a)}’s only. To change every ${lower(a.label)}, correct the whole-property row.`}}
  const mw=measuredWith(a),with_=mw?byId.get(mw):null;
  if(mw)return {kind:'measured',host:with_,text:`This row is measured with the ${with_?`${human(with_.label)} row in ${group(with_)}`:'another row'}: its quantity and dollars are on that row. A quantity you set here moves them to this row.`};
  return null;
 }
 // What the engineer's values on a row would be set aside by linking it to another row.
 function setAside(a,{standing=null,pending=null}={}){
  const out=[];
  const q=pending?.quantity!==undefined||pending?.measurement?'pending':standing?.quantity!==undefined||(inputs(a).measurement&&!String(inputs(a).measurement.drawn_by||'').startsWith('model:'))?'standing':null;
  if(q==='pending')out.push({what:'quantity',text:'the quantity you just set on it is dropped (a row that is the same item as another holds no quantity of its own)'});
  else if(q==='standing')out.push({what:'quantity',text:`its quantity, ${Number(a.takeoff?.quantity).toLocaleString('en-US',{maximumFractionDigits:2})} ${a.takeoff?.unit||''}, which you set, is set aside`});
  if(a.cost?.override||pending?.unit_cost!=null)out.push({what:'unit price',text:`its unit price${a.cost?.override?.unit_cost?`, $${Number(a.cost.override.unit_cost).toLocaleString('en-US',{minimumFractionDigits:2})}`:''}, which you set, is set aside`});
  return out;
 }

 /* ---------- the queued fields in words (Review & send) ---------- */
 // With the row, each line says what it does to the schedule's dollars.
 const priced=a=>a?.cost?.total!=null&&a.cost.total!==''&&Number(a.cost.total)>0;
 function linkLines(after,{find=()=>null,row=null}={}){
  const out=[];
  if(after&&'same_item_as' in after){
   if(after.same_item_as==null)out.push(`Its own row again: no longer the same item as another row${row?'; it then needs its own quantity and price':''}`);
   else{const t=find(after.same_item_as);out.push(`The same item as ${t?`the ${human(t.label)} row in ${group(t)}`:'another row'}: it holds no quantity or dollars of its own${row&&!isFolded(row)?(priced(row)?`, so its ${money(row.cost.total)} leave the schedule`:', and it had no price'):''}`)}
  }
  if(after&&'own_item' in after)out.push(after.own_item===true?`Kept as its own item: Basis no longer counts it with another row or asks about it${row?(isFolded(row)?'; it then needs its own quantity and price':priced(row)?`; it stays on the schedule at ${money(row.cost.total)}`:'; it still needs its own quantity and price'):''}`:'Back to Basis: it may be counted with another row again');
  return out;
 }

 /* ---------- rendering pieces (pure: html strings) ---------- */
 const statusOf=(f,pending)=>{
  if(pending?.own_item===true)return '<span class="nd-status si-status-sent">Kept separate · to send</span>';
  if(pending&&'same_item_as' in pending&&pending.same_item_as===null)return '<span class="nd-status si-status-sent">Own row · to send</span>';
  return item(f)?.by==='engineer'?'<span class="nd-status si-status-counted">Linked by you</span>':'<span class="nd-status si-status-counted">Counted once</span>';
 };
 function questionsHtml(items,{open=true,pendingOf=()=>null,route=id=>'#'+id}={}){
  const qs=questions(items,{pendingOf});if(!qs.length)return '';
  const n=qs.reduce((k,q)=>k+q.rows.length,0),left=qs.reduce((k,q)=>k+q.rows.filter(r=>!r.answer).length,0);
  const rowsOf=q=>q.rows.map(r=>{
   const d=dollars(r),ans=r.answer==='yes'?'Same item':r.answer==='no'?'Its own item':null;
   return `<li class="si-q${r.answer?' is-answered':''}"><div class="si-q-text"><a href="${route(r.a.id)}">${esc(group(r.a))}</a><p>${esc(question(r.a,r.named))}</p>${d?`<small class="si-q-money">Both rows are priced: ${esc(d.here)} here and ${esc(d.there)} on the ${esc(group(r.named))} row. Yes takes ${esc(d.here)} off the schedule.</small>`:''}</div><div class="si-q-act">${!open?'':ans?`<span class="nd-status si-status-sent">${ans} · Review &amp; send</span><button class="button small" data-live="si-undo" data-value="${esc(r.a.id)}">Undo</button>`:`<button class="button small" data-live="si-yes" data-value="${esc(r.a.id)}">Yes</button><button class="button small" data-live="si-no" data-value="${esc(r.a.id)}">No</button>`}</div></li>`}).join('');
  const all=q=>{const open_=q.rows.filter(r=>!r.answer).length;return open&&open_>1?`<button class="button small" data-live="si-yes-all" data-value="${esc(q.label)}">Yes to all ${open_}</button>`:''};
  return `<section class="nd-panel si-panel" aria-labelledby="si-title"><header><h2 id="si-title">${left?`${left} ${left===1?'row':'rows'} may be the same item as another row`:`Every same-item question is answered`}</h2></header><p>Each was seen in another photo group. Yes counts it once, on the row named; No keeps it as its own item. Nothing changes until you send it with Review &amp; send.</p>${qs.map(q=>`<div class="si-q-group"><div class="si-q-head"><strong>${esc(human(q.label))}</strong><span>${q.rows.length} ${q.rows.length===1?'row':'rows'}</span>${all(q)}</div><ul>${rowsOf(q)}</ul></div>`).join('')}</section>`;
 }

 const api={sideOf,inputs,item,isFolded,isCarrier,suggestion,counted,linkOf,measuredWith,materialNotPriced,hostOf,nest,title,carrierLine,foldedLine,question,questions,dollars,scope:scope_,setAside,linkLines,statusOf,questionsHtml,noun,lower,group};
 if(typeof module==='object'&&module.exports){module.exports=api;return}
 scope.BasisSameItems=api;

 /* ---------- live mode: the actions and the Live hooks ---------- */
 const C=scope.BASIS_CONFIG;if(!C||C.mode!=='live')return;
 const Live=scope.BasisLive;if(!Live)return;
 const L=Live.state,STAGE='assets_review';
 const itemsNow=()=>L.cache.get(`assets:${L.studyId}:${L.study?.revision}`)?.data?.items||[];
 const find=id=>itemsNow().find(a=>a.id===id)||null;
 const pendingOf=id=>Live.pendingCorrection?.(STAGE,id)||null;
 const titleOf=a=>a.label?human(a.label):a.category;
 // Merge a link change into the row's queued correction (a link may ride with a class or price).
 function queue(a,change,reason,{drop=[]}={}){
  const cur=pendingOf(a.id),after={...(cur?.after||{})};
  for(const k of ['same_item_as','own_item',...drop])delete after[k];
  Object.assign(after,change);
  const lines=linkLines(after,{find});
  Live.addCorrection(STAGE,{key:a.id,entity_type:'asset',entity_id:a.id,before:cur?.before||{},after,reason:reason||cur?.reason||null,title:`${titleOf(a)} · ${group(a)}`,summary:lines.join(' · ')});
 }
 function unqueue(a){
  const cur=pendingOf(a.id);if(!cur)return false;
  const after={...cur.after};delete after.same_item_as;delete after.own_item;
  if(!Object.keys(after).length){Live.actions['drop-correction']({dataset:{stage:STAGE}},a.id);return true}
  Live.addCorrection(STAGE,{...cur,after});return true;
 }
 function confirmSetAside(a,target,go){
  const aside=setAside(a,{standing:Live.standingCorrection?.(a),pending:pendingOf(a.id)?.after});
  if(!aside.length){go();return}
  const m=modal(`Same item as the ${esc(group(target))} row?`,`<p>This ${esc(lower(a.label))} in ${esc(group(a))} would hold no quantity or dollars of its own; the ${esc(group(target))} row carries them. While that stands:</p><ul class="si-aside">${aside.map(x=>`<li>${esc(x.text)}</li>`).join('')}</ul><p>Undo the link to bring ${aside.length===1?'it':'them'} back.</p>`,`<button class="button" data-close>Cancel</button><button class="button primary" id="si-confirm">Mark as the same item</button>`);
  m.querySelector('#si-confirm').onclick=()=>{m.remove();go()};
 }
 Live.actions['si-yes']=(el,id)=>{const a=find(id),s=suggestion(a),t=s&&find(s.asset);if(!a||!t)return;confirmSetAside(a,t,()=>queue(a,{same_item_as:t.id},`The same ${lower(a.label)} as the ${group(t)} row`,{drop:['quantity','quantity_unit','quantity_source','measurement']}))};
 Live.actions['si-no']=(el,id)=>{const a=find(id);if(!a)return;queue(a,{own_item:true},`Its own ${lower(a.label)}, not the ${group(find(suggestion(a)?.asset)||{})} row’s`)};
 Live.actions['si-yes-all']=(el,label)=>{const rows=questions(itemsNow(),{pendingOf}).find(q=>q.label===label)?.rows.filter(r=>!r.answer&&r.named)||[];
  const aside=rows.filter(r=>setAside(r.a,{standing:Live.standingCorrection?.(r.a),pending:pendingOf(r.a.id)?.after}).length);
  const go=()=>{for(const r of rows)queue(r.a,{same_item_as:r.named.id},`The same ${lower(r.a.label)} as the ${group(r.named)} row`,{drop:['quantity','quantity_unit','quantity_source','measurement']})};
  if(!aside.length){go();return}
  const m=modal(`Mark ${rows.length} ${noun(label,rows.length)} as the same item?`,`<p>${aside.length===1?'One of them holds':`${aside.length} of them hold`} a value you set, which is set aside while it is the same item as another row:</p><ul class="si-aside">${aside.map(r=>`<li><strong>${esc(group(r.a))}</strong>: ${esc(setAside(r.a,{standing:Live.standingCorrection?.(r.a),pending:pendingOf(r.a.id)?.after}).map(x=>x.text).join('; '))}</li>`).join('')}</ul>`,`<button class="button" data-close>Cancel</button><button class="button primary" id="si-confirm">Mark all ${rows.length}</button>`);
  m.querySelector('#si-confirm').onclick=()=>{m.remove();go()};
 };
 Live.actions['si-keep']=(el,id)=>{const a=find(id);if(!a)return;queue(a,{own_item:true},`Its own ${lower(a.label)}: not the ${group(hostOf(a,new Map(itemsNow().map(x=>[x.id,x])))||{})} row’s`)};
 // Undo: a queued answer is dropped; a link standing from an earlier revision is cleared.
 Live.actions['si-undo']=(el,id)=>{const a=find(id);if(!a)return;const p=pendingOf(id)?.after||{};
  if('same_item_as' in p||'own_item' in p){unqueue(a);return}
  const l=linkOf(a);if(!l)return;
  queue(a,l.own?{own_item:false}:{same_item_as:null},l.own?'Back to Basis':'Not the same item');
 };
 // Same item as…: any row, with a picker of the other rows of the photographs (same label first).
 Live.actions['si-pick']=(el,id)=>{const a=find(id);if(!a)return;const items=itemsNow(),byId=new Map(items.map(x=>[x.id,x]));
  const removing=x=>!!Live.rowRemoval?.(x);
  const others=items.filter(x=>x.id!==a.id&&x.component_id&&!removing(x));
  const opt=x=>{const h=isFolded(x)?hostOf(x,byId):null;return `<option value="${esc(x.id)}">${esc(titleOf(x))} · ${esc(group(x))} · ${h?`counted on the ${esc(group(h))} row`:priced(x)?esc(money(x.cost.total)):'no price yet'}</option>`};
  const q=a.takeoff?.quantity!=null&&Number(a.takeoff.quantity)>0?`${Number(a.takeoff.quantity).toLocaleString('en-US',{maximumFractionDigits:2})} ${a.takeoff.unit||''}`.trim():null;
  const same=others.filter(x=>x.label===a.label),rest=others.filter(x=>x.label!==a.label);
  const aside=setAside(a,{standing:Live.standingCorrection?.(a),pending:pendingOf(a.id)?.after});
  const m=modal(`Same item as another row`,`<p>This ${esc(lower(a.label))} in ${esc(group(a))} then holds no quantity or dollars of its own${q||priced(a)?`: its ${[q,priced(a)?money(a.cost.total):null].filter(Boolean).map(esc).join(' and ')} leave the schedule`:''}. The row you choose keeps its own quantity and dollars for the item, and this row’s photograph stays with that line of the report.</p><div class="field"><label for="si-target">Same item as</label><select id="si-target"><option value="">Choose a row…</option>${same.length?`<optgroup label="${esc(pluralWord(human(a.label)))}">${same.map(opt).join('')}</optgroup>`:''}${rest.length?`<optgroup label="Other rows">${rest.map(opt).join('')}</optgroup>`:''}</select></div>${aside.length?`<div class="si-aside-note" role="note"><strong>While it stands</strong><ul class="si-aside">${aside.map(x=>`<li>${esc(x.text)}</li>`).join('')}</ul><p>Undo the link to bring ${aside.length===1?'it':'them'} back.</p></div>`:''}<div class="field" style="margin-top:12px"><label for="si-reason">Reason <small>(optional; kept with the study’s record)</small></label><input id="si-reason" maxlength="500" placeholder="e.g. the same ${esc(lower(a.label))}, seen from the street"></div>`,`<button class="button" data-close>Cancel</button><button class="button primary" id="si-go" disabled>Mark as the same item</button>`);
  m.querySelector('#si-target').addEventListener('change',e=>{m.querySelector('#si-go').disabled=!e.target.value});
  m.querySelector('#si-go').onclick=()=>{const t=byId.get(m.querySelector('#si-target').value);if(!t){Live.toast?Live.toast('Choose the row it is the same item as.'):toast('Choose the row it is the same item as.');return}
   m.remove();queue(a,{same_item_as:t.id},m.querySelector('#si-reason').value.trim()||null,{drop:['quantity','quantity_unit','quantity_source','measurement']})};
 };
 // The asset page: where the row stands among the rows of its item.
 Live.sameItemSection=(s,a,items)=>{
  const open=Live.gateOpen(STAGE),byId=new Map(items.map(x=>[x.id,x])),p=pendingOf(a.id)?.after||{},route=id=>Live.route('asset-detail',s.id,id);
  const queued='same_item_as' in p||'own_item' in p?`<span class="nd-status si-status-sent">${esc(linkLines(p,{find}).join('; '))} · Review &amp; send</span>${open?`<button class="button small" data-live="si-undo" data-value="${esc(a.id)}">Undo</button>`:''}`:'';
  if(isCarrier(a)){
   const folded=items.filter(x=>isFolded(x)&&hostOf(x,byId)?.id===a.id),c=counted(a);
   const apart=(c?.apart||[]).map(x=>items.find(r=>r.component_id===x.component)).filter(Boolean);
   const row=(x,role)=>{const n=x===a?Number(inputs(a).own_count??inputs(a).count):Number(inputs(x).count),q=pendingOf(x.id)?.after||{};
    const act=!open||x===a||role==='apart'?'':'same_item_as' in q||'own_item' in q||item(x)?.by==='engineer'?`<button class="button small" data-live="si-undo" data-value="${esc(x.id)}">Undo</button>`:`<button class="button small" data-live="si-keep" data-value="${esc(x.id)}">Keep separate</button>`;
    const side=c?sideOf(x):null,inLine=!c||role==='apart'?null:side===c.counted_on;
    const how=role==='apart'?'Its own line (you decided)':c?(inLine?`In the ${c.engineer_count??c.count}${role==='this'?' (this row)':''}`:`Seen again from ${side||'an unknown side'}, not added`):role==='this'?'This row: carries the line':item(x)?.by==='engineer'?'Same item, as you said':'Counted once by Basis';
    return `<tr${c&&!inLine&&role!=='apart'?' class="si-not-added"':''}><th scope="row"><a href="${route(x.id)}">${esc(group(x))}</a>${side?`<small>${side==='outside'?'Outside':'Inside'}</small>`:''}</th><td class="num">${isOpening(a)&&Number.isFinite(n)?n.toLocaleString('en-US'):'—'}</td><td>${esc(how)}</td><td class="si-act">${act}</td></tr>`};
   const rowsAll=[[a,'this'],...folded.map(x=>[x,'with']),...apart.map(x=>[x,'apart'])];
   // The line's count as the sum of the groups on its side, when it is that sum (no engineer's count, no row apart).
   const sum=c&&c.engineer_count==null&&!apart.length?rowsAll.filter(([x,r])=>r!=='apart'&&sideOf(x)===c.counted_on).map(([x])=>[group(x),x===a?Number(inputs(a).own_count??inputs(a).count):Number(inputs(x).count)]):null;
   const foot=sum&&sum.every(([,v])=>Number.isFinite(v))&&sum.reduce((k,[,v])=>k+v,0)===Number(c.count)?`<tfoot><tr><td colspan="4">On this line: ${esc(c.count)} = ${sum.map(([g,v])=>`${esc(g)} ${v}`).join(' + ')}${(c.counted_on==='outside'?c.inside:c.outside)?`; ${esc(c.counted_on==='outside'?c.inside:c.outside)} seen again from ${c.counted_on==='outside'?'inside':'outside'}, not added`:''}.</td></tr></tfoot>`:'';
   return `<section class="si-section" aria-labelledby="si-sec"><h3 id="si-sec">${esc(title(a))}</h3><p>${esc(carrierLine(a,folded,byId).replace(/^./,ch=>ch.toUpperCase()))}.</p><table class="si-groups"><caption class="sr-only">Photo groups of this item</caption><thead><tr><th scope="col">Seen in</th><th scope="col" class="num">${isOpening(a)?'Seen there':'Count'}</th><th scope="col">${c?'In the line’s count':'How it is counted'}</th><th scope="col"><span class="sr-only">Actions</span></th></tr></thead><tbody>${rowsAll.map(([x,r])=>row(x,r)).join('')}</tbody>${foot}</table></section>`;
  }
  if(isFolded(a)){const h=hostOf(a,byId);if(!h)return '';
   const act=queued||(!open?'':item(a).by==='engineer'?`<button class="button small" data-live="si-undo" data-value="${esc(a.id)}">Undo</button>`:`<button class="button small" data-live="si-keep" data-value="${esc(a.id)}">Keep separate</button>`);
   return `<section class="si-section" aria-labelledby="si-sec"><h3 id="si-sec">Counted on another row</h3><p>${item(a).by==='engineer'?'You marked this row as the same item as':'Basis counted this row as the same item as'} <a href="${route(h.id)}">the ${esc(title(h))} row</a> (${esc(group(h))}).${isOpening(a)?` ${esc(foldedLine(a).replace(/^./,ch=>ch.toUpperCase()))}, counted in that row’s line.`:''} Its quantity and dollars are on that row, and its photograph stays with that line of the report.</p><div class="si-actions">${act}</div></section>`;
  }
  const sg=suggestion(a);
  if(sg){const named=byId.get(sg.asset),q=questions([a,...(named?[named]:[])],{pendingOf})[0]?.rows[0],d=q?dollars(q):null;
   return `<section class="si-section is-ask" aria-labelledby="si-sec"><h3 id="si-sec">${esc(question(a,named))}</h3><p>It was seen in another photo group${named?`: <a href="${route(named.id)}">the ${esc(human(named.label))} row in ${esc(group(named))}</a>`:''}. Yes counts it once, on that row; No keeps it as its own item.${d?` Both rows are priced: ${esc(d.here)} here and ${esc(d.there)} there; Yes takes ${esc(d.here)} off the schedule.`:''}</p><div class="si-actions">${queued||(!open?'':`<button class="button small" data-live="si-yes" data-value="${esc(a.id)}">Yes</button><button class="button small" data-live="si-no" data-value="${esc(a.id)}">No</button>`)}</div></section>`;
  }
  const l=linkOf(a);
  if(l?.own||queued)return `<section class="si-section" aria-labelledby="si-sec"><h3 id="si-sec">${l?.own?'Its own item':'Same item'}</h3><p>${l?.own?`You kept this row as its own item${l.revision?` in revision ${esc(l.revision)}`:''}${l.reason?`: “${esc(l.reason)}”`:''}. Basis does not count it with another row or ask about it.`:''}</p><div class="si-actions">${queued||(open&&l?.own?`<button class="button small" data-live="si-undo" data-value="${esc(a.id)}">Undo</button>`:'')}</div></section>`;
  return '';
 };
 // Same item as… beside the row's other actions on the asset page.
 Live.sameItemButton=(s,a)=>Live.gateOpen(STAGE)&&a.component_id&&!(isFolded(a)&&item(a).by==='engineer')?`<button class="button" data-live="si-pick" data-value="${esc(a.id)}">Same item as…</button>`:'';
 Live.sameItemQuestions=(s,items)=>questionsHtml(items,{open:Live.gateOpen(STAGE),pendingOf,route:id=>Live.route('asset-detail',s.id,id)});
 Live.sameItemScope=a=>scope_(a,itemsNow());
 // The queued fields in words, wherever a correction is listed (Review & send, the study's progress).
 const base=Live.correctionLines;
 if(base)Live.correctionLines=c=>{
  if(c.entity_type!=='asset'||!c.after||!('same_item_as' in c.after||'own_item' in c.after))return base(c);
  const rest={...c.after};delete rest.same_item_as;delete rest.own_item;
  return [...linkLines(c.after,{find,row:find(c.entity_id)}),...(Object.keys(rest).length?base({...c,after:rest}):[])];
 };
})(typeof globalThis==='object'?globalThis:this);
