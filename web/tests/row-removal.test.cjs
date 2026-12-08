// Removing a row at the assets review, and the rows with no price by kind (EVAL_REPORT 114;
// web/live/row-removal.js): which rows are unpriced and what each needs, the correction as the API
// takes it, the panel's texts and actions, the Assets table's row for a queued removal, and the
// sample API following docs/api/REVIEW_RULES.md 7.2 (a removal at assets_review leaves the row out
// of the next revision; a removal and a correction of the same row are refused together).
const {test}=require('node:test');const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const WEB=path.join(__dirname,'..'),read=f=>fs.readFileSync(path.join(WEB,f),'utf8');
const RR=require('../live/row-removal.js'),A=require('../live/sample-api.js'),PM=require('../live/property-model.js');
const NOW=Date.parse('2026-11-23T20:00:00Z');
const text=html=>html.replace(/<[^>]+>/g,' ').replace(/\s+/g,' ').replace(/&amp;/g,'&').replace(/&#39;/g,"'").trim();

// Rows as GET .../assets serves them on a real study (live run 8).
const row=(id,label,{component=true,total=null,priced_per=null,reasons=[],room='Living'}={})=>({id,component_id:component?'c-'+id:null,label,category:label,room:{name:room},review_reasons:reasons,
 takeoff:{quantity:'1.0000',unit:'EA'},cost:{total,trail:{kind:total===null?'unpriced':'unit_price',base:null,priced_per}}});
const ITEMS=[row('1','furniture'),row('2','furniture'),row('3','furniture'),row('4','other'),row('5','driveway',{priced_per:'SF',reasons:['cross:COST_NEEDS_QUANTITY']}),
 row('6','fence',{priced_per:'LF',reasons:['cross:COST_NEEDS_QUANTITY']}),row('7','countertop',{reasons:['input:cabinet_run']}),row('8','window',{total:'512.00'}),
 row('9',null,{component:false})];// a concealed row of the structure model: no component, never removed

test('the unpriced rows by kind: most rows first, what each needs, concealed and priced rows left out',()=>{
 const k=RR.kinds(ITEMS,new Map());
 assert.deepEqual(k.map(g=>[g.label,g.rows.length,g.need.kind,g.need.unit]),[['furniture',3,'no-row',null],['countertop',1,'input',null],['driveway',1,'measure','SF'],['fence',1,'measure','LF'],['other',1,'no-row',null]]);
 assert.equal(RR.need(ITEMS[4]).text,'priced per SF: measure its area');assert.equal(RR.need(ITEMS[5]).text,'priced per LF: measure its length');
 assert.equal(RR.unpriced(ITEMS[7]),false,'a priced row');assert.equal(RR.unpriced(ITEMS[8]),false,'a concealed row is not removable');
 assert.deepEqual(RR.kinds([],null),[]);assert.deepEqual(RR.kinds(null,null),[]);
});

test('the correction is the API’s: the component’s id, after {}, the reason trimmed and required',()=>{
 const c=RR.removalCorrection(ITEMS[0],'  Furniture: not real property.  ',{title:'Furniture'});
 assert.deepEqual({entity_type:c.entity_type,entity_id:c.entity_id,after:c.after,reason:c.reason,key:c.key},{entity_type:'component_remove',entity_id:'c-1',after:{},reason:'Furniture: not real property.',key:'component_remove:c-1'});
 assert.equal(c.before.label,'furniture');assert.equal(c.before.room,'Living');
 for(const bad of ['',' ',null,undefined,'x'.repeat(501)])assert.equal(RR.removalCorrection(ITEMS[0],bad),null,`reason ${JSON.stringify(String(bad).slice(0,8))}`);
 assert.equal(RR.removalCorrection(ITEMS[8],'why'),null,'a concealed row has no component to remove');
});

test('the panel: the count, what holds the report, each kind’s need and action; a removed kind is struck with Undo',()=>{
 const blockers=[{code:'unpriced',assets:6}];
 const html=RR.panelHtml(ITEMS,{open:true,corrections:new Map(),blockers}),t=text(html);
 assert.match(t,/^7 rows have no price yet The report is withheld until each one is priced or removed\. Measure the ones the cost table prices by area or length, set a price where you have one, and remove what does not belong in the study\./);
 assert.match(t,/Furniture 3 rows No row in the cost table: set a price, or remove it\. Show Remove all 3/);
 assert.match(t,/Driveway 1 row Priced per SF: measure its area\. Show Remove it/);
 assert.deepEqual([...html.matchAll(/data-live="rows-remove" data-value="(\w+)"/g)].map(m=>m[1]),['furniture','countertop','driveway','fence','other']);
 // two of the three furniture rows queued, then all three
 const some=new Map([RR.removalCorrection(ITEMS[0],'x'),RR.removalCorrection(ITEMS[1],'x')].map(c=>[c.key,c]));
 assert.match(text(RR.panelHtml(ITEMS,{open:true,corrections:some,blockers})),/^5 of 7 rows still have no price .*2 rows are set to be removed; 5 rows are left\. Furniture 3 rows · 2 removed .* Show Remove it/);
 const all=new Map(ITEMS.slice(0,3).map(a=>RR.removalCorrection(a,'x')).map(c=>[c.key,c]));
 const done=RR.panelHtml(ITEMS,{open:true,corrections:all,blockers});
 assert.match(done,/class="rr-kind is-removed"><div><strong>Furniture<\/strong>/);assert.match(done,/data-live="rows-remove-undo" data-value="furniture">Undo</);
 assert.doesNotMatch(done,/data-live="rows-remove" data-value="furniture"/);
 // a row the engineer measured, typed or priced is answered, not left; a price does not answer a missing quantity
 const answered=new Map([...all,[ITEMS[4].id,{after:{measurement:{unit:'SF'}}}],[ITEMS[5].id,{after:{quantity:118,quantity_unit:'LF',quantity_source:'tape'}}],[ITEMS[6].id,{after:{unit_cost:40,unit_cost_source:'quote'}}],[ITEMS[3].id,{after:{unit_cost:250,unit_cost_source:'quote'}}]]);
 const at=text(RR.panelHtml(ITEMS,{open:true,corrections:answered,blockers}));
 assert.match(at,/3 rows are set to be removed and 3 rows are measured or priced; 1 row is left\./);
 assert.match(at,/Driveway 1 row · 1 measured Priced per SF: measure its area\. Answered · Review & send Show/);
 assert.match(at,/Other 1 row · 1 priced No row in the cost table/);
 assert.match(at,/Countertop 1 row A quantity the takeoff could not work out: enter it\. Show Remove it/,'a price alone leaves the countertop unanswered');
 assert.equal(RR.pendingFix(ITEMS[6],answered),false);assert.equal(RR.pendingFix(ITEMS[3],answered),true);
 const every=new Map([...answered,[ITEMS[6].id,{after:{quantity:14,quantity_unit:'SF',quantity_source:'photos'}}]]);
 assert.match(text(RR.panelHtml(ITEMS,{open:true,corrections:every,blockers})),/^Every row without a price is answered .*none are left: send them with Review & send\./);
 // a closed review: the list, no actions; nothing unpriced: nothing shown; no blocker: no "withheld"
 assert.doesNotMatch(RR.panelHtml(ITEMS,{open:false,corrections:new Map(),blockers}),/data-live=/);
 assert.equal(RR.panelHtml([ITEMS[7],ITEMS[8]],{open:true}),'');
 assert.doesNotMatch(text(RR.panelHtml(ITEMS,{open:true,blockers:[]})),/withheld/);
 assert.match(text(RR.panelHtml([ITEMS[3]],{open:true,blockers})),/^1 row has no price yet/);
});

/* ---------- the sample API, through the real API client ---------- */
async function sample(){
 const s=A.create({state:'assets',now:()=>NOW,delayMs:0,fetchAsset:p=>fs.readFileSync(path.join(WEB,p))});
 const api=require('../live/api-client.js').createClient({baseUrl:s.base,fetchImpl:(u,i)=>s.fetch(u,i),getToken:async()=>'t'});
 const study=await api.getStudy(s.mainStudyId()),items=(await api.assets(study.id,study.revision)).items;
 const decide=corrections=>api.request('POST',`/v1/studies/${study.id}/decisions`,{body:{stage:'assets_review',revision:study.revision,decision:'reject',corrections},headers:{'Idempotency-Key':'k-'+Math.random()}});
 return {s,api,study,items,decide};
}
const body=c=>({entity_type:c.entity_type,entity_id:c.entity_id,after:c.after,reason:c.reason});

// EVAL_REPORT 117 (docs/api/COST_MATERIALS.md): a row whose material the cost table has no row for
// is unpriced with cost:MATERIAL_ROW_MISSING, and the result's blocker for it is cost_material.
const MATERIAL=[row('20','window',{reasons:['rule:window','cost:MATERIAL_ROW_MISSING']}),row('21','window',{reasons:['cost:MATERIAL_ROW_MISSING']}),row('22','wall_finish',{reasons:['cost:MATERIAL_ROW_MISSING']}),row('23','window',{total:'560.00',reasons:['cost:MATERIAL_ASSUMED']})];
test('a row with no cost row for its material has its own need, and its blocker withholds the report',()=>{
 const n=RR.need(MATERIAL[0]);
 assert.deepEqual([n.kind,n.unit,n.text],['no-material-row',null,'the cost table has no row for this material: correct the material, set a price, or remove it']);
 assert.equal(RR.need(ITEMS[0]).kind,'no-row','a label with no cost row at all keeps its own wording');
 assert.equal(RR.need(row('30','driveway',{priced_per:'SF',reasons:['cost:MATERIAL_ROW_MISSING']})).kind,'measure','a row that needs a quantity first says so');
 assert.equal(RR.unpriced(MATERIAL[3]),false,'a row priced on an assumed material is priced');
 const k=RR.kinds(MATERIAL,new Map());
 assert.deepEqual(k.map(g=>[g.label,g.rows.length,g.need.kind]),[['window',2,'no-material-row'],['wall_finish',1,'no-material-row']]);
 // cost_material alone withholds the report: the panel says so and gives this row's fix.
 const t=text(RR.panelHtml(MATERIAL,{open:true,corrections:new Map(),blockers:[{code:'cost_material',assets:3}]}));
 assert.match(t,/^3 rows have no price yet The report is withheld until each one is priced or removed\. /);
 assert.match(t,/Window 2 rows The cost table has no row for this material: correct the material, set a price, or remove it\. Show Remove all 2/);
 assert.doesNotMatch(t,/No row in the cost table/);
 // A blocker of another kind (an unverified draft) is not about these rows: no withheld sentence.
 assert.doesNotMatch(text(RR.panelHtml(MATERIAL,{open:true,corrections:new Map(),blockers:[{code:'measure:draft_unverified',assets:1}]})),/The report is withheld/);
 for(const code of ['unpriced','cost_material','input:gla'])assert.equal(RR.holdsReport({code}),true,code);
 for(const code of ['unclassified','measure:draft_unverified',undefined])assert.equal(RR.holdsReport({code}),false,String(code));
});

test('a price answers a row with no row for its material; a quantity does not',()=>{
 const priced=new Map([['20',{after:{unit_cost:410,unit_cost_source:'the cost book’s aluminum window line'}}]]);
 assert.equal(RR.pendingFix(MATERIAL[0],priced),true);
 assert.equal(RR.pendingFix(MATERIAL[0],new Map([['20',{after:{quantity:4,quantity_unit:'EA'}}]])),false,'the quantity was never what is missing');
 const t=text(RR.panelHtml(MATERIAL,{open:true,corrections:priced,blockers:[{code:'cost_material',assets:3}]}));
 assert.match(t,/1 row is measured or priced; 2 rows are left\./);assert.match(t,/Window 2 rows · 1 priced/);
});

test('the sample with &costrow=material: the bedroom windows have no row for their material, and a price answers them',async()=>{
 const s=A.create({state:'assets',now:()=>NOW,delayMs:0,costMaterial:true,fetchAsset:p=>fs.readFileSync(path.join(WEB,p))});
 const api=require('../live/api-client.js').createClient({baseUrl:s.base,fetchImpl:(u,i)=>s.fetch(u,i),getToken:async()=>'t'});
 const study=await api.getStudy(s.mainStudyId()),items=(await api.assets(study.id,study.revision)).items;
 const rows=items.filter(a=>a.review_reasons.includes(RR.NO_MATERIAL_ROW));
 assert.deepEqual(rows.map(a=>[a.label,a.room.room_type,a.cost.total]),[['window','bedroom',null]]);
 assert.equal(RR.need(rows[0]).kind,'no-material-row');
 assert.ok(items.some(a=>a.label==='window'&&a.room.room_type!=='bedroom'&&a.cost.total),'the other windows stay priced');
 const result=await api.request('GET',`/v1/studies/${study.id}/result`);
 assert.deepEqual((result.body||result).blockers.map(b=>[b.code,b.assets]),[['cost_material',1]]);
 assert.match(text(RR.panelHtml(items,{open:true,blockers:(result.body||result).blockers})),/The cost table has no row for this material: correct the material, set a price, or remove it\./);
 // Without the option the sample is unchanged: every window is priced.
 const plain=A.create({state:'assets',now:()=>NOW,delayMs:0,fetchAsset:p=>fs.readFileSync(path.join(WEB,p))});
 const api2=require('../live/api-client.js').createClient({baseUrl:plain.base,fetchImpl:(u,i)=>plain.fetch(u,i),getToken:async()=>'t'});
 const st2=await api2.getStudy(plain.mainStudyId());
 assert.ok((await api2.assets(st2.id,st2.revision)).items.filter(a=>a.label==='window').every(a=>a.cost.total));
 // A unit price answers the row: priced, and the reason goes.
 const decide=corrections=>api.request('POST',`/v1/studies/${study.id}/decisions`,{body:{stage:'assets_review',revision:study.revision,decision:'reject',corrections},headers:{'Idempotency-Key':'k-cm'}});
 await decide([{entity_type:'asset',entity_id:rows[0].id,after:{unit_cost:1650,unit_cost_source:'cost book line for a wood window'},reason:'Wood window price.'}]);
 const next=await api.getStudy(study.id),again=(await api.assets(next.id,next.revision)).items.find(a=>a.component_id===rows[0].component_id);
 assert.ok(again.cost.total,'priced by the engineer');assert.ok(!again.review_reasons.includes(RR.NO_MATERIAL_ROW));
});

test('the sample API takes a removal at the assets review: the row is not in the next revision, the rest is',async()=>{
 const x=await sample(),target=x.items.find(a=>RR.unpriced(a))||x.items.find(a=>a.component_id);
 assert.ok(target,'the sample has a row to remove');
 await x.decide([body(RR.removalCorrection(target,'Not part of the real property.'))]);
 const next=await x.api.getStudy(x.study.id);assert.equal(next.revision,x.study.revision+1);
 const after=(await x.api.assets(next.id,next.revision)).items;
 assert.ok(!after.some(a=>a.component_id===target.component_id),'no asset for the removed row');
 assert.equal(after.filter(a=>a.component_id).length,x.items.filter(a=>a.component_id).length-1,'every other row is built');
});

test('the sample API refuses what the API refuses: no reason, fields in after, the same row removed and corrected',async()=>{
 const x=await sample(),target=x.items.find(a=>a.component_id);
 const refused=async(corrections,type)=>{try{await x.decide(corrections);assert.fail('accepted')}catch(e){assert.equal(e.status,422);if(type)assert.ok(JSON.stringify(e.body||e.problem||e.errors||e.message).includes(type),`${type}: ${JSON.stringify(e.body||e.message).slice(0,200)}`)}};
 await refused([{entity_type:'component_remove',entity_id:target.component_id,after:{}}],'correction_reason');
 await refused([{entity_type:'component_remove',entity_id:target.component_id,after:{count:2},reason:'x'}]);
 await refused([{entity_type:'asset',entity_id:target.id,after:{bucket:'y5',recovery_period:'5'}},body(RR.removalCorrection(target,'x'))],'correction_duplicate');
 await refused([{entity_type:'component_remove',entity_id:target.id,after:{},reason:'x'}],'correction_target');// the asset's id is not the row's
 assert.equal((await x.api.getStudy(x.study.id)).revision,x.study.revision,'nothing was written');
});

/* ---------- the Assets page (web/live/new-design.js) with a removal queued ---------- */
test('the Assets page: the panel, a queued removal struck in the table with its reason and Undo, counted as edited',async()=>{
 const x=await sample(),study=x.study,cache=new Map(),corrections=new Map();
 const load=(key,fn)=>{if(cache.has(key))return cache.get(key);const e={done:false};cache.set(key,e);e.promise=Promise.resolve().then(fn).then(d=>{e.data=d;e.done=true},err=>{e.error=err;e.done=true});return e};
 const Live={api:x.api,caps:PM.caps({traced_measurement:true}),state:{cache,studyId:study.id,study,docId:null,corrections:{assets_review:corrections}},screens:{},actions:{},afterRender:[],beforeRender:[],load,
  invalidate(){},withStudy:fn=>fn(study),me:()=>({memberships:[{org_id:study.org_id,role:'owner'}]}),steps:()=>'',decisionBar:()=>'',ensureAssetsDraft(){},resultScreen:()=>'',
  route:(s,id,doc)=>`#${s}${id?'/'+id:''}${doc?'/'+doc:''}`,when:v=>String(v||'—'),loading:t=>`<div class="live-state">${t}</div>`,failed:e=>`<div role="alert">${e?.message}</div>`,render(){},screen:()=>'assets',
  labelName:l=>RR.human(l),gateOpen:stage=>study.current_stage===stage&&study.status==='waiting_review',guarded:async(n,fn)=>fn(),errorText:e=>e?.message||'',
  addCorrection:(stage,c)=>corrections.set(c.key,c),pendingCorrection:(stage,key)=>corrections.get(key)||null,dropCorrection:(stage,key)=>corrections.delete(key),studyTools:()=>''};
 const g={BASIS_CONFIG:{mode:'live'},BasisLive:Live,BasisPropertyModel:PM,BasisReasons:require('../live/review-reasons.js'),BasisReviewOrganization:require('../review-organization.js'),BasisResultView:require('../live/result-view.js'),BasisReport:require('../live/report.js'),BasisGates:require('../live/gates.js'),
  Intl,URL,Date,Promise,Map,Set,JSON,Math,Number,String,Array,Object,Boolean,RegExp,Error,BigInt,encodeURIComponent,decodeURIComponent,console,setTimeout:()=>0,clearTimeout(){},matchMedia:()=>({matches:false}),
  icon:()=>'<svg></svg>',heading:(t,d,a)=>`<h1>${t}</h1>${a||''}`,toast(){},esc:s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
  root:{addEventListener(){},querySelector:()=>null},state:{screen:'assets'},assets(){},assetDetail(){},document:{addEventListener(){},querySelector:()=>null,querySelectorAll:()=>[],getElementById:()=>null,hidden:false}};
 g.globalThis=g;vm.createContext(g);for(const f of ['live/new-design.js','live/row-removal.js'])vm.runInContext(read(f),g);
 const page=async()=>{for(let i=0;i<8;i++){g.assets();const open=[...cache.values()].filter(e=>!e.done);if(!open.length)break;await Promise.all(open.map(e=>e.promise))}return g.assets()};
 const before=await page(),unpriced=x.items.filter(a=>RR.unpriced(a));
 assert.ok(unpriced.length>=1,'the sample has unpriced rows');
 assert.match(text(before),new RegExp(`${unpriced.length} rows? ha(s|ve) no price yet`));
 const target=unpriced[0];corrections.set(target.id,{key:target.id,entity_type:'asset',entity_id:target.id,after:{bucket:'y5'}});// a pending edit of the same row
 // queue the removal as the dialog does: the edit of that row is dropped, the removal added
 const c=RR.removalCorrection(target,'Not part of the real property.');corrections.delete(target.id);Live.addCorrection('assets_review',c);
 const html=await page(),tr=html.split('<tr').find(r=>r.includes('live-row-removed'))||'';
 assert.match(tr,/Removed by you · pending/);assert.match(tr,/“Not part of the real property\.”/);assert.match(tr,new RegExp(`data-live="row-remove-undo" data-value="${target.id}">Undo<`));
 assert.doesNotMatch(tr,/data-live="edit-asset"/,'a removed row is not edited');
 assert.match(html,/Edited <span>1<\/span>/,'counted with the edits');
 // Undo: the row is back as it was
 g.BasisLive.actions['row-remove-undo'](null,target.id);assert.equal(corrections.size,0);
 assert.doesNotMatch(await page(),/live-row-removed/);
});
