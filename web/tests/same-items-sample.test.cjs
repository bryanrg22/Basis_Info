// The sample's &same= switch (live/sample-same-items.js through live/sample-api.js): one item seen
// in several photo groups, in the shapes the backend writes (docs/api/REVIEW_RULES.md 7.6 and 7.7,
// docs/api/OVERRIDES.md 9; basis/activities/process_assets.py). Mock mode only.
const {test}=require('node:test');const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const WEB=path.join(__dirname,'..'),A=require('../live/sample-api.js'),SI=require('../live/sample-same-items.js');
const NOW=Date.parse('2026-11-23T20:00:00Z');

async function sample(o={}){
 const s=A.create({state:'assets',now:()=>NOW,delayMs:0,fetchAsset:p=>fs.readFileSync(path.join(WEB,p)),...o});
 const api=require('../live/api-client.js').createClient({baseUrl:s.base,fetchImpl:(u,i)=>s.fetch(u,i),getToken:async()=>'t'});
 const load=async()=>{const study=await api.getStudy(s.mainStudyId());return {study,items:(await api.assets(study.id,study.revision)).items}};
 const first=await load();
 const decide=(corrections,study=first.study)=>s.call('POST',`/v1/studies/${study.id}/decisions`,{body:{stage:'assets_review',revision:study.revision,decision:'reject',corrections},headers:{'Idempotency-Key':'k-'+Math.random()}});
 return {s,api,load,decide,...first};
}
const at=(items,label,room)=>items.find(a=>a.label===label&&a.room?.name===room);
const sumTotal=items=>items.reduce((n,a)=>n+(a.cost?.total==null?0:Math.round(Number(a.cost.total)*100)),0);

test('off by default: every row alone, as the API under per_group; &outside=groups alone changes nothing',async()=>{
 for(const o of [{},{outside:'groups'},{same:'maybe'}]){
  const {items}=await sample(o);
  for(const a of items){const i=a.takeoff?.inputs||{};for(const k of ['same_item','same_item_suggested','counted_once','item_link','material_not_priced'])assert.equal(k in i,false,`${JSON.stringify(o)} ${a.label} ${k}`)}
  assert.ok(items.every(a=>!(a.review_reasons||[]).some(r=>r.startsWith('site:'))));
 }
 assert.equal(SI.modeOf('suggest'),'suggest');assert.equal(SI.modeOf('toString'),null,'only its own modes');
});

test('&same=suggest (the defaults): the windows counted once, the driveway and fence asked about',async()=>{
 const {items}=await sample({same:'suggest'}),plain=(await sample({outside:'groups'})).items;
 const carrier=at(items,'window','Front yard'),unit=Math.round(Number(carrier.cost.unit_cost)*100);
 // The carrying row: the property's count from the side that counts more, in the API's record.
 assert.equal(carrier.takeoff.quantity,'12');assert.equal(carrier.cost.total,(unit*12/100).toFixed(2));
 assert.deepEqual(carrier.takeoff.inputs.counted_once,{rule:'opening_counted_once',count:12,counted_on:'outside',outside:12,inside:4,outside_rows:3,inside_rows:3});
 assert.equal(carrier.takeoff.inputs.own_count,5);assert.equal(carrier.takeoff.inputs.count,12);assert.equal(carrier.takeoff.inputs.quantity_source,'counted_once');
 assert.equal(carrier.takeoff.formula,'counted once per property: 12 from outside (3 rows); the 4 counted from inside (3 rows) are the same openings seen from the other side');
 const folded=items.filter(a=>a.label==='window'&&a!==carrier);
 assert.deepEqual(carrier.takeoff.inputs.same_item,{role:'carrier',components:folded.map(a=>a.component_id),by:['basis']});
 assert.deepEqual(carrier.review_reasons,['site:COUNT_SUMMED_OVER_VIEWS','site:SAME_ITEM_CARRIER:Kitchen, Living room, Primary bedroom, Street, Side yard (the photographs count 12 from outside and 4 from inside)']);
 assert.deepEqual(carrier.review_codes,['BASIS-CHECK-071','BASIS-CHECK-070']);
 // A folded row: quantity 0 in the carrier's unit, no dollars of its own, naming the carrier.
 for(const a of folded){
  assert.equal(a.takeoff.quantity,'0.00');assert.equal(a.takeoff.unit,'EA');
  assert.equal(a.takeoff.formula,`counted once per property: see asset ${carrier.id}`);
  assert.deepEqual(a.takeoff.inputs.same_item,{role:'with',asset:carrier.id,component:carrier.component_id,by:'basis',rule:'opening_counted_once'});
  assert.equal(a.takeoff.inputs.measured_with_asset,carrier.id);assert.equal(a.takeoff.inputs.quantity_source,'same_item');
  assert.equal(a.takeoff.inputs.count,at(plain,'window',a.room.name).count,'keeps its own count');
  assert.equal(a.cost.unit_cost,null);assert.equal(a.cost.total,'0.00');
  assert.equal(a.cost.source_row,`same item as asset ${carrier.id}: its dollars are on that row`);
  assert.equal(a.cost.trail.kind,'same_item');assert.deepEqual(a.cost.trail.item,{asset:carrier.id,component:carrier.component_id,by:'basis',rule:'opening_counted_once'});
  assert.deepEqual(a.review_reasons,['site:SAME_ITEM_FOLDED:Front yard']);assert.deepEqual(a.review_codes,['BASIS-CHECK-069']);
 }
 // The site items: suggested only, priced (or not) exactly as before.
 const street=at(items,'driveway','Street');
 for(const room of ['Front yard','Side yard']){
  const a=at(items,'driveway',room);
  assert.deepEqual(a.takeoff.inputs.same_item_suggested,{asset:street.id,component:street.component_id});
  assert.deepEqual(a.review_reasons,['cross:COST_NEEDS_QUANTITY','site:SAME_ITEM_SUGGESTED']);
  assert.equal(a.cost.total,at(plain,'driveway',room).cost.total);
 }
 assert.equal(at(items,'fence','Street').takeoff.inputs.same_item_suggested.asset,at(items,'fence','Exterior & pool').id,'the first row of the label is named');
 // Equipment in two outside groups: asked about, priced in full meanwhile.
 const ac=at(items,'ac_condenser','Side yard');assert.equal(ac.takeoff.inputs.same_item_suggested.asset,at(items,'ac_condenser','Front yard').id);assert.equal(ac.cost.total,at(plain,'ac_condenser','Side yard').cost.total);
 // Every other row is what it was.
 const touched=new Set(['window','driveway','fence','ac_condenser']),key=a=>JSON.stringify([a.id,a.takeoff.quantity,a.cost.total,a.review_reasons]);
 const rows=l=>l.filter(a=>a.component_id&&!touched.has(a.label));
 assert.deepEqual(rows(items).map(key),rows(plain).map(key));
 // The schedule's dollars: 16 windows priced as 12. The building model's shell row carves the
 // itemized openings out of the building's cost, so the 4 windows' dollars go back to it and the
 // schedule's total is the building's, as before.
 const shell=l=>l.find(a=>!a.component_id&&/: shell$/.test(a.category||''));
 assert.equal(Math.round(Number(shell(items).cost.total)*100)-Math.round(Number(shell(plain).cost.total)*100),unit*4);
 assert.equal(sumTotal(items),sumTotal(plain));
});

test('&same=once: the driveway and the fence are one row each, the folds flagged on both rows',async()=>{
 const {items}=await sample({same:'once'});
 const street=at(items,'driveway','Street'),pool=at(items,'fence','Exterior & pool');
 assert.deepEqual(street.review_reasons,['cross:COST_NEEDS_QUANTITY','site:SAME_ITEM_CARRIER:Front yard, Side yard']);
 assert.deepEqual(street.takeoff.inputs.same_item,{role:'carrier',components:['Front yard','Side yard'].map(r=>at(items,'driveway',r).component_id),by:['basis']});
 assert.equal(street.cost.total,null,'the row that carries still waits for its measurement');
 for(const room of ['Front yard','Side yard']){
  const a=at(items,'driveway',room);
  assert.deepEqual(a.takeoff.inputs.same_item,{role:'with',asset:street.id,component:street.component_id,by:'basis',rule:'once_per_property'});
  assert.equal(a.takeoff.formula,`counted once per property: see asset ${street.id}`);
  assert.deepEqual(a.review_reasons,['site:SAME_ITEM_FOLDED:Street'],'a folded row is never asked for a price');
  assert.equal(a.cost.total,'0.00');
 }
 assert.deepEqual(at(items,'fence','Side yard').review_reasons,['site:SAME_ITEM_FOLDED:Exterior & pool']);
 assert.match(pool.review_reasons.join('|'),/site:SAME_ITEM_CARRIER:Street, Side yard/);
 // The second list (patio, porch...) is never folded, and the sample has one of each.
 assert.equal(at(items,'patio','Exterior & pool').takeoff.inputs.same_item,undefined);
});

test('&same=linked: an earlier revision’s links stand, with the material sentence and a row apart',async()=>{
 const {items,study}=await sample({same:'linked'});
 const side=at(items,'fence','Side yard'),pool=at(items,'fence','Exterior & pool');
 assert.deepEqual(side.takeoff.inputs.same_item,{role:'with',asset:pool.id,component:pool.component_id,by:'engineer',rule:'same_item_as'});
 assert.equal(side.takeoff.formula,`the same item, set by the engineer: see asset ${pool.id}`);
 assert.deepEqual(side.takeoff.inputs.item_link,{from_asset_id:side.id,revision:study.revision,reason:'The same fence as the pool’s; it runs along the side lot line',same_as_component:pool.component_id});
 assert.ok(!side.review_reasons.some(r=>r.startsWith('site:')),'a link of the engineer’s is not flagged');
 assert.deepEqual(pool.takeoff.inputs.same_item,{role:'carrier',components:[side.component_id],by:['engineer']});
 assert.equal(side.takeoff.inputs.material_not_priced,'An engineer set this row’s material to metal. The item’s quantity is carried by the row in "Exterior & pool", so the item is priced and printed as wood, that row’s material.'.replace(/’/g,"'"));
 assert.match(pool.takeoff.inputs.material_not_priced,/^An engineer set this item's material to metal on the row in "Side yard"\. The quantity is carried by this row, so the item is priced and printed as wood, this row's material\.$/);
 for(const a of [side,pool])assert.ok(a.review_reasons.includes('cost:ENGINEER_MATERIAL_NOT_PRICED')&&a.review_codes.includes('BASIS-COST-010'));
 const front=at(items,'driveway','Front yard');assert.equal(front.takeoff.inputs.item_link.own,true);assert.equal(front.takeoff.inputs.same_item_suggested,undefined,'its own item: never asked again');
 // The bedroom's windows priced by the engineer stand apart; the carrying row holds the rest.
 const bed=at(items,'window','Primary bedroom'),carrier=at(items,'window','Front yard');
 assert.equal(bed.takeoff.quantity,'2');assert.equal(bed.cost.total,'4800.00');assert.deepEqual(bed.review_reasons,['site:COUNT_ROW_APART:Front yard']);
 assert.equal(carrier.takeoff.quantity,'10');
 assert.deepEqual(carrier.takeoff.inputs.counted_once.apart,[{component:bed.component_id,count:2,by:'photographs',why:['unit price']}]);
 assert.equal(carrier.takeoff.inputs.counted_once.carried,10);
 assert.match(carrier.takeoff.formula,/; less 2 on the row in Primary bedroom \(unit price\), which the engineer set and which stands on its own line, taken to be among the 12: this row holds the other 10$/);
 assert.ok(carrier.review_reasons.includes('site:COUNT_ROW_APART:Primary bedroom'));
});

test('the engineer’s links go through the decision route and stand in the next revision',async()=>{
 const x=await sample({same:'suggest'});
 const street=at(x.items,'fence','Street'),pool=at(x.items,'fence','Exterior & pool'),side=at(x.items,'driveway','Side yard'),dw=at(x.items,'driveway','Street');
 let r=await x.decide([{entity_type:'asset',entity_id:street.id,after:{same_item_as:pool.id},reason:'Same fence'},{entity_type:'asset',entity_id:side.id,after:{own_item:true},reason:'The side yard parking pad'}]);
 assert.equal(r.status,202,JSON.stringify(r.body));
 let y=await x.load();
 const s2=at(y.items,'fence','Street');
 assert.deepEqual(s2.takeoff.inputs.same_item,{role:'with',asset:pool.id,component:pool.component_id,by:'engineer',rule:'same_item_as'});
 assert.deepEqual(s2.takeoff.inputs.item_link,{from_asset_id:street.id,revision:y.study.revision,reason:'Same fence',same_as_component:pool.component_id});
 assert.deepEqual(s2.review_reasons,[],'no flag on a link of the engineer’s; a folded row is not asked for a price');
 assert.equal(s2.provenance?.origin==='engineer_modified',false,'a link alone is not an edit of the row’s values');
 const d2=at(y.items,'driveway','Side yard');assert.equal(d2.takeoff.inputs.item_link.own,true);assert.equal(d2.takeoff.inputs.same_item_suggested,undefined);
 assert.equal(at(y.items,'driveway','Front yard').takeoff.inputs.same_item_suggested.asset,dw.id,'the others are still asked about');
 // Undo: same_item_as null clears the link; own_item false the other.
 r=await x.decide([{entity_type:'asset',entity_id:street.id,after:{same_item_as:null},reason:'Not the same'},{entity_type:'asset',entity_id:side.id,after:{own_item:false},reason:'Back to Basis'}],y.study);
 assert.equal(r.status,202,JSON.stringify(r.body));y=await x.load();
 assert.equal(at(y.items,'fence','Street').takeoff.inputs.item_link,undefined);assert.equal(at(y.items,'fence','Street').takeoff.inputs.same_item_suggested.asset,pool.id);
 assert.equal(at(y.items,'driveway','Side yard').takeoff.inputs.item_link,undefined);
 // Reset clears a link too.
 r=await x.decide([{entity_type:'asset',entity_id:street.id,after:{same_item_as:pool.id},reason:'Same'}],y.study);y=await x.load();
 r=await x.decide([{entity_type:'asset',entity_id:street.id,after:{reset:true},reason:'Undo'}],y.study);assert.equal(r.status,202);y=await x.load();
 assert.equal(at(y.items,'fence','Street').takeoff.inputs.item_link,undefined);
 // A quantity or a unit price standing on a row is set aside while its link stands.
 r=await x.decide([{entity_type:'asset',entity_id:dw.id,after:{quantity:640,quantity_unit:'SF',quantity_source:'tape'},reason:'Measured'}],y.study);y=await x.load();
 const front=at(y.items,'driveway','Front yard');
 r=await x.decide([{entity_type:'asset',entity_id:dw.id,after:{same_item_as:front.id},reason:'Same driveway'}],y.study);assert.equal(r.status,202,JSON.stringify(r.body));y=await x.load();
 const linked=at(y.items,'driveway','Street');assert.equal(linked.takeoff.inputs.same_item.quantity_set_aside,true);assert.equal(linked.cost.total,'0.00');
});

test('the decision route refuses a link as the API does (422, before anything is recorded)',async()=>{
 const x=await sample({same:'suggest'});
 const a=at(x.items,'fence','Street'),b=at(x.items,'fence','Exterior & pool'),building=x.items.find(i=>!i.component_id);
 const refuse=async(corrections,type,re)=>{const r=await x.decide(corrections);assert.equal(r.status,422,JSON.stringify(corrections));const e=r.body.errors[0];assert.equal(e.type,type);assert.match(e.detail,re)};
 await refuse([{entity_type:'asset',entity_id:a.id,after:{same_item_as:a.id},reason:'x'}],'correction_target',/names the row itself/);
 await refuse([{entity_type:'asset',entity_id:a.id,after:{same_item_as:'5a360001-0000-4000-8000-0000000009ff'},reason:'x'}],'correction_target',/is not an asset of revision/);
 await refuse([{entity_type:'asset',entity_id:a.id,after:{same_item_as:'not-an-id'},reason:'x'}],'correction_value',/must be the id of another row's asset/);
 await refuse([{entity_type:'asset',entity_id:a.id,after:{same_item_as:b.id,own_item:true},reason:'x'}],'correction_value',/say opposite things/);
 await refuse([{entity_type:'asset',entity_id:a.id,after:{same_item_as:b.id,quantity:10,quantity_unit:'LF',quantity_source:'tape'},reason:'x'}],'correction_value',/holds no quantity of its own/);
 await refuse([{entity_type:'asset',entity_id:a.id,after:{own_item:'yes'},reason:'x'}],'correction_value',/own_item must be true, false or null/);
 await refuse([{entity_type:'asset',entity_id:a.id,after:{same_item_as:b.id},reason:'x'},{entity_type:'asset',entity_id:b.id,after:{same_item_as:a.id},reason:'x'}],'correction_target',/a circle/);
 await refuse([{entity_type:'asset',entity_id:a.id,after:{same_item_as:b.id},reason:'x'},{entity_type:'component_remove',entity_id:b.component_id,after:{},reason:'Not ours'}],'correction_target',/a row this decision removes/);
 if(building)await refuse([{entity_type:'asset',entity_id:building.id,after:{own_item:true},reason:'x'}],'correction_value',/row of the building model/);
 const y=await x.load();assert.equal(y.study.revision,x.study.revision,'nothing recorded');
});
