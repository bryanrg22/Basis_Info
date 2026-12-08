/* Mock mode: one item seen in several photo groups (docs/api/REVIEW_RULES.md 7.6 and 7.7,
 * docs/api/OVERRIDES.md 9), applied to the sample's asset rows the way the backend applies it
 * (basis/activities/process_assets.py, basis/domain/site_items.py and counted_items.py).
 *
 * The sample shows every row alone unless &same= is set (live/sample-api.js):
 *   &same=suggest  the backend's defaults: SITE_ITEMS=suggest (the second and later driveway and
 *                  fence rows are asked about, nothing folded) and COUNTED_ITEMS=once (the
 *                  windows seen inside and outside are one row carrying the property's count,
 *                  the other window rows folded onto it; the second air conditioner asked about)
 *   &same=once     SITE_ITEMS=once as well: the driveway and fence rows folded onto one row each
 *   &same=linked   the defaults, after an earlier rejection the engineer made: the side yard's
 *                  fence linked to the pool's (with its own material, which is not the one
 *                  priced), the front yard's driveway kept as its own item, and a unit price on
 *                  the primary bedroom's windows, which then stand apart from the count
 * Each turns the outside photo groups on (&outside=groups), which hold the rows it acts on.
 *
 * Field names, flags and sentences are the API's (the backend's code, not a paraphrase). The
 * engineer's links (same_item_as, own_item) are applied by the sample's decision route like the
 * backend's: the next revision is built with them, and they stand until cleared.
 */
(function(scope){
 'use strict';
 const SITE_ONCE=new Set(['driveway','parking_lot','sidewalk','fence']);
 const SITE_SUGGEST=new Set(['retaining_wall','patio','concrete_pad','deck','porch']);
 const OPENINGS=new Set(['window','exterior_door','garage_door']);
 const EQUIPMENT=new Set(['ac_condenser','electrical_panel','hvac_unit','shed','pool','signage']);
 const OUTDOOR_ONLY=new Set(['ac_condenser','shed','pool','signage']);
 const OUTSIDE=new Set(['exterior','parking']),NO_SIDE=new Set(['other','ambiguous','mechanical']);
 const MODES={suggest:{site:'suggest',counted:'once'},once:{site:'once',counted:'once'},linked:{site:'suggest',counted:'once',seeded:true}};
 const R={SUGGESTED:'site:SAME_ITEM_SUGGESTED',FOLDED:'site:SAME_ITEM_FOLDED',CARRIER:'site:SAME_ITEM_CARRIER',SUMMED:'site:COUNT_SUMMED_OVER_VIEWS',BELOW:'site:COUNT_BELOW_OTHER_SIDE',OVER:'site:ROWS_COUNT_OVER_PROPERTY',NOT_SUBTRACTED:'site:COUNT_NOT_SUBTRACTED',APART:'site:COUNT_ROW_APART',DIFFERS:'site:FOLDED_ROW_DIFFERS',MATERIAL:'cost:ENGINEER_MATERIAL_NOT_PRICED'};
 const CODES=[[R.SUGGESTED,'BASIS-CHECK-068'],[R.FOLDED,'BASIS-CHECK-069'],[R.CARRIER,'BASIS-CHECK-070'],[R.SUMMED,'BASIS-CHECK-071'],[R.BELOW,'BASIS-CHECK-072'],[R.OVER,'BASIS-CHECK-073'],[R.NOT_SUBTRACTED,'BASIS-CHECK-074'],[R.APART,'BASIS-CHECK-075'],[R.DIFFERS,'BASIS-CHECK-076'],[R.MATERIAL,'BASIS-COST-010']];
 const ROUNDING="total = 0.00: the row is another row's item seen in another photograph (item.asset carries its quantity and its dollars)";
 const modeOf=v=>Object.prototype.hasOwnProperty.call(MODES,v)?v:null;
 const sideOf=t=>!t||NO_SIDE.has(t)?null:OUTSIDE.has(t)?'outside':'inside';
 const groupOf=a=>String(a.room?.name||'no room').replace(/;/g,',').trim()||'no room';
 const where=a=>a.room?`"${a.room.name}"`+(a.room.floor?` (floor ${a.room.floor})`:''):'no room';
 const cents=v=>v==null?null:Math.round(Number(v)*100);
 const money=c=>{const n=Math.round(c),neg=n<0,a=Math.abs(n);return (neg?'-':'')+Math.floor(a/100)+'.'+String(a%100).padStart(2,'0')};
 const groups=n=>`${n} row${n===1?'':'s'}`;

 // What the engineer decided about a row (process_assets._engineers): its standing correction's
 // fields other than the links, a unit price, or a material the engineer set.
 function decided(a,ctx){
  const why=[],e=ctx.edits[a.id],after=e?.after||{};
  if(e&&['quantity','measurement'].some(k=>k in after||k in e))why.push('quantity');
  if(e&&['category','bucket','recovery_period','irs_section'].some(k=>k in e))why.push('class');
  if(a.cost?.override||ctx.prices?.[a.id])why.push('unit price');
  if(ctx.materials?.[a.id])why.push('material');
  return why;
 }
 // The engineer's quantity on a row: a count of its unit, or a measurement that is not a count.
 function engineerQty(a,ctx){const e=ctx.edits[a.id];if(!e||e.quantity===undefined)return null;const q=Number(e.quantity),unit=e.quantity_unit||a.takeoff?.unit;return {q,count:unit==='EA'&&Number.isInteger(q)}}

 function reprice(a,q){
  a.takeoff.quantity=String(q);a.cost.trail&&a.cost.trail.quantity&&(a.cost.trail.quantity.value=String(q));
  const u=cents(a.cost.unit_cost);if(u===null)return;
  const t=money(Math.round(u*q));a.cost.total=t;if(a.cost.trail)a.cost.trail.total=t;
 }
 function reasons(a,add,drop=[]){
  const list=(a.review_reasons||[]).filter(r=>!drop.includes(r));
  for(const r of add)if(!list.includes(r))list.push(r);
  a.review_reasons=list;a.needs_review=list.length>0;
 }
 // A row folded into the row that carries the item (process_assets._item_takeoff, same_item_trail).
 function fold(a,host,by,rule,ctx){
  const said=rule==='same_item_as'?'the same item, set by the engineer':'counted once per property';
  const own=(a.count??Number(a.takeoff?.inputs?.count??a.takeoff?.quantity))||1;
  const item={role:'with',asset:host.id,component:host.component_id,by,rule};
  const link=ctx.links[a.id];
  if(link&&link.kind==='same'){
   const e=ctx.edits[a.id];if(e&&e.quantity!==undefined)item.quantity_set_aside=true;
   if(a.cost?.override||ctx.prices?.[a.id])item.unit_price_set_aside=true;
  }
  a.takeoff={...a.takeoff,quantity:'0.00',unit:host.takeoff.unit,formula:`${said}: see asset ${host.id}`,method:host.takeoff.method,
   inputs:{component:a.label,count:own,room_area_sf:null,quantity_source:'same_item',measured_with_asset:host.id,same_item:item},assumptions:[]};
  const t=a.cost?.trail||{};
  a.cost={...a.cost,unit_cost:null,total:'0.00',source_row:`same item as asset ${host.id}: its dollars are on that row`,override:undefined,
   trail:{...t,kind:'same_item',base:null,year:null,location:null,unit_cost:null,total:'0.00',rounding:ROUNDING,priced_per:null,missing:null,item:{asset:item.asset,component:item.component,by,rule},quantity:{...(t.quantity||{}),value:'0.00',unit:host.takeoff.unit}}};
  delete a.cost.override;
  // A folded row is never asked for a price: the cost checks' flags go (REVIEW_RULES 7.6).
  const drop=(a.review_reasons||[]).filter(r=>/^(cross:COST_|cost:)/.test(r));
  reasons(a,by==='basis'?[`${R.FOLDED}:${groupOf(host)}`]:[],drop);
  if(by==='basis'&&(a.category!==host.category||a.bucket!==host.bucket)){
   a.takeoff.inputs.folded_row_differs={this_row:{category:a.category,bucket:a.bucket},carrying_row:{category:host.category,bucket:host.bucket}};
   reasons(a,[`${R.DIFFERS}:${groupOf(host)}`]);ctx.differs.set(host.id,[...(ctx.differs.get(host.id)||[]),groupOf(a)]);
  }
  (ctx.into.get(host.id)||ctx.into.set(host.id,[]).get(host.id)).push({a,by});
  ctx.folded.add(a.id);
 }

 function apply(items,options){
  const mode=MODES[options.mode];if(!mode)return items;
  const ctx={edits:options.edits||{},links:options.links||{},prices:options.prices||{},materials:options.materials||{},carried:options.carried||{},into:new Map(),folded:new Set(),differs:new Map(),apartFrom:new Map()};
  const rows=items.filter(a=>a.component_id&&a.room);
  const byId=new Map(rows.map(a=>[a.id,a]));
  const linked=a=>!!ctx.links[a.id];
  const free=a=>!linked(a);
  const ofLabel=new Map();for(const a of rows){if(!ofLabel.has(a.label))ofLabel.set(a.label,[]);ofLabel.get(a.label).push(a)}
  const suggest=(a,named)=>{a.takeoff.inputs={...a.takeoff.inputs,same_item_suggested:{asset:named.id,component:named.component_id}};reasons(a,[R.SUGGESTED])};
  const carriers={};

  // 1. Site items (REVIEW_RULES 7.6): one row of a label carries; the others are asked about or folded.
  if(mode.site!=='per_group')for(const [label,list] of ofLabel){
   if(!SITE_ONCE.has(label)&&!SITE_SUGGEST.has(label))continue;
   const cand=list.filter(free);if(cand.length<2)continue;
   const engineered=cand.filter(a=>decided(a,ctx).length);
   const carrier=engineered[0]||cand.find(a=>a.id===ctx.carried[label])||cand[0];carriers[label]=carrier.id;
   for(const a of cand){
    if(a===carrier||decided(a,ctx).length)continue;
    if(mode.site==='once'&&SITE_ONCE.has(label))fold(a,carrier,'basis','once_per_property',ctx);
    else suggest(a,carrier);
   }
  }

  // 2. Openings seen inside and outside (REVIEW_RULES 7.7): one row carries the property's count.
  const totals=new Map();
  if(mode.counted==='once')for(const [label,list] of ofLabel){
   if(!OPENINGS.has(label))continue;
   const own=a=>{const q=engineerQty(a,ctx);return q&&q.count?q.q:Number(a.count??a.takeoff?.inputs?.count)};
   const measured=a=>{const q=engineerQty(a,ctx);return !!q&&!q.count};
   const sided=list.filter(a=>!ctx.links[a.id]||ctx.links[a.id].kind==='same').filter(a=>!(ctx.links[a.id]?.kind==='own'));
   const inSum=sided.filter(a=>sideOf(a.room.room_type)&&!measured(a));
   const outsideRows=inSum.filter(a=>sideOf(a.room.room_type)==='outside'),insideRows=inSum.filter(a=>sideOf(a.room.room_type)==='inside');
   if(!outsideRows.length||!insideRows.length)continue;
   const sum=r=>r.reduce((n,a)=>n+own(a),0),outside=sum(outsideRows),inside=sum(insideRows);
   const on=outside>=inside?'outside':'inside',count=on==='outside'?outside:inside;
   const ruled=list.filter(free);
   const undecided=ruled.filter(a=>!decided(a,ctx).length&&sideOf(a.room.room_type));
   const before=undecided.find(a=>a.id===ctx.carried[label])||ruled.find(a=>a.id===ctx.carried[label]);
   const largest=r=>r.reduce((b,a)=>!b||own(a)>own(b)?a:b,null);
   const carrier=before||largest(undecided.filter(a=>sideOf(a.room.room_type)===on))||undecided[0];
   if(!carrier)continue;carriers[label]=carrier.id;
   const apart=ruled.filter(a=>a!==carrier&&decided(a,ctx).length&&!measured(a)&&sideOf(a.room.room_type));
   const notSub=ruled.filter(a=>a!==carrier&&measured(a));
   const carrierQty=engineerQty(carrier,ctx),engineerCount=carrierQty&&carrierQty.count?carrierQty.q:null;
   const apartSum=apart.reduce((n,a)=>n+own(a),0),rest=Math.max(count-apartSum,0),carried=engineerCount??rest;
   const record={rule:'opening_counted_once',count,counted_on:on,outside,inside,outside_rows:outsideRows.length,inside_rows:insideRows.length};
   if(apart.length){record.carried=carried;record.apart=apart.map(a=>({component:a.component_id,count:own(a),by:engineerQty(a,ctx)?'engineer':'photographs',why:decided(a,ctx)}))}
   if(engineerCount!==null)record.engineer_count=engineerCount;
   if(notSub.length)record.not_subtracted=notSub.map(a=>({component:a.component_id,why:"the engineer's quantity is not a count"}));
   const other=on==='outside'?'inside':'outside';
   let formula=`counted once per property: ${count} from ${on} (${groups(on==='outside'?outsideRows.length:insideRows.length)}); the ${on==='outside'?inside:outside} counted from ${other} (${groups(on==='outside'?insideRows.length:outsideRows.length)}) are the same openings seen from the other side`;
   if(apart.length){
    const one=apart.length===1,list_=apart.map(a=>`${own(a)} on the row in ${groupOf(a)}${decided(a,ctx).length?' ('+decided(a,ctx).join(', ')+')':''}`).join(', ');
    formula+=`; less ${list_}, which the engineer set and which stand${one?'s':''} on ${one?'its':'their'} own line${one?'':'s'}, taken to be among the ${count}`;
    if(engineerCount===null)formula+=`: this row holds the other ${rest}`;
   }
   if(engineerCount!==null)formula+=`; this row is priced at the engineer's count, ${engineerCount}`;
   if(notSub.length)formula+=`; ${notSub.map(a=>`the row in ${groupOf(a)}`).join(', ')} hold${notSub.length===1?'s':''} an engineer's quantity that is not a count, so nothing was taken out for ${notSub.length===1?'it':'them'} and the openings measured there may be counted here again`;
   const ownCount=Number(carrier.count??carrier.takeoff.inputs.count);
   carrier.takeoff={...carrier.takeoff,formula,inputs:{...carrier.takeoff.inputs,own_count:ownCount,count:carried,quantity_source:'counted_once',counted_once:record}};
   reprice(carrier,carried);
   const add=[];
   const summed=engineerCount===null&&(on==='outside'?outsideRows.length:insideRows.length)>1;
   if(summed)add.push(R.SUMMED);
   const seenOut=outside,seenIn=inside;
   if(engineerCount!==null&&carried+apartSum<Math.min(seenOut,seenIn))add.push(R.BELOW);
   if(apart.length)add.push(`${R.APART}:${[...new Set(apart.map(groupOf))].join(', ')}`);
   if(notSub.length)add.push(R.NOT_SUBTRACTED);
   reasons(carrier,add);
   const over=apartSum>count;
   for(const a of apart){reasons(a,[`${R.APART}:${groupOf(carrier)}`,...(over?[R.OVER]:[])])}
   for(const a of notSub)reasons(a,[R.NOT_SUBTRACTED]);
   if(over)reasons(carrier,[R.OVER]);
   for(const a of ruled){
    if(a===carrier||apart.includes(a)||notSub.includes(a)||decided(a,ctx).length)continue;
    if(!sideOf(a.room.room_type)){suggest(a,carrier);continue}
    fold(a,carrier,'basis','opening_counted_once',ctx);
   }
   totals.set(carrier.id,record);
  }

  // 3. Equipment in several outside groups: asked about, priced as it stands (REVIEW_RULES 7.7).
  if(mode.counted!=='per_group')for(const [label,list] of ofLabel){
   if(!EQUIPMENT.has(label))continue;
   const place=a=>OUTSIDE.has(a.room.room_type)||(a.room.room_type==='mechanical'&&OUTDOOR_ONLY.has(label));
   const cand=list.filter(a=>free(a)&&place(a)&&!decided(a,ctx).length);if(cand.length<2)continue;
   const named=cand.find(a=>a.id===ctx.carried[label])||cand[0];carriers[label]=named.id;
   for(const a of cand)if(a!==named)suggest(a,named);
  }

  // 4. The engineer's links: a row named by same_item_as is folded into the row that carries the
  // item (a row naming a folded row is folded into that row's carrier), never flagged.
  const hostOf=id=>{let a=byId.get(id),seen=new Set();while(a&&a.takeoff?.inputs?.same_item?.role==='with'&&!seen.has(a.id)){seen.add(a.id);a=byId.get(a.takeoff.inputs.same_item.asset)}return a};
  for(const a of rows){
   const link=ctx.links[a.id];if(!link)continue;
   const record={from_asset_id:link.from??a.id,revision:link.revision};if(link.reason)record.reason=link.reason;
   if(link.kind==='own')record.own=true;
   else{const host=hostOf(link.target);if(!host||host===a)continue;record.same_as_component=byId.get(link.target)?.component_id||host.component_id;fold(a,host,'engineer','same_item_as',ctx)}
   a.takeoff.inputs={...a.takeoff.inputs,item_link:record};
  }

  // 5. The carrying rows say which rows are folded into them; Basis's folds are flagged.
  for(const [hostId,list] of ctx.into){
   const host=byId.get(hostId);if(!host)continue;
   host.takeoff.inputs={...host.takeoff.inputs,same_item:{role:'carrier',components:list.map(x=>x.a.component_id),by:[...new Set(list.map(x=>x.by))].sort()}};
   const basis=list.filter(x=>x.by==='basis').map(x=>groupOf(x.a));
   if(basis.length){
    let said=`${R.CARRIER}:${[...new Set(basis)].join(', ')}`;
    const rec=host.takeoff.inputs.counted_once;if(rec){const seen=rec.photographs||rec;said+=` (the photographs count ${seen.outside} from outside and ${seen.inside} from inside)`}
    reasons(host,[said]);
   }
   const differs=ctx.differs.get(hostId);if(differs)reasons(host,[`${R.DIFFERS}:${[...new Set(differs)].join(', ')}`]);
  }

  // 6. An engineer's material on a row that carries nothing, not the carrying row's (REVISIONS 8).
  for(const a of rows){
   const mat=ctx.materials[a.id],host=a.takeoff?.inputs?.same_item?.role==='with'?byId.get(a.takeoff.inputs.same_item.asset):null;
   if(!mat||!host||mat.material===(ctx.materials[host.id]?.material||mat.carrying))continue;
   const words=m=>String(m).replace(/_/g,' ');
   a.takeoff.inputs={...a.takeoff.inputs,material_not_priced:`An engineer set this row's material to ${words(mat.material)}. The item's quantity is carried by the row in ${where(host)}, so the item is priced and printed as ${words(mat.carrying)}, that row's material.`};
   reasons(a,[R.MATERIAL]);
   host.takeoff.inputs={...host.takeoff.inputs,material_not_priced:`An engineer set this item's material to ${words(mat.material)} on the row in ${where(a)}. The quantity is carried by this row, so the item is priced and printed as ${words(mat.carrying)}, this row's material.`};
   reasons(host,[R.MATERIAL]);
  }
  return {items,carriers,totals};
 }

 // The link fields of an asset correction, checked as the decision route checks them
 // (basis/domain/site_items.py problems; basis/api/routes/decisions.py check_item_link_targets).
 const UUID=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
 const has=after=>after&&('same_item_as' in after||'own_item' in after);
 function problems(after){
  if(!has(after))return [];
  const out=[],target=after.same_item_as,own=after.own_item;
  if('same_item_as' in after&&target!==null&&target!==undefined){
   if(typeof target!=='string')out.push('same_item_as must be a string (an asset id), or null');
   else if(!UUID.test(target))out.push("same_item_as must be the id of another row's asset, or null");
  }
  if('own_item' in after&&own!==null&&typeof own!=='boolean')out.push('own_item must be true, false or null');
  if(target!=null&&own===true)out.push('same_item_as and own_item say opposite things; send one (a row is the same item as another, or its own)');
  if(target!=null&&['quantity','quantity_unit','quantity_source','measurement'].some(k=>k in after))out.push('a row that is the same item as another holds no quantity of its own; send same_item_as without a quantity or a measurement (state it on the other row)');
  return out;
 }
 // The targets, with the decision's other corrections: [type, detail] or null.
 function targetProblem(c,{ids,revision,removed,links}){
  const target=c.after.same_item_as;if(target==null)return null;
  if(target===c.entity_id)return ['correction_target','same_item_as names the row itself'];
  if(!ids.has(target))return ['correction_target',`same_item_as ${target} is not an asset of revision ${revision} of this study`];
  if(removed.has(target))return ['correction_target',`same_item_as ${target} is a row this decision removes (component_remove): the link would have nothing to name; keep the row or name another`];
  const edges=new Map(Object.entries(links).filter(([,l])=>l.kind==='same').map(([id,l])=>[id,l.target]));
  for(const [id,t] of links.__pending||[])t===null?edges.delete(id):edges.set(id,t);
  edges.set(c.entity_id,target);
  let at=edges.get(c.entity_id);const seen=new Set([c.entity_id]);
  while(at!==undefined&&!seen.has(at)){seen.add(at);at=edges.get(at)}
  if(at===c.entity_id)return ['correction_target','same_item_as leads back to the row itself through the other rows\' links (a circle: each row is another\'s item and none carries it); link the rows to one row that carries the item'];
  return null;
 }
 // The decision's link change on a row: {kind:'own'|'same', target} | {kind:'clear'} | null.
 function linkOf(after){
  if(!after)return null;
  if('reset' in after)return {kind:'clear'};
  if(!has(after))return null;
  if(after.same_item_as!=null)return {kind:'same',target:after.same_item_as};
  if(after.own_item===true)return {kind:'own'};
  return {kind:'clear'};
 }
 // &same=linked: what the engineer decided on an earlier revision, by label and photo group.
 const SEEDED=[
  {label:'fence',room:'Side yard',link:{kind:'same',to:{label:'fence',room:'Exterior & pool'},reason:'The same fence as the pool’s; it runs along the side lot line'},material:{material:'metal',carrying:'wood'}},
  {label:'driveway',room:'Front yard',link:{kind:'own',reason:'The front yard’s parking pad, not the driveway'}},
  {label:'window',room:'Primary bedroom',price:{unit_cost:'2400.00',reason:'Quoted replacement sashes'}},
 ];
 const api={MODES,modeOf,apply,problems,targetProblem,linkOf,CODES,R,SEEDED,SITE_ONCE,SITE_SUGGEST,OPENINGS,EQUIPMENT};
 if(typeof module==='object'&&module.exports)module.exports=api;else scope.BasisSampleSameItems=api;
})(typeof globalThis==='object'?globalThis:this);
