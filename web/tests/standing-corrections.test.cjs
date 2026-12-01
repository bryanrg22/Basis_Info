// An engineer's correction of a row stands until the engineer changes it, and "Reset to Basis AI"
// takes it back (EVAL_REPORT 114; docs/api/REVIEW_RULES.md 7.5): the sample API follows the API
// ({reset:true} alone drops the standing correction; anything beside it is refused), the row says
// it carries a standing correction (takeoff.inputs.asset_correction), and the Correct dialog offers
// the reset only for such a row.
const {test}=require('node:test');const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const WEB=path.join(__dirname,'..'),read=f=>fs.readFileSync(path.join(WEB,f),'utf8');
const A=require('../live/sample-api.js');
const NOW=Date.parse('2026-11-30T20:00:00Z');

async function sample(){
 const s=A.create({state:'assets',now:()=>NOW,delayMs:0,fetchAsset:p=>fs.readFileSync(path.join(WEB,p))});
 const api=require('../live/api-client.js').createClient({baseUrl:s.base,fetchImpl:(u,i)=>s.fetch(u,i),getToken:async()=>'t'});
 const study=async()=>api.getStudy(s.mainStudyId());
 const assets=async()=>{const st=await study();return (await api.assets(st.id,st.revision)).items};
 const reject=async corrections=>{const st=await study();return api.request('POST',`/v1/studies/${st.id}/decisions`,{body:{stage:'assets_review',revision:st.revision,decision:'reject',corrections},headers:{'Idempotency-Key':'k-'+Math.random()}})};
 return {api,study,assets,reject};
}
const standing=a=>a?.takeoff?.inputs?.asset_correction?.after||null;

test('a correction stands through later revisions, and reset alone takes the row back to Basis’s values',async()=>{
 const x=await sample(),first=await x.assets(),row=first.find(a=>a.component_id&&a.bucket==='y39'),other=first.find(a=>a.component_id&&a.id!==row.id);
 assert.ok(row&&other);assert.equal(standing(row),null,'nothing stands before the engineer corrects it');
 await x.reject([{entity_type:'asset',entity_id:row.id,after:{bucket:'y15',recovery_period:'15'},reason:'Site improvement.'}]);
 let now=(await x.assets()).find(a=>a.id===row.id);
 assert.equal(now.bucket,'y15');assert.deepEqual(standing(now),{bucket:'y15',recovery_period:'15'});
 // a second send that touches another row: the first correction is still there
 await x.reject([{entity_type:'asset',entity_id:other.id,after:{category:'Renamed by the engineer'},reason:'Clearer name.'}]);
 now=(await x.assets()).find(a=>a.id===row.id);
 assert.equal(now.bucket,'y15','the earlier correction stands');assert.deepEqual(standing(now),{bucket:'y15',recovery_period:'15'});
 assert.equal((await x.assets()).find(a=>a.id===other.id).category,'Renamed by the engineer');
 // reset: Basis's own class is back, nothing stands, the other row keeps its correction
 await x.reject([{entity_type:'asset',entity_id:row.id,after:{reset:true},reason:'The model was right.'}]);
 const after=await x.assets();now=after.find(a=>a.id===row.id);
 assert.equal(now.bucket,row.bucket);assert.equal(now.recovery_period,row.recovery_period);assert.equal(standing(now),null);
 assert.equal(after.find(a=>a.id===other.id).category,'Renamed by the engineer');
});

test('reset goes alone and is the JSON true: anything else is refused and nothing is written',async()=>{
 const x=await sample(),row=(await x.assets()).find(a=>a.component_id),rev=(await x.study()).revision;
 for(const after of [{reset:true,bucket:'y5'},{reset:1},{reset:'true'},{reset:false},{reset:null}]){
  await assert.rejects(()=>x.reject([{entity_type:'asset',entity_id:row.id,after,reason:'x'}]),e=>e.status===422,JSON.stringify(after));
 }
 assert.equal((await x.study()).revision,rev);
});

test('a reset of a row with no standing correction changes nothing about the row',async()=>{
 const x=await sample(),row=(await x.assets()).find(a=>a.component_id);
 await x.reject([{entity_type:'asset',entity_id:row.id,after:{reset:true},reason:'Nothing to drop.'}]);
 const now=(await x.assets()).find(a=>a.id===row.id);
 assert.equal(now.bucket,row.bucket);assert.equal(now.takeoff.quantity,row.takeoff.quantity);assert.equal(standing(now),null);
});

test('the Correct dialog offers the reset for a row whose correction stands, and sends {reset:true}',()=>{
 const src=read('live/live-review.js');
 // which rows: the API's record on the takeoff; a reset that stands is not a correction to reset
 const fn=new Function('return '+src.match(/Live\.standingCorrection=(a=>\{[^\n]*\});/)[1])();
 assert.deepEqual(fn({takeoff:{inputs:{asset_correction:{after:{bucket:'y15'}}}}}),{bucket:'y15'});
 for(const none of [null,{},{takeoff:null},{takeoff:{inputs:{}}},{takeoff:{inputs:{asset_correction:{after:{}}}}},{takeoff:{inputs:{asset_correction:{after:{reset:true}}}}}])assert.equal(fn(none),null,JSON.stringify(none));
 // the button: only when nothing is pending for the row (then "Reset to Basis AI" drops the pending edit instead)
 assert.match(src,/pending\('assets_review'\)\.get\(id\)\?'<button class="button quiet" id="live-reset-ai">Reset to Basis AI<\/button>':Live\.standingCorrection\(a\)\?'<button class="button quiet" id="live-reset-standing">Reset to Basis AI<\/button>':''/);
 assert.match(src,/#live-reset-standing'\)\?\.addEventListener\('click'[^\n]*\n[^\n]*entity_type:'asset',entity_id:id,before:was,after:\{reset:true\}/);
});

test('the dialog says whose value stands under each field: Basis AI’s, or the engineer’s own',()=>{
 const src=read('live/live-review.js');
 const hint=src.match(/mine=Live\.standingCorrection\(a\)\|\|\{\},ai=(\(v,\.\.\.fields\)=>`[^`]*`);/)[1];
 const make=mine=>new Function('mine','esc','return '+hint)(mine,v=>String(v));
 const none=make({}),set=make({bucket:'y15',recovery_period:'15',measurement:{}});
 assert.match(none('39-year','bucket'),/Basis AI: 39-year/);
 assert.match(set('15-year','bucket'),/Set by you: 15-year/);assert.match(set(15,'recovery_period','bucket'),/Set by you: 15/);
 assert.match(set('Sink','category'),/Basis AI: Sink/,'a field the engineer did not set is still Basis AI’s');
 assert.match(set(120,'quantity','measurement'),/Set by you: 120/,'a traced shape sets the quantity and its unit');
 assert.match(none(null,'quantity'),/Basis AI: —/);
 for(const call of ["ai(a.category,'category')","ai(BUCKETS[a.bucket]||a.bucket,'bucket')","ai(a.recovery_period,'recovery_period','bucket')","ai(a.irs_section,'irs_section')","'quantity','measurement')","ai(a.takeoff?.unit,'quantity_unit','measurement')"])assert.ok(src.includes(call),call);
});

test('a queued reset reads in words in Review & send, not as a field',()=>{
 const src=read('live/live-review.js');
 const fn=new Function('Live','return ('+src.match(/Live\.correctionLines=(c=>c\.entity_type==='asset'&&c\.after\?\.reset===true\?\[[^\]]*\])/)[1]+':null)')({});
 assert.deepEqual(fn({entity_type:'asset',before:{quantity:20.78},after:{reset:true}}),['back to Basis AI’s values (your earlier correction of this row is dropped)']);
 assert.equal(fn({entity_type:'asset',after:{bucket:'y5'}}),null,'any other correction keeps its own lines');
 assert.equal(fn({entity_type:'component',after:{reset:true}}),null,'only an asset correction resets');
});
