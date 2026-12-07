// The Assets page's words and layout for one item seen in several photo groups (live/same-items.js),
// read from the sample's &same= rows (live/sample-same-items.js), which take the API's shapes
// (docs/api/REVIEW_RULES.md 7.6 and 7.7, docs/api/OVERRIDES.md 9, docs/api/REVISIONS.md 8).
const {test}=require('node:test');const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const WEB=path.join(__dirname,'..'),A=require('../live/sample-api.js'),SI=require('../live/same-items.js');
const R=require('../live/review-reasons.js'),EH=require('../live/error-help.js'),CAT=require('../live/error-catalogue.js');
const NOW=Date.parse('2026-11-23T20:00:00Z');
const read=f=>fs.readFileSync(path.join(WEB,f),'utf8');

async function rows(o){
 const s=A.create({state:'assets',now:()=>NOW,delayMs:0,fetchAsset:p=>fs.readFileSync(path.join(WEB,p)),...o});
 const id=s.mainStudyId(),st=(await s.call('GET',`/v1/studies/${id}`)).body;
 return (await s.call('GET',`/v1/studies/${id}/assets`,{query:{revision:st.revision,limit:500}})).body.items;
}
const at=(items,label,room)=>items.find(a=>a.label===label&&a.room?.name===room);
// Words a customer reads never name a setting, a field, a document or a provider.
const INTERNAL=/SITE_ITEMS|COUNTED_ITEMS|ROOM_OUTSIDE|EVAL_REPORT|REVIEW_RULES|same_item|own_item|item_link|counted_once|takeoff|`|OpenAI|Azure|Anthropic|Google|setting/;

test('the windows, counted once: one whole-property row with its groups under it, none at 0 and $0.00 on its own',async()=>{
 const items=await rows({same:'once'});
 const carrier=items.find(a=>a.label==='window'&&SI.isCarrier(a)),folded=items.filter(a=>a.label==='window'&&SI.isFolded(a));
 assert.ok(carrier&&folded.length>=2);
 assert.equal(SI.title(carrier),'Windows, whole property');
 const c=SI.counted(carrier);
 assert.equal(SI.carrierLine(carrier,folded,new Map(items.map(a=>[a.id,a]))),`${c.count} counted ${c.counted_on} in ${c.counted_on==='outside'?c.outside_rows:c.inside_rows} groups; ${c.counted_on==='outside'?c.inside:c.outside} seen again from ${c.counted_on==='outside'?'inside':'outside'}${(c.counted_on==='outside'?c.inside_rows:c.outside_rows)?` in ${c.counted_on==='outside'?c.inside_rows:c.outside_rows} groups`:''}`);
 assert.match(SI.carrierLine(carrier,folded),/^\d+ counted (outside|inside) in \d+ groups; \d+ seen again from (inside|outside)/);
 // Every folded row goes under its carrier when both are shown; shown alone, it stands alone.
 const all=new Set(items.map(a=>a.id)),n=SI.nest(items,all);
 assert.deepEqual(new Set(n.under.get(carrier.id).map(a=>a.id)),new Set(folded.map(a=>a.id)));
 for(const f of folded){assert.ok(n.nested.has(f.id));assert.match(SI.foldedLine(f),/^\d+ windows? seen here$/);assert.equal(SI.hostOf(f,n.byId).id,carrier.id)}
 const alone=SI.nest(items,new Set([folded[0].id]));assert.equal(alone.nested.size,0,'a filter that hides the carrier leaves the folded row on its own line');
 // The folded rows' own counts add up to what the photographs saw on that side.
 assert.ok(folded.every(f=>Number(f.takeoff.quantity)===0&&Number(f.cost.total)===0));
});

test('a driveway seen from the street and the yard: folded under once, asked about under suggest',async()=>{
 const once=await rows({same:'once'}),suggest=await rows({same:'suggest'});
 const host=once.find(a=>a.label==='driveway'&&SI.isCarrier(a)),f=once.find(a=>a.label==='driveway'&&SI.isFolded(a));
 assert.ok(host&&f);assert.equal(SI.title(host),'Driveway, whole property');
 assert.equal(SI.foldedLine(f),'the same driveway');
 assert.match(SI.carrierLine(host,once.filter(a=>a.label==='driveway'&&SI.isFolded(a))),/^seen in .+ and .+$/);
 const qs=SI.questions(suggest),dw=qs.find(q=>q.label==='driveway');assert.ok(dw);
 for(const r of dw.rows){assert.equal(SI.question(r.a,r.named),`The same driveway as the ${r.named.room.name} row?`);assert.equal(r.answer,null)}
 // A driveway waits for its measurement, so no dollars are put beside the question.
 assert.ok(dw.rows.every(r=>SI.dollars(r)===null));
 // Priced both sides: the dollars Yes takes off the schedule.
 const a={...dw.rows[0].a,cost:{total:'1200.00'}},b={...dw.rows[0].named,cost:{total:'3400.50'}};
 const q=SI.questions([a,b])[0].rows.find(r=>r.a.id===a.id);assert.deepEqual(SI.dollars(q),{here:'$1,200',there:'$3,401'});
 // An answer waiting in Review & send reads as answered.
 const answered=SI.questions(suggest,{pendingOf:id=>id===dw.rows[0].a.id?{after:{own_item:true}}:null}).find(x=>x.label==='driveway');
 assert.equal(answered.rows[0].answer,'no');
 const html=SI.questionsHtml(suggest);
 assert.match(html,/may be the same item as another row/);assert.match(html,/data-live="si-yes"/);assert.match(html,/data-live="si-no"/);
 assert.doesNotMatch(html,INTERNAL);
 assert.equal(SI.questionsHtml(await rows({})),'','nothing to ask without the switch');
});

test('Yes to all of a label, only with two or more open questions, and none once the gate is closed',()=>{
 const mk=(id,room,to)=>({id,label:'fence',room:{name:room},takeoff:{inputs:to?{same_item_suggested:{asset:to,component:'c'}}:{}},cost:{total:null}});
 const items=[mk('a','Front yard'),mk('b','Side yard','a'),mk('c','Back yard','a')];
 assert.match(SI.questionsHtml(items),/data-live="si-yes-all" data-value="fence">Yes to all 2</);
 assert.doesNotMatch(SI.questionsHtml(items,{pendingOf:id=>id==='b'?{after:{same_item_as:'a'}}:null}),/si-yes-all/);
 assert.doesNotMatch(SI.questionsHtml(items,{open:false}),/data-live/);
});

test('the Correct dialog says whose change it is before saving',async()=>{
 const items=await rows({same:'once'}),byId=new Map(items.map(a=>[a.id,a]));
 const carrier=items.find(a=>a.label==='window'&&SI.isCarrier(a)),win=items.find(a=>a.label==='window'&&SI.isFolded(a));
 const dw=items.find(a=>a.label==='driveway'&&SI.isFolded(a));
 const line=SI.scope(carrier,items);assert.equal(line.kind,'line');assert.match(line.text,/^This row is the windows line for the whole property\. A count, class, price or material you set here is the whole line’s: all \d+ windows\.$/);
 const room=SI.scope(win,items);assert.equal(room.kind,'room');assert.match(room.text,new RegExp(`the ${win.room.name}’s only`));assert.match(room.text,/To change every window, correct the whole-property row\.$/);
 assert.equal(SI.scope(dw,items).kind,'folded');
 const linked=await rows({same:'linked'}),fence=at(linked,'fence','Side yard');
 assert.equal(SI.item(fence).by,'engineer');
 const l=SI.scope(fence,linked);assert.equal(l.kind,'linked');assert.match(l.text,/^You marked this row as the same item as the Exterior & pool row/);
 // A row at 0 measured with another row (a second roof row).
 const roof={id:'r2',label:'roof',room:{name:'Garage'},takeoff:{inputs:{measured_with_asset:'r1'}}},main={id:'r1',label:'roof',room:{name:'Exterior & pool'},takeoff:{inputs:{}}};
 assert.deepEqual(SI.scope(roof,[main,roof]),{kind:'measured',host:main,text:'This row is measured with the Roof row in Exterior & pool: its quantity and dollars are on that row. A quantity you set here moves them to this row.'});
 assert.equal(SI.scope(main,[main,roof]),null);
 for(const a of items){const sc=SI.scope(a,items);if(sc)assert.doesNotMatch(sc.text,INTERNAL)}
 assert.ok(byId);
});

test('what is set aside before the engineer confirms a link',()=>{
 const a={label:'fence',takeoff:{quantity:'120',unit:'LF',inputs:{measurement:{drawn_by:'engineer:alex'}}},cost:{override:{unit_cost:'42.5'}}};
 assert.deepEqual(SI.setAside(a,{standing:{quantity:'120'}}).map(x=>x.text),['its quantity, 120 LF, which you set, is set aside','its unit price, $42.50, which you set, is set aside']);
 assert.deepEqual(SI.setAside({...a,cost:{}},{pending:{quantity:90}}).map(x=>x.what),['quantity']);
 assert.match(SI.setAside({...a,cost:{}},{pending:{quantity:90}})[0].text,/^the quantity you just set on it is dropped/);
 // Basis's own draft is not the engineer's: nothing to set aside.
 assert.deepEqual(SI.setAside({label:'fence',takeoff:{quantity:'80',inputs:{measurement:{drawn_by:'model:drafts'}}},cost:{}}),[]);
});

test('the queued fields in words, in Review & send',()=>{
 const t={id:'t',label:'driveway',room:{name:'Street'}};
 assert.deepEqual(SI.linkLines({same_item_as:'t'},{find:id=>id==='t'?t:null}),['The same item as the Driveway row in Street: it holds no quantity or dollars of its own']);
 assert.deepEqual(SI.linkLines({same_item_as:null}),['Its own row again: no longer the same item as another row']);
 assert.deepEqual(SI.linkLines({own_item:true}),['Kept as its own item: Basis no longer counts it with another row or asks about it']);
 assert.deepEqual(SI.linkLines({own_item:false}),['Back to Basis: it may be counted with another row again']);
 assert.deepEqual(SI.linkLines({category:'x'}),[]);
 // The live hook puts these lines first and leaves the rest to the page's own words.
 const src=read('live/same-items.js');
 assert.match(src,/const base=Live\.correctionLines;\s*if\(base\)Live\.correctionLines=c=>/);
 const html=read('index.html');assert.ok(html.indexOf('live/same-items.js')>html.indexOf('live/live-review.js'),'after the hook it wraps');
 assert.ok(html.indexOf('live/same-items.js')<html.indexOf('live/new-design.js'));
 assert.match(html,/live\/same-items\.css/);
});

test('every new flag in words, with no setting, field or document named',()=>{
 const reasons=['site:SAME_ITEM_SUGGESTED','site:SAME_ITEM_FOLDED:Front yard','site:SAME_ITEM_CARRIER:Street, Side yard','site:SAME_ITEM_CARRIER:Kitchen (the photographs count 12 from outside and 4 from inside)','site:COUNT_SUMMED_OVER_VIEWS','site:COUNT_BELOW_OTHER_SIDE','site:ROWS_COUNT_OVER_PROPERTY','site:COUNT_NOT_SUBTRACTED','site:COUNT_ROW_APART:Primary bedroom','site:FOLDED_ROW_DIFFERS:Street','cost:ENGINEER_MATERIAL_NOT_PRICED'];
 for(const r of reasons){const t=R.explain(r).text;assert.ok(t&&!/^Site: /.test(t),r);assert.doesNotMatch(t,INTERNAL,r)}
 assert.match(R.explain('site:SAME_ITEM_CARRIER:Kitchen (the photographs count 12 from outside and 4 from inside)').text,/The photographs count 12 from outside and 4 from inside\.$/);
 assert.match(R.explain('site:SAME_ITEM_FOLDED:Front yard').text,/the row in Front yard/);
 // Each matches its code, suffix and all, and the code's words are the plain ones.
 const codes=['BASIS-CHECK-068','BASIS-CHECK-069','BASIS-CHECK-070','BASIS-CHECK-071','BASIS-CHECK-072','BASIS-CHECK-073','BASIS-CHECK-074','BASIS-CHECK-075','BASIS-CHECK-076','BASIS-COST-010'];
 globalThis.BasisReasons=R;
 try{
  const html=EH.flags(reasons,codes);
  for(const c of codes)assert.ok(html.includes(`<code>${c}</code>`),c);
  assert.equal((html.match(/<li class="flag-row">/g)||[]).length,reasons.length,'no code left over on a row of its own');
  assert.doesNotMatch(html.replace(/<code>[^<]*<\/code>/g,''),INTERNAL);
  // A code shown without its reason still reads plainly.
  assert.doesNotMatch(EH.flags([],codes).replace(/<code>[^<]*<\/code>/g,''),INTERNAL);
 }finally{delete globalThis.BasisReasons}
 for(const c of [...codes,'BASIS-CORRECT-050']){const e=EH.explain(c);assert.ok(CAT[c],c);assert.doesNotMatch(e.what+' '+e.fix,INTERNAL,c)}
});

test('the engineer’s material that is not priced: the API’s sentence, shown as sent',async()=>{
 const items=await rows({same:'linked'});
 const with_=items.filter(a=>SI.materialNotPriced(a));assert.ok(with_.length>=1);
 for(const a of with_)assert.match(SI.materialNotPriced(a),/^An engineer set this (row's|item's) material to /);
 assert.match(read('live/live-review.js'),/SI\?\.materialNotPriced\(a\)\?`<li class="flag-row si-material-row"><p>\$\{esc\(SI\.materialNotPriced\(a\)\)\}<\/p><\/li>`/);
});

test('the page’s pieces carry no setting or document name',()=>{
 const src=read('live/same-items.js').split('/* ---------- what the API says about a row ---------- */')[1];
 // Customer strings are the template literals and quoted strings outside comments.
 const strings=(src.replace(/\/\/[^\n]*|\/\*[\s\S]*?\*\//g,'').match(/`[^`]*`|'[^'\n]*'/g)||[]).filter(t=>/[A-Za-z]{3,} [A-Za-z]{3,}/.test(t));
 for(const t of strings)assert.doesNotMatch(t.replace(/\$\{[^}]*\}/g,''),/SITE_ITEMS|COUNTED_ITEMS|EVAL_REPORT|REVIEW_RULES|OpenAI|Azure|Anthropic|Google/,t);
});

test('the cost card of a folded row: no equation at 0 and $0.00, and no asset id anywhere',async()=>{
 const V=require('../live/result-view.js'),items=await rows({same:'once'});
 const f=items.find(a=>SI.isFolded(a));
 const html=V.costTrail(f);assert.doesNotMatch(html,/\$0\.00|cost-equation/);assert.match(html,/holds no quantity or dollars of its own/);
 for(const a of items){const h=V.costTrail(a);assert.doesNotMatch(h,/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/,a.label)}
 // The asset page's facts name the row that carries it instead of 0 and $0.00.
 assert.match(read('live/live-review.js'),/<dl class="asset-facts si-facts"><div><dt>Quantity<\/dt><dd>—\$\{on\}<\/dd>/);
 assert.match(read('live/live-review.js'),/const on=`<small><a href="\$\{Live\.route\('asset-detail',s\.id,host\.id\)\}">on the \$\{esc\(SI\.group\(host\)\)\} row<\/a><\/small>`/);
});

test('Review & send says what each answer does to the dollars, given the row',()=>{
 const t={id:'t',label:'fence',room:{name:'Exterior & pool'}};
 const priced={id:'a',label:'fence',room:{name:'Street'},cost:{total:'4210.50'},takeoff:{inputs:{}}},unpriced={...priced,cost:{total:null}};
 const folded={id:'f',label:'fence',room:{name:'Side yard'},cost:{total:'0.00'},takeoff:{inputs:{same_item:{role:'with',asset:'t'}}}};
 const find=id=>id==='t'?t:null;
 assert.deepEqual(SI.linkLines({same_item_as:'t'},{find,row:priced}),['The same item as the Fence row in Exterior & pool: it holds no quantity or dollars of its own, so its $4,211 leave the schedule']);
 assert.deepEqual(SI.linkLines({same_item_as:'t'},{find,row:unpriced}),['The same item as the Fence row in Exterior & pool: it holds no quantity or dollars of its own, and it had no price']);
 assert.deepEqual(SI.linkLines({own_item:true},{row:priced}),['Kept as its own item: Basis no longer counts it with another row or asks about it; it stays on the schedule at $4,211']);
 assert.deepEqual(SI.linkLines({own_item:true},{row:folded}),['Kept as its own item: Basis no longer counts it with another row or asks about it; it then needs its own quantity and price']);
 assert.deepEqual(SI.linkLines({own_item:true},{row:unpriced}),['Kept as its own item: Basis no longer counts it with another row or asks about it; it still needs its own quantity and price']);
 // Each entry is titled with its room, so two rows of one label read apart.
 assert.match(read('live/same-items.js'),/title:`\$\{titleOf\(a\)\} · \$\{group\(a\)\}`/);
 // A folded row's Correct dialog: no 0 in its quantity field, and where its quantity is.
 assert.match(read('live/live-review.js'),/value="\$\{esc\(cur\.quantity\?\?\(folded\?'':/);
});

test('a settled row reads as settled, the picker waits for a row, and the line’s count adds up',()=>{
 const f={label:'window',takeoff:{inputs:{same_item:{role:'with',asset:'c',by:'basis'}}}};
 assert.match(SI.statusOf(f,null),/si-status-counted">Counted once</);assert.doesNotMatch(SI.statusOf(f,null),/nd-status-review/);
 const src=read('live/same-items.js');
 assert.match(src,/id="si-go" disabled>Mark as the same item<\/button>/);
 assert.match(src,/m\.querySelector\('#si-go'\)\.disabled=!e\.target\.value/);
 // The foot is shown only when the groups on the counted side sum to the line's count.
 assert.match(src,/reduce\(\(k,\[,v\]\)=>k\+v,0\)===Number\(c\.count\)\?`<tfoot><tr><td colspan="4">On this line: /);
 assert.doesNotMatch(read('live/new-design.js'),/si-child\$\{f\.needs_review/,'no amber bar on a row counted on another');
});

test('the schedule tells a group in the count from a repeat sighting, by the API’s sides',async()=>{
 assert.equal(SI.sideOf({room:{room_type:'exterior'}}),'outside');assert.equal(SI.sideOf({room:{room_type:'parking'}}),'outside');
 assert.equal(SI.sideOf({room:{room_type:'kitchen'}}),'inside');
 for(const t of ['other','ambiguous','mechanical',undefined])assert.equal(SI.sideOf({room:{room_type:t}}),null,String(t));
 const items=await rows({same:'once'}),c=items.find(a=>a.label==='window'&&SI.isCarrier(a)),k=SI.counted(c);
 const folded=items.filter(a=>a.label==='window'&&SI.isFolded(a));
 const inCount=folded.filter(f=>SI.sideOf(f)===k.counted_on),again=folded.filter(f=>SI.sideOf(f)&&SI.sideOf(f)!==k.counted_on);
 // The carrier's own group and the groups on its side add up to the line's count; the others are the other side's total.
 assert.equal(Number(SI.inputs(c).own_count)+inCount.reduce((n,f)=>n+Number(SI.inputs(f).count),0),k.count);
 assert.equal(again.reduce((n,f)=>n+Number(SI.inputs(f).count),0),k.counted_on==='outside'?k.inside:k.outside);
 const src=read('live/new-design.js');assert.match(src,/inCount===false\?'Not added':inCount\?`In the \$\{esc\(total\)\}`:'Included above'/);
 // The Correct dialog leaves out the note that the count cannot change here when the row is one of an item's rows.
 assert.match(read('live/live-review.js'),/\$\{a\.room\?\.name&&!scope\?`<p class="live-asset-route">Count wrong\?/);
});
