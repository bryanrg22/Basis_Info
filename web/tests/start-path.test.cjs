// Starting a study from the app: files, then the study inputs, then the start (EVAL_REPORT 203).
// The API refuses a start without the inputs (422 intake-required) and keeps an answered refusal
// for its Idempotency-Key, so the app asks for the inputs first and never reuses a refused key.
const {test}=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const I=require('../live/intake-view.js'),H=require('../live/error-help.js'),V=require('../live/result-view.js');
const app=fs.readFileSync(require.resolve('../live/live-app.js'),'utf8');
const intakeSource=fs.readFileSync(require.resolve('../live/intake-view.js'),'utf8');
const complete={purchase_price:'500000.00',acquisition_costs:[],land_method:'appraisal_site_value',appraisal_site_value:'90000.00',property_use:'residential_rental',dwelling_unit_income_share:'1',transient_lodging:false,placed_in_service_date:'2025-01-15',state:'VA',zip:null};
const doc=(kind,uploaded=true)=>({id:kind+Math.random(),kind,uploaded_at:uploaded?'2026-12-21T00:00:00Z':null});
// Nothing an engineer reads names a route, a code, a file or the API's word for the inputs.
const plain=text=>{for(const bad of [/\/v1\//,/\bPUT\b/,/BASIS-/,/`/,/\.md\b/,/\bintake\b/i,/\{id\}/])assert.doesNotMatch(text,bad,text)};

test('the fields a start needs are the backend’s, in its order',()=>{
 const py=fs.readFileSync(path.join(__dirname,'..','..','backEnd','basis','domain','intake.py'),'utf8');
 const block=py.slice(py.indexOf('START_REQUIRED: Final'),py.indexOf('def missing_for_start'));
 const names=[...block.matchAll(/MissingField\(\s*"([a-z_]+)"/g)].map(m=>m[1]);
 assert.equal(names.length,6);assert.deepEqual(I.START_NEEDS.map(([k])=>k),names);
});

test('what is missing: everything without inputs, only the state on stored inputs, nothing when complete',()=>{
 assert.deepEqual(I.missingForStart(null),['purchase_price','acquisition_costs','land_method','property_use','placed_in_service_date','state']);
 assert.deepEqual(I.missingForStart(undefined),I.missingForStart(null));
 assert.deepEqual(I.missingForStart(complete),[]);
 assert.deepEqual(I.missingForStart({...complete,state:null}),['state']);
 assert.deepEqual(I.missingForStart({...complete,state:''}),['state']);
 // An empty list of acquisition costs is an answer (CC = 0), not a missing field; zero is a value.
 assert.deepEqual(I.missingForStart({...complete,acquisition_costs:[]}),[]);
 assert.deepEqual(I.missingForStart({...complete,purchase_price:0}),[]);
});

test('the fields read as one phrase, without the acquisition costs beside the others',()=>{
 assert.equal(I.needs(I.missingForStart(null)),'the purchase price, the land value, the property use, the placed-in-service date and the state');
 assert.equal(I.needs(['state']),'the state');
 assert.equal(I.needs(['acquisition_costs']),'the acquisition costs');
 assert.equal(I.needs(['purchase_price','state']),'the purchase price and the state');
 assert.equal(I.needs([]),'');assert.equal(I.needs(undefined),'');
 // A name the API might add later is not shown as a raw field name.
 assert.equal(I.needs(['state','some_new_field']),'the state');
});

test('a refused start is explained in the engineer’s words, from the fields the API named',()=>{
 const refused={status:422,code:'BASIS-STUDY-001',type:'https://basis.example/problems/intake-required',errors:[{loc:['intake','purchase_price']},{loc:['intake','acquisition_costs']},{loc:['intake','land_method']},{loc:['intake','property_use']},{loc:['intake','placed_in_service_date']},{loc:['intake','state']}]};
 assert.deepEqual(I.refusedFields(refused),['purchase_price','acquisition_costs','land_method','property_use','placed_in_service_date','state']);
 const all=I.startRefusal(refused);
 assert.equal(all,'Basis cannot start this study yet. It needs the purchase price, the land value, the property use, the placed-in-service date and the state. Add them in Study inputs, then start again.');plain(all);
 const one=I.startRefusal({...refused,errors:[{loc:['intake','state']}]});
 assert.equal(one,'Basis cannot start this study yet. It needs the state. Add it in Study inputs, then start again.');plain(one);
 // The code alone, or the problem type alone, is enough; with no fields named, every one is listed.
 assert.equal(I.startRefusal({code:'BASIS-STUDY-001'}),all);assert.equal(I.startRefusal({type:'intake-required',errors:[]}),all);
 const noAppraisal=I.startRefusal({status:409,code:'BASIS-STUDY-002',type:'x/appraisal-required'});assert.match(noAppraisal,/appraisal has not finished uploading/);plain(noAppraisal);
 // Any other refusal is not this page's to explain: the caller shows the API's own text.
 for(const other of [{status:409,code:'BASIS-STUDY-010',type:'x/stale-state'},{status:0},null,undefined,new Error('Connection lost')])assert.equal(I.startRefusal(other),null);
 assert.deepEqual(I.refusedFields(null),[]);assert.deepEqual(I.refusedFields({errors:[{loc:['body','x']},{}]}),[]);
});

test('the error catalogue’s own text for the refusal names the page, not the route',()=>{
 const e=H.explain('BASIS-STUDY-001');assert.equal(e.known,true);plain(e.what);plain(e.fix);assert.match(e.fix,/Study inputs/);
 assert.equal(H.explain(null,'x BASIS-STUDY-001 y').code,'BASIS-STUDY-001');
});

test('what a study that has not started needs next: its inputs, then its appraisal, then the start',()=>{
 const files=[doc('appraisal'),doc('photo'),doc('photo')];
 assert.deepEqual(I.startState({intake:null,documents:files}),{step:'inputs',missing:I.missingForStart(null),appraisal:true,confirmed:3,total:3});
 assert.equal(I.startState({intake:{...complete,state:null},documents:files}).step,'inputs');
 assert.deepEqual(I.startState({intake:complete,documents:files}),{step:'ready',missing:[],appraisal:true,confirmed:3,total:3});
 // An appraisal registered but never confirmed is not an appraisal the start accepts (409 appraisal-required).
 assert.deepEqual(I.startState({intake:complete,documents:[doc('appraisal',false),doc('photo')]}),{step:'files',missing:[],appraisal:false,confirmed:1,total:2});
 assert.equal(I.startState({intake:complete,documents:[doc('photo')]}).step,'files');
 assert.equal(I.startState({intake:complete}).step,'files');assert.equal(I.startState({intake:complete,documents:[]}).total,0);
 // The inputs come first even with no files: the page that names them is where the engineer can act.
 assert.equal(I.startState({intake:null,documents:[]}).step,'inputs');assert.equal(I.startState(null).step,'inputs');
});

/* ---------- the start's idempotency key (live-app.js sendStart) ---------- */
function starter(answers){
 const keys=[],seen=[];let n=0;
 const ctx={BasisApi:{newKey:()=>'key-'+(++n)},api:{start:async(id,key)=>{seen.push([id,key]);keys.push(key);const a=answers.shift();if(a instanceof Error||a?.status!==undefined)throw a;return a||{started:true}}},Live:{},exports:{}};
 const from=app.indexOf(' const startKeys=new Map();'),to=app.indexOf(' Live.startStudy=sendStart;');assert(from>0&&to>from);
 vm.createContext(ctx);vm.runInContext(app.slice(from,to)+'\nexports.start=sendStart;',ctx);
 return {start:ctx.exports.start,keys,seen};
}
const refusal=status=>Object.assign(new Error('refused'),{status});
test('a refused start is never sent again under its key: the API would replay the refusal',async()=>{
 for(const status of [400,409,412,422,429,499]){
  const s=starter([refusal(status),{ok:1}]);
  await assert.rejects(s.start('a'),e=>e.status===status);await s.start('a');
  assert.notEqual(s.keys[0],s.keys[1],`a ${status} keeps its key`);
 }
});
test('a start whose outcome is unknown keeps its key, so a retry cannot start the study twice',async()=>{
 for(const failure of [refusal(0),refusal(500),refusal(503),new Error('Connection lost')]){
  const s=starter([failure,failure,{ok:1}]);
  await assert.rejects(s.start('a'));await assert.rejects(s.start('a'));await s.start('a');
  assert.equal(new Set(s.keys).size,1);
 }
});
test('each study has its own key, and a start that succeeded gives its key up',async()=>{
 const s=starter([{ok:1},{ok:1},refusal(409)]);
 await s.start('a');await s.start('b');assert.notEqual(s.keys[0],s.keys[1]);
 // A second start of a started study is a new request (the API answers that it has started), not a replay.
 await assert.rejects(s.start('a'),e=>e.status===409);assert.equal(new Set(s.keys).size,3);
 assert.deepEqual(s.seen.map(x=>x[0]),['a','b','a']);
 // Two studies refused in turn do not share or disturb each other's keys.
 const t=starter([refusal(0),refusal(422),{ok:1},{ok:1}]);
 await assert.rejects(t.start('a'));await assert.rejects(t.start('b'));await t.start('a');await t.start('b');
 assert.equal(t.keys[0],t.keys[2]);assert.notEqual(t.keys[1],t.keys[3]);
});
test('the app has one way to start a study, and the upload page does not start one',()=>{
 assert.doesNotMatch(app,/L\.startKey\b/);assert.doesNotMatch(app,/run\.startKey/);
 assert.equal([...app.matchAll(/api\.start\(/g)].length,1,'api.start is called only by sendStart');
 const upload=app.slice(app.indexOf(' async function uploadStudy(){'),app.indexOf(' function uploadSummary(){'));
 assert.doesNotMatch(upload,/sendStart|api\.start/);assert.match(upload,/Live\.go\('intake',id\)/);
 // A live study starts with empty fields: the design's sample names are mock-only.
 assert.match(app,/\n Object\.assign\(state,\{propertyName:'',clientName:'',propertyAddress:'',uploadItems:\[\]\}\);\n/);
 assert.doesNotMatch(app,/Upload and start/);
});

/* ---------- the study page's words for a study that has not started (live-app.js) ---------- */
test('the study page says which step a draft waits on, in plain words',()=>{
 const ctx={BasisIntakeView:I,exports:{}};
 const from=app.indexOf(' const SETUP_TITLE='),to=app.indexOf(' processing=function(){');assert(from>0&&to>from);
 vm.createContext(ctx);vm.runInContext(app.slice(from,to)+'\nexports.title=SETUP_TITLE;exports.detail=setupDetail;',ctx);
 const files=[doc('appraisal'),doc('photo')];
 const inputs=ctx.exports.detail(I.startState({intake:null,documents:files}));
 assert.equal(inputs,'2 of 2 files uploaded. Basis needs the purchase price, the land value, the property use, the placed-in-service date and the state before it can start.');
 assert.equal(ctx.exports.detail(I.startState({intake:{...complete,state:null},documents:[doc('appraisal')]})),'1 of 1 file uploaded. Basis needs the state before it can start.');
 const ready=ctx.exports.detail(I.startState({intake:complete,documents:files}));assert.match(ready,/^2 of 2 files uploaded\. The study inputs are set\./);assert.match(ready,/locks them/);
 const missing=ctx.exports.detail(I.startState({intake:complete,documents:[doc('appraisal',false),doc('photo')]}));assert.match(missing,/^1 of 2 files uploaded\. The appraisal has not finished uploading/);
 for(const text of [inputs,ready,missing,...Object.values(ctx.exports.title)])plain(text);
 assert.deepEqual(Object.keys(ctx.exports.title).sort(),['files','inputs','ready']);
});

/* ---------- the study page itself, rendered by live-app.js, and its Start button ---------- */
function hub(){
 const events={},toasts=[];const root={innerHTML:'',addEventListener(name,handler){events[name]=handler},querySelector:()=>null,querySelectorAll:()=>[],insertAdjacentHTML(){}};
 const globals={BasisErrorHelp:H,BasisIntakeView:I,BasisStudyOverview:require('../live/study-overview.js'),BasisGates:require('../live/gates.js'),BASIS_CONFIG:{mode:'live',apiBase:'http://localhost:8000',firebase:{}},BasisApi:{createClient:()=>({}),pollWorkflow:()=>({stop(){}})},BasisAuth:{init:()=>new Promise(()=>{}),onChange(){}},root,document:{documentElement:{dataset:{}}},state:{screen:'processing',propertyName:'Harbor House',clientName:'Harbor Property Partners',uploadItems:[{key:'old'}]},location:{hash:'#processing/study',href:'http://localhost:3100/?mode=live#processing/study'},sessionStorage:{getItem:()=>null,setItem(){},removeItem(){}},URL,Intl,esc:s=>String(s??'').replaceAll('<','&lt;').replaceAll('"','&quot;'),icon:()=>'',heading:(t,d='',a='')=>`<h1>${t}</h1><p>${d}</p>${a}`,statusBadge:s=>s,deskStatus:s=>s.status,toast:m=>toasts.push(m)};
 for(const name of ['render','reviewbar','hasUnsavedDraft','presence','login','dashboard','studyLibrary','archiveStudy','upload','processing','studyFiles','activity'])globals[name]=()=>'';
 // The design's draft loader puts its sample names back whenever the role changes (draft-review.js).
 globals.loadLocalDraft=()=>{Object.assign(globals.state,{propertyName:'Harbor House',clientName:'Harbor Property Partners',propertyAddress:'',uploadItems:[]})};
 vm.createContext(globals);vm.runInContext(app,globals);
 const live=globals.BasisLive;live.me=()=>({memberships:[{org_id:'firm',role:'engineer'}]});
 const show=s=>{live.state.studyId=s.id;live.state.study=s;live.state.cache.set('study:'+s.id,{done:true,data:s});return globals.processing()};
 const click=async name=>{events.click({target:{closest:()=>({dataset:{live:name}})},preventDefault(){},stopImmediatePropagation(){}});await new Promise(resolve=>setImmediate(resolve))};
 return {ctx:globals,live,show,click,toasts};
}
const hubStudy=(over={})=>({id:'study',org_id:'firm',property_name:'Example property',revision:1,status:'draft',current_stage:'uploading',components_gate:true,created_by:'creator',created_at:'2026-12-21T12:00:00Z',updated_at:'2026-12-21T12:00:00Z',intake:null,documents:[doc('appraisal'),doc('photo')],...over});
const box=html=>html.match(/<section class="hub-next[\s\S]*?<\/section>/)?.[0]||'';

test('the study page of a draft: the inputs first, then the start, and no button that cannot work',()=>{
 const {show}=hub();
 const needs=box(show(hubStudy()));
 assert.match(needs,/<h2>Add the study inputs<\/h2>/);assert.match(needs,/2 of 2 files uploaded\. Basis needs the purchase price/);
 assert.match(needs,/<a class="button primary" href="#intake\/study">Add study inputs/);assert.doesNotMatch(needs,/data-live="start"/);
 const ready=box(show(hubStudy({intake:{...complete}})));
 assert.match(ready,/<h2>Ready to start<\/h2>/);assert.match(ready,/data-live="start">Start the study</);assert.match(ready,/<a class="button" href="#intake\/study">Review study inputs<\/a>/);
 const noAppraisal=box(show(hubStudy({intake:{...complete},documents:[doc('appraisal',false),doc('photo')]})));
 assert.match(noAppraisal,/<h2>The appraisal is missing<\/h2>/);assert.doesNotMatch(noAppraisal,/data-live="start"|class="button/);
 // Inputs missing and no appraisal: the inputs are what the engineer can add here.
 assert.match(box(show(hubStudy({documents:[]}))),/0 of 0 files uploaded\. Basis needs/);
 // A study that has started reads as before.
 for(const [status,stage,words] of [['processing','extracting',/You can leave this page/],['waiting_review','appraisal_review',/Review this step to continue/],['completed','completed',/Report & sign/]]){
  const html=show(hubStudy({status,current_stage:stage,intake:{...complete}}));assert.match(html,words);assert.doesNotMatch(html,/data-live="start"|Add the study inputs|Ready to start/);
 }
});

test('the step bar’s Upload step says what a draft waits on',()=>{
 const G=require('../live/gates.js');
 const upload=study=>{const step=G.navigation(study,'processing')[0];return [step.label,step.status,step.tone]};
 assert.deepEqual(upload(hubStudy()),['Upload','Add inputs','review']);
 assert.deepEqual(upload(hubStudy({intake:{...complete}})),['Upload','Ready to start','review']);
 assert.deepEqual(upload(hubStudy({intake:{...complete},documents:[doc('photo')]})),['Upload','Add files','review']);
 // A study row without its documents (a list) and with its inputs still reads Add files, as before.
 assert.deepEqual(upload(hubStudy({intake:{...complete},documents:undefined})),['Upload','Add files','review']);
 // Once started, the step reads as before: in progress while the appraisal is read, then done.
 assert.deepEqual(upload(hubStudy({status:'processing',current_stage:'extracting',intake:{...complete}})).slice(1),['In progress','progress']);
 assert.deepEqual(upload(hubStudy({status:'waiting_review',current_stage:'appraisal_review',intake:{...complete}})).slice(1),['Completed','done']);
 // An archived draft is archived, not waiting on inputs.
 assert.equal(upload(hubStudy({status:'archived'}))[1],'Archived');
});

test('Start on the study page: a refusal stays on the page in plain words, and the next press is a new request',async()=>{
 const {ctx,live,show,click,toasts}=hub();const s=hubStudy({intake:{...complete}});
 let n=0;const keys=[];ctx.BasisApi.newKey=()=>`start-${++n}`;
 const answers=[Object.assign(new Error('raw text with PUT /v1/studies/{id}/intake'),{status:422,code:'BASIS-STUDY-001',errors:[{loc:['intake','state']}]}),null];
 live.api.start=async(id,key)=>{keys.push([id,key]);const a=answers.shift();if(a)throw a;return {}};
 live.reloadStudy=async()=>s;let renders=0;ctx.render=()=>{renders++};
 show(s);await click('start');
 const refused=box(show(s));
 assert.match(refused,/role="alert">Basis cannot start this study yet\. It needs the state\. Add it in Study inputs, then start again\./);
 assert.doesNotMatch(refused,/PUT|\/v1\/|BASIS-/);assert.deepEqual(toasts,[]);assert(renders>0);
 await click('start');
 assert.deepEqual(keys,[['study','start-1'],['study','start-2']]);assert.deepEqual(toasts,['Study started.']);
 // The refusal is gone once the start went through.
 assert.doesNotMatch(box(show(s)),/role="alert"/);assert.equal(live.state.busy.size,0);
});

test('Start on the study page: an unknown outcome keeps its key and says what the API said',async()=>{
 const {ctx,live,show,click}=hub();const s=hubStudy({intake:{...complete}});
 let n=0;const keys=[];ctx.BasisApi.newKey=()=>`start-${++n}`;let fail=true;
 live.api.start=async(id,key)=>{keys.push(key);if(fail)throw new Error('Connection lost');return {}};live.reloadStudy=async()=>s;
 show(s);await click('start');assert.match(box(show(s)),/role="alert">Connection lost</);
 // A refusal shown for one study is not shown on another study's page.
 assert.doesNotMatch(box(show(hubStudy({id:'other',intake:{...complete}}))),/role="alert"/);
 show(s);fail=false;await click('start');assert.deepEqual(keys,['start-1','start-1']);
});

test('live mode opens the start form empty and keeps what the engineer typed when the role changes',()=>{
 const {ctx}=hub();
 assert.deepEqual([ctx.state.propertyName,ctx.state.clientName,ctx.state.propertyAddress,ctx.state.uploadItems.length],['','','',0]);
 Object.assign(ctx.state,{propertyName:'12 Example Road',clientName:'Example LLC',uploadItems:[{key:'a'},{key:'b'}]});
 ctx.loadLocalDraft();
 assert.deepEqual([ctx.state.propertyName,ctx.state.clientName,ctx.state.uploadItems.length],['12 Example Road','Example LLC',2]);
});

/* ---------- the Study inputs page: the last step of starting, then a locked record ---------- */
function page(study,{role='engineer',start=async()=>({}),setIntake=async()=>({}),fresh,serverIntake}={}){
 const calls=[],toasts=[];
 const el=()=>({hidden:true,textContent:'',className:'',disabled:false,isConnected:true,focus(){calls.push('focus-error')}});
 const error=el(),submit=el(),elements=new Proxy({},{get:(t,k)=>t[k]||(t[k]={required:false})});
 const form={elements,querySelectorAll:()=>[],querySelector:q=>q==='#intake-errors'?error:q==='[type=submit]'?submit:null};
 const L={study,studyId:study.id};
 const Live={api:{getStudy:async()=>{calls.push('getStudy');return {...study,intake:serverIntake===undefined?study.intake:serverIntake}},setIntake:async(id,body)=>{calls.push(['setIntake',id,body]);return setIntake(id,body)}},state:L,screens:{},actions:{},afterRender:[],
  withStudy:fn=>fn(study),me:()=>({memberships:[{org_id:study.org_id,role}]}),invalidate:k=>calls.push(['invalidate',k]),
  reloadStudy:async()=>{calls.push('reload');return fresh===undefined?{...study,intake:{...complete}}:fresh},startStudy:async id=>{calls.push(['start',id]);return start(id)},
  go:(screen,id)=>calls.push(['go',screen,id]),errorText:e=>e.message,render(){}};
 const ctx={BasisLive:Live,BasisResultView:V,BasisIntakeView:I,heading:(title,sub,extra)=>`<h1>${title}</h1><p class="sub">${sub}</p>${extra||''}`,root:{querySelector:q=>q==='#study-intake-form'?form:null},toast:m=>toasts.push(m),module:undefined};
 ctx.globalThis=ctx;vm.createContext(ctx);vm.runInContext(intakeSource.slice(intakeSource.indexOf('(function(){\n if(!globalThis.BasisLive)return;')),ctx);
 const html=Live.screens.intake();for(const fn of Live.afterRender)fn();
 return {html,calls,toasts,error,submit,form,L,Live,save:()=>form.onsubmit({preventDefault(){}})};
}
const draftStudy=(over={})=>({id:'s1',org_id:'o1',status:'draft',current_stage:'uploading',intake:null,documents:[doc('appraisal'),doc('photo')],...over});
const fill=p=>{const d=p.L.intakeEdit.value;Object.assign(d,{purchase_price:'500000',appraisal_site_value:'90000',dwelling_unit_income_share:'1',placed_in_service_date:'2025-01-15',state:'VA'})};

test('before the start the page is the last step of starting: it says why, and saving starts the study',async()=>{
 const p=page(draftStudy());
 assert.match(p.html,/data-intake-mode="start"/);assert.match(p.html,/Basis needs these before it can start/);assert.match(p.html,/locked once the study starts/);
 assert.match(p.html,/>Save and start the study</);assert.match(p.html,/href="#processing\/s1"[^>]*>Back to the study/);
 assert.doesNotMatch(p.html,/Back to results/);assert.doesNotMatch(p.html,/not automatically rebuilt/);assert.doesNotMatch(p.html,/<fieldset disabled/);
 fill(p);await p.save();
 const order=p.calls.filter(c=>c==='getStudy'||c==='reload'||['setIntake','start','go'].includes(c[0])).map(c=>Array.isArray(c)?c[0]:c);
 assert.deepEqual(order,['getStudy','setIntake','reload','start','reload','go']);
 assert.deepEqual(p.calls.find(c=>c[0]==='go'),['go','processing','s1']);assert.deepEqual(p.calls.find(c=>c[0]==='start'),['start','s1']);
 const sent=p.calls.find(c=>c[0]==='setIntake')[2];assert.equal(sent.purchase_price,'500000');assert.equal(sent.state,'VA');assert.equal(sent.acquisition_costs.length,0);// an empty list is sent: CC = 0 is a statement
 assert.deepEqual(p.toasts,['Study started. Basis is reading the appraisal and analyzing the photos.']);assert.equal(p.error.hidden,true);
 assert(p.calls.some(c=>c[0]==='invalidate'&&c[1]==='studies'));
});

test('a study whose appraisal is not in keeps its inputs and is not started',async()=>{
 const study=draftStudy({documents:[doc('appraisal',false),doc('photo')]});
 const p=page(study,{fresh:{...study,intake:{...complete}}});
 assert.match(p.html,/>Save study inputs</);assert.match(p.html,/appraisal has not finished uploading/);assert.doesNotMatch(p.html,/Save and start/);
 fill(p);await p.save();
 assert(p.calls.some(c=>c[0]==='setIntake'));assert(!p.calls.some(c=>c[0]==='start'));
 assert.deepEqual(p.calls.find(c=>c[0]==='go'),['go','processing','s1']);assert.match(p.toasts[0],/can start once its appraisal is uploaded/);
});

test('a start refused after the save says the inputs are saved and why it did not start, and stays on the page',async()=>{
 const refused=Object.assign(new Error('raw'),{status:422,code:'BASIS-STUDY-001',errors:[{loc:['intake','state']}]});
 const p=page(draftStudy(),{start:async()=>{throw refused}});fill(p);await p.save();
 assert.equal(p.error.hidden,false);assert.equal(p.error.textContent,'Your inputs are saved, but the study did not start. Basis cannot start this study yet. It needs the state. Add it in Study inputs, then start again.');
 assert(!p.calls.some(c=>c[0]==='go'));assert.deepEqual(p.toasts,[]);assert.equal(p.submit.disabled,false);
 // A refusal the page does not explain shows the API's own text.
 const q=page(draftStudy(),{start:async()=>{throw new Error('Basis is temporarily unavailable.')}});fill(q);await q.save();
 assert.equal(q.error.textContent,'Your inputs are saved, but the study did not start. Basis is temporarily unavailable.');assert(!q.calls.some(c=>c[0]==='go'));
});

test('a save the API refuses starts nothing; a reload that fails still starts from what was saved',async()=>{
 const invalid=Object.assign(new Error('Unprocessable'),{status:422,errors:[{loc:['body','purchase_price'],detail:'Input should be greater than 0'}]});
 const p=page(draftStudy(),{setIntake:async()=>{throw invalid}});fill(p);await p.save();
 assert.equal(p.error.textContent,'purchase_price: Input should be greater than 0');assert(!p.calls.some(c=>c[0]==='start'||c[0]==='go'));
 // The inputs changed in another session since the page loaded: nothing is written.
 const q=page(draftStudy(),{serverIntake:{...complete}});fill(q);await q.save();
 assert.match(q.error.textContent,/changed in another session/);assert(!q.calls.some(c=>c[0]==='setIntake'||c[0]==='start'));
 // The save went through but the study could not be read again: the page still knows what it saved.
 const r=page(draftStudy(),{fresh:null});fill(r);await r.save();
 assert(r.calls.some(c=>c[0]==='start'));assert.deepEqual(r.calls.find(c=>c[0]==='go'),['go','processing','s1']);
});

test('the land method’s own fields are required with it, and only while shown',()=>{
 const p=page(draftStudy()),e=p.form.elements,d=p.L.intakeEdit.value;
 assert.deepEqual([e.appraisal_site_value.required,e.land_appraisal_value.required,e.flat_land_percentage.required,e.flat_land_source.required],[true,false,false,false]);
 assert.equal(e.dwelling_unit_income_share.required,true);
 p.form.onchange({target:{name:'land_method',value:'flat_percentage',dataset:{}}});
 assert.equal(d.land_method,'flat_percentage');
 assert.deepEqual([e.appraisal_site_value.required,e.land_appraisal_value.required,e.flat_land_percentage.required,e.flat_land_source.required],[false,false,true,true]);
 p.form.onchange({target:{name:'land_method',value:'land_appraisal',dataset:{}}});
 assert.deepEqual([e.appraisal_site_value.required,e.land_appraisal_value.required,e.flat_land_percentage.required,e.flat_land_source.required],[false,true,false,false]);
 p.form.onchange({target:{name:'property_use',value:'nonresidential',dataset:{}}});assert.equal(e.dwelling_unit_income_share.required,false);
 // The state is sent as the API takes it (two capital letters), whatever the engineer's caps lock says.
 const field={name:'state',value:'va',dataset:{}};p.form.oninput({target:field});assert.equal(field.value,'VA');assert.equal(d.state,'VA');
});

test('what is typed is kept between pages, until the stored inputs change under it',()=>{
 const study=draftStudy(),p=page(study);
 p.L.intakeEdit.value.purchase_price='123456';
 assert.match(p.Live.screens.intake(),/id="intake-purchase_price" name="purchase_price" value="123456"/);
 // Saved in another session meanwhile: the form shows what is stored, not the half-typed values.
 study.intake={...complete};
 const html=p.Live.screens.intake();assert.match(html,/name="purchase_price" value="500000.00"/);assert.match(html,/name="state" value="VA"/);
 // Another study has its own form.
 const q=page(draftStudy({id:'s2'}));assert.match(q.html,/name="purchase_price" value=""/);
});

test('once the study has started the page is a locked record: nothing to save, nothing sent',async()=>{
 for(const [status,stage] of [['processing','extracting'],['waiting_review','appraisal_review'],['completed','completed'],['failed','extracting']]){
  const p=page(draftStudy({status,current_stage:stage,intake:{...complete}}));
  assert.match(p.html,/data-intake-mode="locked"/,status);assert.match(p.html,/<fieldset disabled/);assert.match(p.html,/are locked/);
  assert.doesNotMatch(p.html,/type="submit"/);assert.doesNotMatch(p.html,/Basis needs these before it can start/);
  // Results exist only once the study is complete; until then the way back is the study's page.
  assert.match(p.html,status==='completed'?/href="#complete\/s1"[^>]*>Back to results/:/href="#processing\/s1"[^>]*>Back to the study/,status);
  await p.save();assert.deepEqual(p.calls.filter(c=>c!=='focus-error'),[],status);
  // The values the study ran on are shown.
  assert.match(p.html,/value="500000.00"/);
 }
});

test('a viewer sees the inputs of a draft but cannot set them or start it',async()=>{
 const p=page(draftStudy(),{role:'viewer'});
 assert.match(p.html,/<fieldset disabled/);assert.doesNotMatch(p.html,/type="submit"/);assert.match(p.html,/An engineer or admin can set the inputs and start the study/);
 await p.save();assert.deepEqual(p.calls,[]);
 // An archived draft is not started from here either.
 const a=page(draftStudy({status:'archived'}));assert.match(a.html,/<fieldset disabled/);await a.save();assert.deepEqual(a.calls,[]);
});
