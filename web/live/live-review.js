/* Live mode, part 2: the review gates, the photo component page, assets, schedule.
 *
 * Gates: appraisal_review (extraction_field corrections), rooms_review (the grouping: room
 * renames, retypes and merges, photo_room moves), components_review (#components:
 * component, room_component and photo corrections; per-photo objects added or deleted),
 * assets_review (asset corrections). A study whose workflow has the single rooms review
 * (live/gates.js) takes the rooms and components corrections at rooms_review on one page,
 * as before. Adding what the pipeline missed (live/manual-add.js): a drawn box
 * first (SAM 3 outlines it), or a tap that previews the stored candidates under it to
 * cycle and confirm; a duplicate offers the existing object or "Add anyway"; on the rooms
 * review, the counts the photos suggest become count corrections or added components. Approve sends no corrections (the API refuses approve-with-corrections);
 * Request corrections rejects with them and the workflow re-runs that stage.
 */
(function(){
 'use strict';
 // How a row was classified, in words (the API's method values; result-view.js words them the same way).
 const METHOD_WORDS={rule:'Classification rule',rules:'Classification rule',model:'Model classification',llm:'Model classification',classifier:'Model classification',cache:'Firm ruling',manual:'Engineer classification',structure_model:'Building cost model'};
 const Live=globalThis.BasisLive;if(!Live)return;
 const {api,state:L}=Live,name=Live.labelName,M=globalThis.BasisManualAdd;
 const LABELS=BasisVision.LABELS;
 const BUCKETS={y5:'5-year',y7:'7-year',y15:'15-year',y27_5:'27.5-year',y39:'39-year',land:'Land'};
 const money=v=>v===null||v===undefined||v===''?'—':Number(v).toLocaleString('en-US',{style:'currency',currency:'USD',maximumFractionDigits:Number(v)>=1000?0:2});
 const pending=stage=>(L.corrections[stage]||=new Map());
 const G=Live.gates,editStage=()=>G.editStage(L.study);

 /* ---------- decisions (shared by the review gates) ---------- */
 function decisionBar(stage,what){
  const list=[...pending(stage).values()],open=Live.gateOpen(stage);
  if(!open)return '';
  return `<div class="actionbar review-decision ${list.length?'is-attention':''}"><div><strong>${esc(what)} decision · revision ${L.study.revision}</strong><p aria-live="polite">${list.length?`${list.length} ${list.length===1?'correction':'corrections'} ready to send`:'Approve this stage, or return it with corrections.'}</p>${list.length?`<details class="live-corrections"><summary>Review corrections</summary><ul>${list.map(c=>`<li><strong>${esc(c.title)}</strong> ${esc(c.summary)}<button class="button quiet small" data-live="drop-correction" data-stage="${stage}" data-value="${esc(c.key)}">Remove</button></li>`).join('')}</ul></details>`:''}</div><div class="row"><button class="button ${list.length?'is-pending':''}" data-live="reject" data-value="${stage}" ${open?'':'disabled'}>${list.length?`Review &amp; send ${list.length} ${list.length===1?'correction':'corrections'}`:'Request corrections'}</button><button class="button primary" data-live="approve" data-value="${stage}" ${open&&!list.length?'':'disabled'} title="${list.length?'Corrections cannot be approved. Request corrections instead.':''}">${icon('check')}Approve ${esc(what.toLowerCase())}</button></div></div>`;
 }
 Live.decisionBar=decisionBar;// the reworked Assets page (live/new-design.js) shares it
 // back: once the stage reruns, Study progress returns to this review (set only when the send succeeds).
 async function decide(stage,decision,comment,back=false){
  if(!Live.gateOpen(stage))return;
  if(decision==='approve'&&stage==='rooms_review'&&Live.roomPlacementReady&&!Live.roomPlacementReady()){toast('Place every photo and save your changes before approving rooms.');return}
  const corrections=decision==='reject'?[...pending(stage).values()].map(({entity_type,entity_id,before,after,reason})=>({entity_type,entity_id,before,after,reason})):[];
  const body={stage,revision:L.study.revision,decision,comment:comment||null,corrections};
  // Retry only the same request: studies and edited payloads need distinct keys.
  const key=JSON.stringify([L.studyId,body]);L.decisionKeys||={};L.decisionKeys[key]||=BasisApi.newKey();
  try{
   globalThis.BasisErrors?.breadcrumb('decision',`${decision} ${stage}`,{stage,decision,revision:L.study.revision,corrections:corrections.length});
   const r=await api.decide(L.studyId,body,L.decisionKeys[key]);
   if(back)L.reopenTarget={studyId:L.studyId,stage};
   // Study progress shows what was sent while the stage reruns (cleared when the review reopens).
   L.lastSent=decision==='reject'?{studyId:L.studyId,stage,revision:L.study.revision+1,items:[...pending(stage).values()].map(c=>({title:c.title,changes:Live.correctionChanges(c)})),comment:comment||null}:null;
   pending(stage).clear();L.workflow=null;Live.stopPolling();toast(decision==='approve'?`${Live.STAGE[stage]} approved.`:`Sent ${r.corrections_recorded} ${r.corrections_recorded===1?'correction':'corrections'}. Basis is re-running this stage.`);
   Live.invalidate('studies');Live.invalidate(`fields:${L.studyId}`);Live.invalidate(`rooms:${L.studyId}`);Live.invalidate(`assets:${L.studyId}`);Live.invalidate(`objects:${L.studyId}`);
   await Live.reloadStudy();Live.go(L.study.status==='completed'||(decision==='approve'&&stage==='assets_review')?'complete':'processing');
   // The reload re-rendered the review page at the new revision before the workflow wrote
   // its rows; drop what that render cached so the next gate reads them afresh.
   for(const k of ['fields','rooms','assets','objects'])Live.invalidate(`${k}:${L.studyId}`);
  }catch(e){
   if(e.status===409){await Live.reloadStudy();Live.render()}
   toast(e.errors?.length?e.errors.map(x=>x.detail||x.msg).filter(Boolean).join(' '):e.kind==='gate-not-open'?'This review is not open yet.':e.status===409?'The study moved on since this page loaded. It has been refreshed.':Live.errorText(e));
  }
 }
 Live.saveRoomChanges=()=>Live.guarded('decide',()=>decide('rooms_review','reject','Updated room grouping.'));
 Live.actions['approve']=(el,stage)=>{if(!Live.gateOpen(stage))return;if(stage==='rooms_review'&&Live.roomPlacementReady&&!Live.roomPlacementReady()){toast('Place every photo and save your changes before approving rooms.');return}const m=modal(`Approve ${esc(Live.STAGE[stage].toLowerCase())}?`,`<p>This confirms revision ${L.study.revision} and moves the study to the next stage.</p><div class="field"><label for="live-decision-comment">Comment (optional)</label><textarea id="live-decision-comment"></textarea></div>`,`${closeBtn}<button class="button primary" id="live-confirm">Approve</button>`);m.querySelector('#live-confirm').onclick=()=>Live.guarded('decide',async()=>{const c=m.querySelector('#live-decision-comment').value.trim();m.remove();await decide(stage,'approve',c)})};
 // One correction's changes as "field: old → new" (send dialog, Study progress after sending).
 // A merge or a photo move carries room ids: those read as the summary written when it was made
 // (room names), never as ids.
 Live.correctionLines=c=>c.entity_type==='asset'&&c.after?.reset===true?['back to Basis AI’s values (your earlier correction of this row is dropped)']:c.entity_type==='photo_room'||(c.entity_type==='room'&&c.after&&'merge_into' in c.after)?[c.summary||(c.entity_type==='photo_room'?'moved to another room':'merged into another room')]:Object.keys(c.after||{}).filter(k=>!['quantity_unit','quantity_source'].includes(k)).map(k=>{if(k==='measurement'){const m=c.after.measurement,r=(()=>{try{return globalThis.BasisPropertyModel?.measure(m)}catch{return null}})();const a=(L.cache.get(`assets:${L.studyId}:${L.study?.revision}`)?.data?.items||[]).find(x=>x.id===c.entity_id),row=r&&globalThis.BasisMeasureDrafts?.measuredRow(a,m,r);// a drafted row's factor (EVAL_REPORT 110)
   return `quantity: ${c.before?.quantity??'—'} ${c.before?.quantity_unit||''} → ${r?(row?row.row:r.quantity)+' '+r.unit:'traced'} (${row?`${row.text}; `:''}traced on ${m?.image?.captured_on||'an undated image'})`}const v=x=>x==null?'—':k==='label'?name(x):k==='bucket'?(BUCKETS[x]||x):x;return `${k==='label'?'type':/^value_(num|text|date)$/.test(k)?'value':k.replace(/_/g,' ')}: ${v(c.before?.[k])} → ${v(c.after[k])}`});
 Live.correctionChanges=c=>Live.correctionLines(c).join(' · ')||c.summary||'';
 Live.actions['reject']=(el,stage)=>{const n=pending(stage).size;const m=modal(n?`Review and send ${n} ${n===1?'correction':'corrections'}`:'Request corrections',`<p>${n?`${n} ${n===1?'correction':'corrections'} will be sent.`:'No item corrections yet: describe what needs another pass.'} The stage runs again as revision ${L.study.revision+1}.</p>${n?`<ul class="live-send-list">${[...pending(stage).values()].map(c=>`<li><strong>${esc(c.title)}</strong>${(Live.correctionLines(c).length?Live.correctionLines(c):[c.summary||'']).map(l=>`<span>${esc(l)}</span>`).join('')}${c.reason?`<em>“${esc(c.reason)}”</em>`:''}</li>`).join('')}</ul>`:''}<div class="field"><label for="live-decision-comment">Instructions${n?' (optional)':''}</label><textarea id="live-decision-comment" placeholder="Describe what needs to be corrected."></textarea></div>`,`${closeBtn}<button class="button primary" id="live-confirm">${n?`Send ${n} ${n===1?'correction':'corrections'}`:'Request corrections'}</button>`);m.querySelector('#live-confirm').onclick=()=>{const c=m.querySelector('#live-decision-comment').value.trim();if(!c&&!n){toast('Add instructions or at least one correction.');return}Live.guarded('decide',async()=>{m.remove();await decide(stage,'reject',c,true)})}};
 Live.actions['drop-correction']=(el,key)=>{pending(el.dataset.stage).delete(key);changed(el.dataset.stage);Live.render()};
 // The Property area's tracing tool (live/property.js) adds an asset's measurement here.
 Live.addCorrection=(stage,c)=>addCorrection(stage,c);
 // The engineer's correction of this row from an earlier revision, which stands in this one (the
 // API writes it on the row's takeoff: docs/api/REVIEW_RULES.md 7.5); null when Basis's values stand.
 Live.standingCorrection=a=>{const c=a?.takeoff?.inputs?.asset_correction?.after;return c&&typeof c==='object'&&Object.keys(c).length&&c.reset!==true?c:null};
Live.pendingCorrection=(stage,key)=>pending(stage).get(key)||null;
 function addCorrection(stage,c){pending(stage).set(c.key,c);changed(stage);Live.render();
  // The decision bar says it (its count is a live region) and flashes; a toast would cover the rows above it.
  const bar=typeof document!=='undefined'&&document.querySelector?.('.review-decision');
  if(bar){bar.classList.remove('is-flash');void bar.offsetWidth;bar.classList.add('is-flash');announce('Correction added. Send it with Review & send.')}else toast('Correction added. Send it with Review & send.')}
 // The decision bar is re-rendered with the page, so its live region is a new node each time and is
 // not announced; a status node outside #app (index.html) persists across renders.
 function announce(message){const sr=typeof document!=='undefined'&&document.getElementById?.('sr-status');if(!sr)return;sr.textContent='';setTimeout(()=>{sr.textContent=message},60)}

 /* ---------- the assets review's draft, kept on the server (docs/api/GATE_DRAFTS_AND_RESUME.md) ----------
  * The assets gate's corrections (a traced measurement above all: minutes of work) are saved as the
  * engineer's gate draft on every change, PUT whole with If-Match on its version, and restored when
  * the gate is opened again with nothing pending, so a reload or a switch of study keeps them. The
  * decision deletes the draft itself. A stale draft (another revision, or the stage decided) is not
  * restored: its rows are not the ones under review. If the server cannot keep it (an older API
  * without the route, a refusal), the corrections stay on this page as before and the engineer is
  * told once. The other gates keep their corrections on the page (web/FRONTEND_BACKLOG.md 2). */
 const DRAFT_STAGE='assets_review',drafts=new Map();
 const draftPath=s=>`/v1/studies/${encodeURIComponent(s.id)}/drafts/${DRAFT_STAGE}`;
 function draftOf(s){const k=s.id+':'+s.revision;if(!drafts.has(k))drafts.set(k,{version:0,loaded:false,loading:false,saving:false,again:false,off:false,told:false});return drafts.get(k)}
 Live.ensureAssetsDraft=(s,items)=>{
  const d=draftOf(s);if(d.loaded||d.loading||!Live.gateOpen(DRAFT_STAGE))return;d.loading=true;
  api.request('GET',draftPath(s),{expect:[403,404,405]}).then(b=>{
   d.loaded=true;d.loading=false;const dr=b?.draft;d.version=dr?.version||0;
   if(dr&&!dr.stale&&dr.revision===s.revision&&!pending(DRAFT_STAGE).size&&L.study?.id===s.id){
    let n=0;for(const c of dr.corrections||[]){const a=(items||[]).find(x=>x.id===c.entity_id);if(!a||c.entity_type!=='asset')continue;
     const corr={key:a.id,entity_type:'asset',entity_id:a.id,before:c.before??null,after:c.after,reason:c.reason??null,title:a.label?name(a.label):a.category,summary:''};corr.summary=Live.correctionChanges(corr);pending(DRAFT_STAGE).set(a.id,corr);n++}
    if(n){toast(`${n} unsent ${n===1?'correction':'corrections'} brought back from your saved draft.`);Live.render()}
   }else if(dr?.stale)d.stale=dr.revision;
  },e=>{d.loading=false;d.loaded=true;d.off=true;if(e?.status&&![403,404,405].includes(e.status))d.error=e});
 };
 function changed(stage){if(stage===DRAFT_STAGE&&L.study)saveDraft(L.study)}
 function saveDraft(s){
  const d=draftOf(s);if(!d.loaded||d.off)return;if(d.saving){d.again=true;return}
  const list=[...pending(DRAFT_STAGE).values()].map(({entity_type,entity_id,before,after,reason})=>({entity_type,entity_id,before:before??null,after,reason:reason??null}));
  const write=list.length?api.request('PUT',draftPath(s),{body:{revision:s.revision,comment:null,corrections:list},headers:{'If-Match':`"${d.version}"`}})
   :d.version?api.request('DELETE',draftPath(s),{headers:{'If-Match':`"${d.version}"`},expect:[404]}):null;
  if(!write)return;d.saving=true;
  write.then(b=>{d.version=b?.draft?.version||0},async e=>{
   if(e.status===412){try{d.version=(await api.request('GET',draftPath(s)))?.draft?.version||0;d.again=true}catch{}}
   else if(e.status===404&&!list.length)d.version=0;
   else if(!d.told){d.told=true;toast(`Your corrections could not be saved on the server (${e.errors?.length?e.errors.map(x=>x.detail||x.msg).filter(Boolean).join(' '):Live.errorText(e)}). They stay on this page until you send them; a reload would lose them.`)}
  }).finally(()=>{d.saving=false;if(d.again){d.again=false;saveDraft(s)}});
 }
 Live.saveAssetsDraft=()=>L.study&&saveDraft(L.study);
 Live.assetsDraftState=s=>draftOf(s);

 /* ---------- appraisal review ---------- */
 const fieldValue=f=>f.value_text??(f.value_num!==null&&f.value_num!==undefined?Number(f.value_num).toLocaleString('en-US'):null)??f.value_date??'—';
 const fieldKind=f=>f.value_num!==null&&f.value_num!==undefined?'value_num':f.value_date?'value_date':'value_text';
 appraisal=function(){
  return Live.withStudy(s=>{
   const e=Live.load(`fields:${s.id}:${s.revision}`,()=>api.fields(s.id,s.revision));
   if(!e.done)return `${Live.steps(s)}${Live.loading('Loading the extracted fields…')}`;if(e.error)return Live.failed(e.error,'reload-study');
   const fields=e.data.items;
   if(!fields.length)return `${Live.steps(s)}${heading('Review the appraisal','No fields were extracted for this revision yet.')}`;
   L.fieldId=fields.some(f=>f.id===L.fieldId)?L.fieldId:BasisReviewOrganization.fieldGroups(fields)[0].fields[0].id;const field=fields.find(f=>f.id===L.fieldId),corr=pending('appraisal_review');
   const appraisalDoc=(s.documents||[]).find(d=>field.document_id?d.id===field.document_id:d.kind==='appraisal');
   return `${Live.steps(s)}<div class="review-split appraisal-workbench appraisal-review-layout"><header class="review-heading"><div><h1>Review the appraisal</h1><div>Select a field to see it in the report.</div></div><button type="button" class="review-heading-progress" data-review-action="filter-critical" title="Show the key fields"><strong>${fields.filter(f=>f.critical).length}<span> key fields</span></strong><span>of ${fields.length} extracted</span></button></header>${BasisReviewLayout.appraisal({fields,study:s,selected:L.fieldId,corrections:corr,canCorrect:Live.gateOpen('appraisal_review')})}<section class="panel source-panel" aria-label="Appraisal source"><div class="appraisal-source-toolbar"><span class="small" id="live-pdf-position" aria-live="off"></span>${appraisalDoc?`<button class="source-page" data-live="open-pdf" data-value="${field.page||1}" aria-label="Expand appraisal PDF">Expand</button>`:''}</div><p class="live-pdf-status is-quiet" role="status">${field.page?'Finding this value on page '+field.page+'…':'No page reference supplied. Showing the document.'}</p><div class="basis-pdf-frame"><div class="document-canvas basis-pdf-scroll" id="live-pdf-document" data-source-page="${BasisAppraisalSource.page(field)||1}" data-doc="${esc(appraisalDoc?.id||'')}" tabindex="0" role="region" aria-label="Appraisal PDF report" aria-busy="true"></div></div></section></div>${decisionBar('appraisal_review','Appraisal')}`;
  });
 };
 Live.actions['select-field']=(el,id)=>{L.fieldId=id;L.sourceIntent=id;Live.render()};
 Live.actions['open-pdf']=(el,page)=>{const stage=root.querySelector('#live-pdf-document');if(stage?.dataset.doc)Live.openDocument(stage.dataset.doc,Number(stage.dataset.page)||Number(page)||1)};
 Live.actions['correct-field']=(el,id)=>{
  if(!Live.gateOpen('appraisal_review')){toast('This appraisal review is complete or not open for editing.');return}
  const f=Live.load(`fields:${L.studyId}:${L.study.revision}`,()=>api.fields(L.studyId,L.study.revision)).data.items.find(x=>x.id===id),kind=fieldKind(f),current=pending('appraisal_review').get(id);
  const m=modal('Correct '+esc(f.label||name(f.field)),`<p>The corrected value is sent with Review &amp; send; the appraisal is extracted again with it.</p><div class="field"><label for="live-correct-value">Correct value${kind==='value_num'?' (a number)':kind==='value_date'?' (YYYY-MM-DD)':''}</label><input id="live-correct-value" ${kind==='value_date'?'type="date"':kind==='value_num'?'inputmode="decimal"':''} value="${esc(current?current.after[kind]:(f[kind]??''))}"></div><div class="field" style="margin-top:15px"><label for="live-correct-reason">Reason</label><textarea id="live-correct-reason" placeholder="Where the correct value comes from.">${esc(current?.reason||'')}</textarea></div>`,`${current?'<span class="live-modal-left"><button class="button quiet" id="live-reset-ai">Reset to Basis AI</button></span>':''}${closeBtn}<button class="button primary" id="live-save">Add correction</button>`);
  m.querySelector('#live-reset-ai')?.addEventListener('click',()=>{pending('appraisal_review').delete(id);m.remove();Live.render();toast('Back to Basis AI’s value.')});
  m.querySelector('#live-save').onclick=()=>{const raw=m.querySelector('#live-correct-value').value.trim(),reason=m.querySelector('#live-correct-reason').value.trim();
   if(!raw||!reason){toast('Enter a value and a reason.');return}
   if(kind==='value_num'&&!Number.isFinite(Number(raw.replace(/,/g,'')))){toast('Enter a number.');return}
   const value=kind==='value_num'?raw.replace(/,/g,''):raw;
   m.remove();addCorrection('appraisal_review',{key:id,entity_type:'extraction_field',entity_id:id,before:{[kind]:f[kind]},after:{[kind]:value},reason,title:f.label||name(f.field),summary:`${fieldValue(f)} → ${value}`,display:value});
  };
 };
 // The full report stays scrollable; field selection navigates to its source page.
 let appraisalPdf=null,pdfRender=0;
 Live.afterRender.push(async()=>{
  const ticket=++pdfRender;appraisalPdf?.destroy();appraisalPdf=null;
  if(state.screen==='appraisal'&&L.study&&!Live.gateOpen('appraisal_review')){
   const crumb=root.querySelector('.breadcrumbs .strong');
   crumb?.insertAdjacentHTML('beforeend',`<span class="appraisal-study-status">${esc(L.study.status==='completed'?'Completed':Live.STAGE[L.study.current_stage]||L.study.current_stage)} · Read-only</span>`);
  }
  const stage=root.querySelector('#live-pdf-document');if(!stage||state.screen!=='appraisal')return;
  const status=root.querySelector('.live-pdf-status'),doc=L.study?.documents?.find(d=>d.id===stage.dataset.doc),page=Number(stage.dataset.sourcePage)||1;
  const field=Live.load(`fields:${L.studyId}:${L.study.revision}`,()=>api.fields(L.studyId,L.study.revision)).data?.items?.find(f=>f.id===L.fieldId);
  const current=()=>ticket===pdfRender&&stage.isConnected;
  // Announce source results without repeating the selected field above the document.
  // Missing sources and ambiguous matches remain visible so they cannot look verified.
  const sourceStatus=(message,notice=false)=>{status.textContent=message;status.classList.toggle('is-quiet',!notice)};
  if(!doc||!field){sourceStatus('The source document is not available.',true);stage.setAttribute('aria-busy','false');return}
  try{
   const source=await Live.appraisalSource(doc);if(!current())return;
   const expand=root.querySelector('[data-live="open-pdf"]');
   if(!source.url){
    expand?.remove();stage.setAttribute('aria-busy','false');sourceStatus(source.message,true);
    const note=document.createElement('p');note.className='live-state';note.textContent='Review the extracted values on the left. This appraisal has no PDF to display.';stage.replaceChildren(note);return;
   }
   const url=source.url,allRegions=BasisAppraisalSource.regions(field),hasCitation=!!BasisAppraisalSource.page(field);
   if(field.source==='mismo_xml'&&!allRegions.length)sourceStatus('XML value · no verified location in the PDF. Compare it with the report.',true);
   let focused=false;
   appraisalPdf=BasisPdfViewer.create({stage,url,initialPage:page,onChange:info=>{
    if(!current())return;
    const position=root.querySelector('#live-pdf-position');if(position)position.textContent=`Page ${info.page} of ${info.total}`;
    if(page>info.total||page<1)sourceStatus(`The cited page ${page} is outside this ${info.total}-page PDF. Showing the available report.`,true);
    else if(!hasCitation&&field.source!=='mismo_xml')sourceStatus(`No page reference supplied. Full report · ${info.total} pages.`,true);
   },onTextLayer:({page:renderedPage,total,layer})=>{
    if(!current()||(!allRegions.length&&renderedPage!==page))return;
    for(const mark of layer.querySelectorAll('mark')){const parent=mark.parentNode;mark.replaceWith(...mark.childNodes);parent.normalize()}
    // The API's regions place the value exactly (page fractions, top-left origin); the text
    // search below is the fallback for a field without one (an older extraction, an unlocated value).
    const regions=allRegions.filter(r=>r.page===renderedPage);
    let firstMark=null;
    if(regions.length){
     for(const {bbox:[x0,y0,x1,y1]} of regions){
      const box=document.createElement('mark');box.className='field-region';box.setAttribute('aria-hidden','true');
      box.style.cssText=`position:absolute;pointer-events:none;box-sizing:border-box;left:${x0*100}%;top:${y0*100}%;width:${(x1-x0)*100}%;height:${(y1-y0)*100}%`;
      layer.append(box);firstMark??=box;
     }
     stage.dataset.matches=String(allRegions.length);
     sourceStatus(`Source page ${page} · Value highlighted${field.source==='mismo_xml'?' · XML source':''}`);
    }else if(allRegions.length){return}else if(field.source==='mismo_xml'){
     stage.dataset.matches='0';sourceStatus('XML value · no verified location in the PDF. Compare it with the report.',true);
    }else{
     const spans=[...layer.querySelectorAll('span')].filter(span=>!span.classList.contains('markedContent')&&!span.querySelector('span'));
     const strings=spans.map(span=>span.textContent),matches=field.page?BasisPdfSource.matchField(strings,field):[];
     for(const part of matches.flat().sort((a,b)=>b.index-a.index||b.start-a.start)){
      const node=spans[part.index]?.firstChild;if(!node||node.nodeType!==3)continue;
      const range=document.createRange();range.setStart(node,part.start);range.setEnd(node,part.end);
      const mark=document.createElement('mark');range.surroundContents(mark);firstMark=mark;
     }
     stage.dataset.matches=String(matches.length);
     sourceStatus(!field.page?`No page reference supplied. Full report · ${total} pages.`:matches.length===1?`Source page ${page} · Matching text highlighted`:matches.length>1?`Source page ${page} · ${matches.length} text matches highlighted; confirm the correct one`:`Source page ${page} · ${strings.some(s=>s.trim())?'No exact text match on this page':'No searchable text on this page'}`,!field.page||matches.length!==1);
    }
    if(!focused&&renderedPage===page){
     focused=true;
     if(firstMark){const r=firstMark.getBoundingClientRect(),s=stage.getBoundingClientRect();stage.scrollTop=Math.max(0,stage.scrollTop+r.top-s.top-stage.clientHeight*.35)}
     if(L.sourceIntent===field.id){L.sourceIntent=null;if(matchMedia('(max-width:999px)').matches)root.querySelector('.source-panel')?.scrollIntoView({block:'start',behavior:'instant'})}
    }
   },onError:error=>{if(current())sourceStatus('The report could not be shown: '+Live.errorText(error),true)}});
  }catch(error){if(current()){stage.setAttribute('aria-busy','false');sourceStatus('The report could not be shown: '+Live.errorText(error),true)}}
 });

 /* ---------- rooms review, components review ---------- */
 const roomsEntry=s=>Live.load(`rooms:${s.id}:${s.revision}`,()=>api.rooms(s.id,s.revision));
 Live.roomsEntry=roomsEntry;
 /* One page, three uses: "grouping" (the rooms review with the components gate: rename,
  * retype, merge, move a photo), "components" (the components review: inventories, counts,
  * re-analysis, the photos' component pages) and "single" (the single rooms review of a
  * study without the gate: all of it, as before). */
 const PAGE={
  grouping:{stage:'rooms_review',what:'Rooms',title:'Rooms & photos',intro:'Check how the photos are grouped into rooms: rename or retype a room, merge two rooms, or move a photo to another room. Approve the grouping and Basis counts each room’s components.'},
  components:{stage:'components_review',what:'Components',title:'Components',intro:'Open a photo to check, add or fix its components.'},
  single:{stage:'rooms_review',what:'Rooms',title:'Rooms & photos',intro:'Check each room’s photos and component inventory. Open a photo to review its components.'},
 };
 function roomsPage(s,mode){
  const {stage,what,title,intro}=PAGE[mode],grouping=mode!=='components',counting=mode!=='grouping';
  const e=roomsEntry(s);if(!e.done)return `${Live.steps(s)}${Live.loading('Loading rooms…')}`;if(e.error)return Live.failed(e.error,'reload-study');
  const list=e.data.items,photoCount=list.reduce((n,r)=>n+r.photos.length,0),corr=pending(stage),open=Live.gateOpen(stage);
  const scope=s.id+':'+s.revision+':'+mode;
  L.roomExpansion||=new Map();if(!L.roomExpansion.has(scope))L.roomExpansion.set(scope,new Set());
  const expanded=L.roomExpansion.get(scope),summaries=new Map(list.map(r=>[r.id,RoomPresentation.componentSummary(r,corr)]));
  const total=[...summaries.values()].reduce((sum,summary)=>sum+summary.count,0),flagged=list.filter(r=>r.needs_review).length;
  const stat=(value,label)=>`<div><dt>${label}</dt><dd>${value}</dd></div>`;
  const preview=(p,alt,cls)=>mode==='components'?Live.componentPreview(p.document_id,alt,cls):Live.photo(p.document_id,alt,cls);
  const card=p=>{const pc=counting?corr.get('photo:'+p.document_id):undefined,mv=mode==='grouping'?corr.get('photo_room:'+p.document_id):undefined;return `<article class="photo-card"><a class="photo-trigger" href="${Live.route('viewer',s.id,p.document_id,mode==='grouping'?'rooms':mode==='components'?'components':undefined)}" aria-label="${counting?'Review components in':'View'} ${esc(p.filename)}">${preview(p,p.filename,'photo')}</a><div class="photo-meta"><div class="row between"><h3>${esc(p.filename)}</h3>${pc?'<span class="badge review">Re-analyze</span>':''}${mv?`<span class="badge review">Moving to ${esc(mv.display)}</span>`:''}</div><div class="row between" style="margin-top:10px"><a class="button small" href="${Live.route('viewer',s.id,p.document_id,mode==='grouping'?'rooms':mode==='components'?'components':undefined)}">${counting?'Review components':'View photo'}</a>${open&&counting?`<button class="button small" data-live="flag-photo" data-value="${esc(p.document_id)}" data-name="${esc(p.filename)}">${pc?'Keep as is':'Re-analyze'}</button>`:''}${open&&mode==='grouping'&&list.length>1?`<button class="button small" data-live="move-photo" data-value="${esc(p.document_id)}">${mv?'Change move':'Move to another room'}</button>`:''}</div></div></article>`};
  return `${Live.steps(s)}${heading(title,open?intro:'')}<dl class="study-summary" aria-label="${what} overview">${stat(list.length,'Rooms in this study')}${stat(photoCount,'Total photos')}${counting?stat(total,'Total components'):''}${flagged?stat(flagged,'Rooms to review'):''}</dl><div class="room-sections">${list.map((r,i)=>{
   const collapsed=!expanded.has(r.id),rc=grouping?corr.get('room:'+r.id):undefined,summary=summaries.get(r.id),count=summary.count,types=summary.types;
   const typePreview=counting&&types.length?`<span class="room-summary-categories">${types.slice(0,2).map(t=>`<span class="room-category-stat"><span>${esc(name(t.label))}</span><strong>${t.count}</strong></span>`).join('')}${types.length>2?`<span class="room-category-more">+${types.length-2} more ${types.length-2===1?'type':'types'}</span>`:''}</span>`:'';
   const roomName=rc?.after.name||r.name,roomType=rc?.after.room_type||r.room_type,floor=rc?.after.floor!==undefined?rc.after.floor:r.floor;
   return `<section class="room-section live-room component-room-card" aria-labelledby="live-room-${i}"><div class="component-room-summary"><div class="component-room-heading"><h2 id="live-room-${i}">${esc(roomName)}</h2><div class="component-room-meta"><span>Type <strong>${esc(name(roomType))}</strong></span>${floor!==null&&floor!==undefined&&floor!==''?`<span>Floor <strong>${esc(floor)}</strong></span>`:''}${r.needs_review?'<span class="room-needs-review">Needs review</span>':''}</div></div><div class="component-room-counts"><span>${r.photos.length} ${r.photos.length===1?'photo':'photos'}</span>${counting?`<span>${count} ${count===1?'component':'components'}</span><span>${types.length} ${types.length===1?'type':'types'}</span>`:''}</div><div class="component-room-preview"><span class="room-summary-previews">${r.photos.slice(0,1).map((p,n)=>`<a class="room-summary-link" href="${Live.route('viewer',s.id,p.document_id,mode==='grouping'?'rooms':mode==='components'?'components':undefined)}" aria-label="Open photo ${n+1} of ${esc(roomName)}">${preview(p,'','room-summary-thumb')}</a>`).join('')}${r.photos.length>1?`<span class="room-preview-more">+${r.photos.length-1} more ${r.photos.length===2?'photo':'photos'}</span>`:''}${!r.photos.length?'<span class="room-preview-empty">No photos</span>':''}</span><button class="button small component-room-toggle" type="button" data-live="toggle-room" data-value="${esc(r.id)}" data-room-scope="${esc(scope)}" aria-expanded="${!collapsed}" aria-controls="live-room-body-${i}"><span class="when-closed">Show ${counting?'components':'photos'}</span><span class="when-open">Hide ${counting?'components':'photos'}</span><span class="sr-only"> in ${esc(roomName)}</span>${icon('down',16)}</button></div>${typePreview}</div><div class="room-section-body" id="live-room-body-${i}" ${collapsed?'hidden':''}><div class="live-room-tools">${open&&grouping?`<button class="button small" data-live="edit-room" data-value="${esc(r.id)}">${icon('edit',13)}Edit room</button>${list.length>1?`<button class="button small" data-live="merge-room" data-value="${esc(r.id)}">Merge into another room</button>`:''}`:''}${rc?`<span class="live-mock-tag">${esc(rc.summary)}</span>`:''}</div><div class="room-photo-grid">${r.photos.map(card).join('')}</div>${counting?inventoryTable(r,open,stage):''}</div></section>`
  }).join('')||'<div class="empty-screen"><h2>No rooms yet</h2><p>Rooms appear when the photos are analyzed.</p></div>'}</div>${decisionBar(stage,what)}`;
 }
 rooms=function(){return Live.withStudy(s=>roomsPage(s,G.componentsGate(s)?'grouping':'single'))};
 Live.componentsScreen=()=>Live.withStudy(s=>G.componentsGate(s)?roomsPage(s,'components'):`${Live.steps(s)}${heading('Components','This study reviews its components on the rooms page (it started before the components review existed).',`<a class="button primary" href="${Live.route('rooms')}">Open the rooms review</a>`)}`);
 function inventoryTable(r,open,stage){
  const corr=pending(stage),sug=M.suggestions(r);
  const adding=[...corr.values()].filter(c=>c.entity_type==='room_component'&&c.entity_id===r.id);
  const addButton=open?`<button class="button small" data-live="add-room-component" data-value="${esc(r.id)}">${icon('plus',13)}Add a component to this room</button>`:'';

  if(!r.inventory.length&&!adding.length)return `<p class="room-section-empty">No components in this room’s inventory.</p><div class="live-room-tools">${addButton}</div>`;
  // Each edited value shows the AI's value struck through beside the engineer's; a removed row stays, struck through, until it is sent.
  const price=Boolean(Live.caps?.unitCostOverride),usd=v=>new Intl.NumberFormat('en-US',{style:'currency',currency:'USD'}).format(Number(v));
  const was=(ai,now)=>now!==undefined&&String(now??'')!==String(ai??'')?`<s class="live-ai" title="Basis AI's value">${esc(ai??'—')}</s> <span class="live-engineer">${esc(now??'—')}</span>`:esc(ai??'—');
  const row=c=>{const cid=c.component_id,k=corr.get('component:'+cid),gone=corr.get('component_remove:'+cid),a=k?.after||{},s=sug.get(c.label),suggest=open&&!gone&&M.raised(s)&&a.count===undefined&&M.rowFor(r,c.label)?.component_id===cid;
   if(gone)return `<tr class="live-row-removed"><td><s>${esc(name(c.label))}</s><small class="live-edited-chip is-removed">Removed by you · pending</small>${gone.reason?`<small class="live-row-reason">“${esc(gone.reason)}”</small>`:''}</td><td class="num"><s>${esc(c.count)}</s></td><td><s>${esc(c.material??'—')}</s></td><td><s>${esc(c.attachment??'—')}</s></td>${price?'<td class="num">—</td>':''}<td class="text-right">${open?`<button class="button small" data-live="drop-correction" data-stage="${stage}" data-value="${esc('component_remove:'+cid)}">Reset to Basis AI</button>`:''}</td></tr>`;
   return `<tr class="${k?'live-row-edited':''}"><td><b>${was(name(c.label),a.label!==undefined?name(a.label):undefined)}</b>${c.added?'<small class="live-mock-tag">added</small>':''}${k?'<small class="live-edited-chip">Edited by you · pending</small>':''}${k?.reason?`<small class="live-row-reason">“${esc(k.reason)}”</small>`:''}</td><td class="num">${was(c.count,a.count)}${suggest?`<div class="live-suggest-count"><span title="The most counted in one photo of this room${s.manual_count?`, ${s.manual_count} of them added by an engineer`:''}">Photos now show ${s.suggested} · inventory ${a.count??c.count}</span> <button class="button small" data-live="use-suggested" data-value="${esc(cid)}" data-room="${esc(r.id)}">Use ${s.suggested}</button></div>`:''}</td><td>${was(c.material,a.material)}</td><td>${was(c.attachment,a.attachment)}</td>${price?`<td class="num">${a.unit_cost!=null?`<s class="live-ai">Cost table</s> <span class="live-engineer">${usd(a.unit_cost)}</span>${a.unit_cost_source?`<small class="live-row-reason">${esc(a.unit_cost_source)}</small>`:''}`:'<span class="muted">Cost table</span>'}</td>`:''}<td class="text-right">${open?`<div class="live-row-actions"><button class="button small" data-live="edit-component" data-value="${esc(cid)}" data-room="${esc(r.id)}">${icon('edit',13)}Edit</button>${k?`<button class="button small quiet" data-live="drop-correction" data-stage="${stage}" data-value="${esc('component:'+cid)}">Reset to Basis AI</button>`:''}</div>`:''}</td></tr>`};
  const pendingRow=c=>`<tr><td><b>${esc(name(c.after.label))}</b><small class="live-edited"> · to add</small></td><td class="num">${c.after.count}</td><td>${esc(c.after.material||'—')}</td><td>${esc(c.after.attachment||'—')}</td>${price?'<td class="num"><span class="muted">Cost table</span></td>':''}<td class="text-right"><button class="button small" data-live="drop-correction" data-stage="${stage}" data-value="${esc(c.key)}">Remove</button></td></tr>`;
  return `<div class="tablewrap live-inventory"><table><caption class="sr-only">${esc(r.name)} inventory</caption><thead><tr><th>Component</th><th>Count</th><th>Material</th><th>Attachment</th>${price?'<th class="num">Unit price</th>':''}<th></th></tr></thead><tbody>${r.inventory.map(row).join('')}${adding.map(pendingRow).join('')}</tbody></table><div class="live-room-tools">${addButton}</div></div>`;
 }
 const roomById=id=>roomsEntry(L.study).data.items.find(r=>r.id===id);
 Live.actions['toggle-room']=(el,id)=>{
  const expanded=L.roomExpansion?.get(el.dataset.roomScope);if(!expanded)return;
  expanded.has(id)?expanded.delete(id):expanded.add(id);const open=expanded.has(id);
  el.setAttribute('aria-expanded',String(open));root.querySelector('#'+el.getAttribute('aria-controls')).hidden=!open;
 };
 Live.actions['flag-photo']=(el,doc)=>{const key='photo:'+doc,c=pending(editStage());if(c.has(key)){c.delete(key);Live.render();return}addCorrection(editStage(),{key,entity_type:'photo',entity_id:doc,before:null,after:{},reason:'Re-analyze this photo.',title:el.dataset.name,summary:'re-analyze the photo'})};
 Live.actions['move-photo']=(el,doc)=>{const all=roomsEntry(L.study).data.items,from=all.find(r=>r.photos.some(p=>p.document_id===doc)),photo=from?.photos.find(p=>p.document_id===doc)||{document_id:doc,filename:'Photo'},others=all.filter(r=>r.id!==from?.id),key='photo_room:'+doc,cur=pending('rooms_review').get(key);
  const m=modal('Move '+esc(photo.filename),`<p>The photo moves to the room you choose when you request corrections; its components go with it. Nothing is analyzed again.</p><div class="field"><label for="live-move">Move to</label><select id="live-move">${others.map(o=>`<option value="${esc(o.id)}" ${cur?.after.room_id===o.id?'selected':''}>${esc(o.name)}</option>`).join('')}</select></div>`,`${cur?'<button class="button" id="live-unmove">Keep it here</button>':closeBtn}<button class="button primary" id="live-save">Add correction</button>`);
  m.querySelector('#live-unmove')?.addEventListener('click',()=>{pending('rooms_review').delete(key);m.remove();Live.render()});
  m.querySelector('#live-save').onclick=()=>{const to=others.find(o=>o.id===m.querySelector('#live-move').value);m.remove();addCorrection('rooms_review',G.moveCorrection(photo,from,to))}};
 Live.actions['edit-room']=(el,id)=>{const r=roomById(id),cur=pending('rooms_review').get('room:'+id)?.after||{};
  const m=modal('Rename or retype '+esc(r.name),`<div class="field"><label for="live-room-name">Room name</label><input id="live-room-name" value="${esc(cur.name??r.name)}" maxlength="120"></div><div class="field" style="margin-top:12px"><label for="live-room-type">Room type</label><input id="live-room-type" value="${esc(cur.room_type??r.room_type)}" maxlength="64"></div><div class="field" style="margin-top:12px"><label for="live-room-floor">Floor</label><input id="live-room-floor" value="${esc(cur.floor??r.floor??'')}" maxlength="64"></div>`,`${closeBtn}<button class="button primary" id="live-save">Add correction</button>`);
  m.querySelector('#live-save').onclick=()=>{const after={},n=m.querySelector('#live-room-name').value.trim(),t=m.querySelector('#live-room-type').value.trim(),f=m.querySelector('#live-room-floor').value.trim();
   if(n&&n!==r.name)after.name=n;if(t&&t!==r.room_type)after.room_type=t;if(f!==(r.floor||''))after.floor=f||null;
   if(!Object.keys(after).length){pending('rooms_review').delete('room:'+id);m.remove();Live.render();return}
   m.remove();addCorrection('rooms_review',{key:'room:'+id,entity_type:'room',entity_id:id,before:{name:r.name,room_type:r.room_type,floor:r.floor},after,reason:null,title:r.name,summary:Object.entries(after).map(([k,v])=>`${k} → ${v??'none'}`).join(', ')});
  }};
 Live.actions['merge-room']=(el,id)=>{const r=roomById(id),others=roomsEntry(L.study).data.items.filter(x=>x.id!==id);
  const m=modal('Merge '+esc(r.name),`<p>Its photos and inventory move into the room you choose.</p><div class="field"><label for="live-merge">Merge into</label><select id="live-merge">${others.map(o=>`<option value="${esc(o.id)}">${esc(o.name)}</option>`).join('')}</select></div>`,`${closeBtn}<button class="button primary" id="live-save">Add correction</button>`);
  m.querySelector('#live-save').onclick=()=>{const into=m.querySelector('#live-merge').value,target=others.find(o=>o.id===into);m.remove();addCorrection('rooms_review',{key:'room:'+id,entity_type:'room',entity_id:id,before:null,after:{merge_into:into},reason:null,title:r.name,summary:'merge into '+target.name})}};
 // One dialog corrects an inventory row: type, count, material, attachment, a reason, and, when
 // the API offers unit_cost_override (GET /v1/capabilities, proposed), a unit price with its
 // source. Remove row is a component_remove (reason required); Reset to AI drops this row's
 // unsent corrections. Each field names the AI's value.
 Live.actions['edit-component']=(el,cid)=>{const r=roomById(el.dataset.room),c=r.inventory.find(x=>x.component_id===cid),st=editStage(),key='component:'+cid,dropKey='component_remove:'+cid,prior=pending(st).get(key),cur=prior?.after||{},gone=pending(st).get(dropKey),price=Boolean(Live.caps?.unitCostOverride);
  const ai=v=>`<small class="live-ai-hint">Basis AI: ${esc(v??'—')}</small>`;
  const m=modal(`Correct room inventory · ${esc(r.name)} · ${esc(name(c.label))}`,`<p class="live-scope">Changes the priced count in ${esc(r.name)}, not an outline on a photo. Sent with Review &amp; send.</p><div class="field"><label for="live-comp-label">Component type ${ai(name(c.label))}</label><select id="live-comp-label">${LABELS.map(l=>`<option value="${l}" ${(cur.label||c.label)===l?'selected':''}>${esc(name(l))}</option>`).join('')}</select></div><div class="field" style="margin-top:12px"><label for="live-comp-count">Count in this room ${ai(c.count)}</label><div class="live-stepper"><button type="button" class="button" data-step="-1" aria-label="One fewer">−</button><input id="live-comp-count" type="number" min="1" max="${M.MAX_COUNT}" step="1" inputmode="numeric" value="${esc(cur.count??c.count)}"><button type="button" class="button" data-step="1" aria-label="One more">+</button></div></div><div class="live-field-pair"><div class="field"><label for="live-comp-material">Material ${ai(c.material)}</label><input id="live-comp-material" value="${esc(cur.material??c.material??'')}" maxlength="120"></div><div class="field"><label for="live-comp-attachment">Attachment ${ai(c.attachment)}</label><input id="live-comp-attachment" value="${esc(cur.attachment??c.attachment??'')}" maxlength="120" placeholder="e.g. built-in, removable"></div></div>${price?`<div class="live-field-pair"><div class="field"><label for="live-comp-price">Unit price, USD ${ai('cost table')}</label><input id="live-comp-price" inputmode="decimal" value="${esc(cur.unit_cost??'')}" placeholder="Cost table"></div><div class="field"><label for="live-comp-price-source">Price source</label><input id="live-comp-price-source" maxlength="300" value="${esc(cur.unit_cost_source??'')}" placeholder="e.g. Vendor quote, Nov 2026"></div></div>`:''}<div class="field" style="margin-top:12px"><label for="live-comp-reason">Reason</label><textarea id="live-comp-reason" rows="2" maxlength="500">${esc(prior?.reason||gone?.reason||'')}</textarea><small class="live-field-help">Required to remove the row${price?' or to set a price':''}.</small></div>`,`<span class="live-modal-left"><button class="button danger" id="live-remove-row">Remove row</button>${prior||gone?'<button class="button quiet" id="live-reset-ai">Reset to Basis AI</button>':''}</span><span class="live-modal-right">${closeBtn}<button class="button primary" id="live-save">Add correction</button></span>`);
  const q=sel=>m.querySelector(sel),countIn=q('#live-comp-count'),reasonIn=q('#live-comp-reason');
  countIn?.focus();// modal() focuses the first input or button: here the One fewer stepper, which Enter or Space would press
  m.querySelectorAll('[data-step]').forEach(b=>b.onclick=()=>{const n=(M.validCount(countIn.value)??c.count)+Number(b.dataset.step);countIn.value=String(Math.min(M.MAX_COUNT,Math.max(1,n)))});
  const title=`${name(c.label)} (${r.name})`;
  q('#live-reset-ai')?.addEventListener('click',()=>{pending(st).delete(key);pending(st).delete(dropKey);m.remove();Live.render();toast('Back to Basis AI’s values.')});
  q('#live-remove-row').onclick=()=>{const reason=reasonIn.value.trim();if(!reason){toast('Say why this row should go.');reasonIn.focus();return}
   pending(st).delete(key);m.remove();addCorrection(st,{key:dropKey,entity_type:'component_remove',entity_id:cid,before:{label:c.label,material:c.material,attachment:c.attachment,count:c.count},after:{},reason,title,summary:'Remove the row'})};
  q('#live-save').onclick=()=>{const after={},l=q('#live-comp-label').value,mat=q('#live-comp-material').value.trim(),att=q('#live-comp-attachment').value.trim(),count=M.validCount(countIn.value),reason=reasonIn.value.trim();
   if(count===null){toast(`The count is a whole number from 1 to ${M.MAX_COUNT}.`);countIn.focus();return}
   if(l!==c.label)after.label=l;if(count!==c.count)after.count=count;if(mat!==(c.material||''))after.material=mat||null;if(att!==(c.attachment||''))after.attachment=att||null;
   if(price){const raw=q('#live-comp-price').value.trim().replace(/[$,\s]/g,''),src=q('#live-comp-price-source').value.trim();
    if(raw){const n=Number(raw);if(!Number.isFinite(n)||n<=0||n>1e7){toast('Enter a unit price above $0 and up to $10,000,000.');q('#live-comp-price').focus();return}
     if(!src){toast('Say where the price comes from.');q('#live-comp-price-source').focus();return}if(!reason){toast('Say why the cost table’s price is wrong.');reasonIn.focus();return}
     after.unit_cost=n;after.unit_cost_source=src}}
   m.remove();pending(st).delete(dropKey);if(!Object.keys(after).length){pending(st).delete(key);Live.render();return}
   addCorrection(st,{key,entity_type:'component',entity_id:cid,before:{label:c.label,material:c.material,attachment:c.attachment,count:c.count},after,reason:reason||null,title,summary:Object.entries(after).map(([k,v])=>`${k==='label'?'type':k.replace(/_/g,' ')} → ${k==='label'?name(v):v??'none'}`).join(', ')});
  }};
 Live.actions['use-photo-count']=(el,cid)=>{const r=roomById(el.dataset.room),c=r.inventory.find(x=>x.component_id===cid),s=M.suggestions(r).get(c.label);if(!s)return;
  addCorrection(editStage(),M.countCorrection(r,c,M.photoRowCount(c,s),pending(editStage()).get('component:'+cid),name))};
 Live.actions['use-suggested']=(el,cid)=>{const r=roomById(el.dataset.room),c=r.inventory.find(x=>x.component_id===cid),s=M.suggestions(r).get(c.label),key='component:'+cid;
  addCorrection(editStage(),M.countCorrection(r,c,M.suggestedRowCount(c,s),pending(editStage()).get(key),name))};
 Live.actions['add-room-component']=(el,rid)=>{const r=roomById(rid),label=el.dataset.label||'',count=el.dataset.count||'1';
  const options=(list,chosen)=>`<option value="">Not specified</option>${list.map(v=>`<option value="${v}" ${v===chosen?'selected':''}>${esc(name(v))}</option>`).join('')}`;
  const m=modal('Add a component to '+esc(r.name),`<p>For a component the room’s inventory is missing. It is classified by the rules table like any component and priced at this count when you request corrections.</p><div class="field"><label for="live-add-comp-label">Component</label><select id="live-add-comp-label">${LABELS.map(l=>`<option value="${l}" ${l===label?'selected':''}>${esc(name(l))}</option>`).join('')}</select></div><div class="field" style="margin-top:12px"><label for="live-add-comp-count">Count in this room</label><input id="live-add-comp-count" type="number" min="1" max="${M.MAX_COUNT}" step="1" inputmode="numeric" value="${esc(count)}"></div><div class="field" style="margin-top:12px"><label for="live-add-comp-material">Material</label><select id="live-add-comp-material">${options(M.MATERIALS,'')}</select></div><div class="field" style="margin-top:12px"><label for="live-add-comp-attachment">Attachment</label><select id="live-add-comp-attachment">${options(M.ATTACHMENTS,'')}</select></div>`,`${closeBtn}<button class="button primary" id="live-save">Add correction</button>`);
  m.querySelector('#live-save').onclick=()=>{const n=M.validCount(m.querySelector('#live-add-comp-count').value);
   if(n===null){toast(`The count is a whole number from 1 to ${M.MAX_COUNT}.`);return}
   const values={label:m.querySelector('#live-add-comp-label').value,count:n,material:m.querySelector('#live-add-comp-material').value||null,attachment:m.querySelector('#live-add-comp-attachment').value||null};
   m.remove();addCorrection(editStage(),M.roomComponentCorrection(r,values,name));
  }};

 /* ---------- the photo component page ---------- */
 // Photo review is implemented by the shared vision-workbench.js.
 /* ---------- assets review ---------- */
 const assetsEntry=s=>Live.load(`assets:${s.id}:${s.revision}`,()=>api.assets(s.id,s.revision));
 assets=function(){
  return Live.withStudy(s=>{
   const e=assetsEntry(s);if(!e.done)return `${Live.steps(s)}${Live.loading('Loading assets…')}`;if(e.error)return Live.failed(e.error,'reload-study');
   const roomEntry=Live.load(`rooms:${s.id}:${s.revision}`,()=>api.rooms(s.id,s.revision));
   return `${Live.steps(s)}${heading('Review assets','')}${BasisReviewLayout.assets({items:e.data.items,study:s,rooms:roomEntry.data?.items||[],corrections:pending('assets_review')})}${decisionBar('assets_review','Assets')}`;
  });
 };
 assetDetail=function(){
  return Live.withStudy(s=>{
   const e=assetsEntry(s);if(!e.done)return Live.loading('Loading assets…');if(e.error)return Live.failed(e.error,'reload-study');
   const items=e.data.items,a=items.find(x=>x.id===L.docId)||items[0];if(!a)return heading('No assets','This study has no assets yet.');
   Live.ensureAssetsDraft(s,items);
   const ev=Live.load(`evidence:${s.id}:${s.revision}:${a.id}`,()=>api.evidence(s.id,a.id)),evidence=ev.data?.items?.[0],c=pending('assets_review').get(a.id),after=c?.after||{};
   const SI=globalThis.BasisSameItems;
   return `${Live.steps(s)}${heading(esc(SI&&SI.isCarrier(a)?SI.title(a):a.label?name(a.label):a.category),`${esc(s.property_name)}${a.room?' / '+esc(a.room.name):''} / ${esc(a.category)}`,`<a class="button" href="${Live.route('assets')}">${icon('back')}All assets</a>`)}<div class="asset-layout"><nav class="asset-nav" aria-label="Assets">${items.map(x=>`<a class="${x.id===a.id?'active':''}" href="${Live.route('asset-detail',s.id,x.id)}"><span class="asset-nav-name">${esc(x.label?name(x.label):x.category)}${x.room?.name?`<small>${esc(x.room.name)}</small>`:''}</span><span class="small">${x.needs_review?'○':'✓'}</span></a>`).join('')}</nav><section class="asset-main"><div class="row between">${a.needs_review&&!Live.gateOpen('assets_review')?'<span class="badge">Flagged at review</span>':`<span class="badge ${a.needs_review?'review':'complete'}">${a.needs_review?'Needs review':'OK'}</span>`}</div>${(()=>{const q=a.takeoff?.quantity!=null?Number(a.takeoff.quantity):null,uc=a.cost?.unit_cost,t=a.cost?.total,usd=v=>v==null||v===''?'Unpriced':Number(v).toLocaleString('en-US',{style:'currency',currency:'USD'});
    // A row counted on another row holds no quantity or dollars of its own: say where they are, never 0 and $0.00.
    const host=SI&&SI.isFolded(a)?SI.hostOf(a,new Map(items.map(x=>[x.id,x]))):null;
    if(host){const on=`<small><a href="${Live.route('asset-detail',s.id,host.id)}">on the ${esc(SI.group(host))} row</a></small>`;return `<dl class="asset-facts si-facts"><div><dt>Quantity</dt><dd>—${on}</dd></div><div><dt>Unit cost</dt><dd>—</dd></div><div><dt>Total</dt><dd>—${on}</dd></div><div><dt>Recovery class</dt><dd>${esc(BUCKETS[a.bucket]||a.bucket||'—')}</dd></div><div><dt>Room</dt><dd>${esc(a.room?.name||'—')}</dd></div></dl>`}
    return `<dl class="asset-facts"><div><dt>Quantity</dt><dd>${q===null?'—':`${q.toLocaleString('en-US',{maximumFractionDigits:2})} ${esc(a.takeoff?.unit||'')}`}</dd></div><div><dt>Unit cost</dt><dd>${esc(usd(uc))}</dd></div><div><dt>Total</dt><dd>${esc(usd(t))}</dd></div><div><dt>Recovery class</dt><dd>${esc(BUCKETS[a.bucket]||a.bucket||'—')}</dd></div><div><dt>Room</dt><dd>${esc(a.room?.name||'—')}</dd></div></dl>`})()}${Live.sameItemSection?Live.sameItemSection(s,a,items):''}${a.review_reasons.length?`<details class="note asset-review-warning ${Live.gateOpen('assets_review')?'':'is-retained'}" style="margin-top:14px" open><summary><h3>${Live.gateOpen('assets_review')?'Why it needs review':'Why it was flagged'}</h3></summary><ul class="flag-list">${globalThis.BasisErrorHelp?BasisErrorHelp.flags(a.review_reasons,a.review_codes):BasisReasons.items(a.review_reasons)}${SI?.materialNotPriced(a)?`<li class="flag-row si-material-row"><p>${esc(SI.materialNotPriced(a))}</p></li>`:''}</ul></details>`:''}<div class="line-item"><span class="muted">Category</span><strong>${esc(after.category||a.category)}</strong></div><div class="line-item"><span class="muted">Recovery period</span><strong>${esc(BUCKETS[after.bucket||a.bucket])} · ${esc(after.recovery_period||a.recovery_period)} years</strong></div><div class="line-item"><span class="muted">Method</span><strong>${esc(METHOD_WORDS[a.method]||String(a.method||'Not recorded').replace(/_/g,' '))}</strong></div><div class="line-item"><span class="muted">IRS section</span><strong>${esc(after.irs_section||a.irs_section||'—')}</strong></div>${Live.gateOpen('assets_review')?`<div class="row wrap" style="margin-top:16px"><button class="button" data-live="edit-asset" data-value="${esc(a.id)}">${icon('edit',14)}${c?'Edit correction':'Correct classification'}</button>${Live.measureButton?Live.measureButton(s,a,{primary:true,small:false}):''}${Live.sameItemButton?Live.sameItemButton(s,a):''}${Live.streetButton?Live.streetButton(s,a):''}</div>`:''}${Live.draftCard?Live.draftCard(s,a):''}${Live.measurementCard?Live.measurementCard(s,a):''}${Live.assetInsights?Live.assetInsights(a,s):''}<h3 style="margin-top:24px">Citations</h3>${!ev.done?Live.loading('Loading evidence…'):ev.error?Live.failed(ev.error):BasisCitations.list(evidence?.citations,a.review_reasons)}</section><aside class="reference-panel"><div><h3>Photo evidence</h3>${!ev.done?'':evidence?.photos?.length?evidence.photos.map(p=>`<figure class="live-evidence-photo"><div class="photo-canvas">${Live.photo(p.document_id,p.filename,'live-evidence-img')}</div><figcaption class="live-evidence-caption"><span class="live-evidence-file" title="${esc(p.filename)}">${esc(p.filename)}</span><span>${p.role==='source'?'Where it was seen':'Room photo'} · ${(n=>n?`${n} counted`:'none counted')(p.instances.filter(i=>i.counted&&(!evidence.component_label||i.label===evidence.component_label)).length)}</span><a class="screen-link" href="${Live.route('viewer',s.id,p.document_id)}">Open photo</a></figcaption></figure>`).join(''):'<p class="small">No photos linked to this asset.</p>'}</div>${Live.streetRef?Live.streetRef(s,a,{button:!Live.gateOpen('assets_review')}):''}</aside></div>${decisionBar('assets_review','Assets')}${Live.measureDialog?Live.measureDialog():''}${Live.streetDialog?Live.streetDialog():''}`;
  });
 };
 const evidenceLayers=[];
 Live.afterRender.push(()=>{
  evidenceLayers.splice(0).forEach(l=>l.destroy());if(state.screen!=='asset-detail')return;
  const a=L.cache.get(`assets:${L.studyId}:${L.study?.revision}`)?.data?.items,asset=a?.find(x=>x.id===L.docId)||a?.[0];if(!asset)return;
  const ev=L.cache.get(`evidence:${L.studyId}:${L.study.revision}:${asset.id}`)?.data?.items?.[0];if(!ev)return;
  root.querySelectorAll('img.live-evidence-img').forEach(img=>{const p=ev.photos.find(x=>x.document_id===img.dataset.liveDoc);if(!p?.instances.length)return;
   // The photo's instances of this component: counted ones are lit, candidates are not.
   const label=ev.component_label||p.instances[0].label,l=BasisMaskLayer.attach(img,{});l.set({instances:p.instances,mode:'spotlight',focusLabel:label});evidenceLayers.push(l)});
 });
 // From an asset to the room its component is counted in: Components, filtered to that room (live/room-filter.js).
 Live.actions['edit-asset']=(el,id)=>{const a=assetsEntry(L.study).data.items.find(x=>x.id===id),cur=pending('assets_review').get(id)?.after||{},
   // The row's current value under each field: Basis AI's, or the engineer's own where an earlier correction of that field stands.
   mine=Live.standingCorrection(a)||{},ai=(v,...fields)=>`<small class="live-ai-hint">${fields.some(f=>f in mine)?'Set by you':'Basis AI'}: ${esc(v===null||v===undefined||v===''?'—':v)}</small>`;
  const SI=globalThis.BasisSameItems,scope=Live.sameItemScope?.(a)||null,mnp=SI?.materialNotPriced(a);
  // A row counted on another row holds 0 of its own: the field says where its quantity is and
  // what its photographs saw, and stays empty unless the engineer gives it a quantity of its own.
  const folded=SI&&SI.isFolded(a)?SI.hostOf(a,new Map(assetsEntry(L.study).data.items.map(x=>[x.id,x]))):null,seenN=Number(SI?.inputs(a).count),seen=folded&&['window','exterior_door','garage_door'].includes(a.label)&&Number.isFinite(seenN)?seenN:null;
  const m=modal('Correct '+esc(SI&&SI.isCarrier(a)?SI.title(a):a.label?name(a.label):a.category),`<p>Sent with Review &amp; send; the schedule is rebuilt with it.${Live.caps?.unitCostOverride?' A unit price you set replaces the cost table’s.':''}</p>${scope?`<p class="si-scope si-scope-${scope.kind}" role="note">${esc(scope.text)}</p>`:''}${mnp?`<p class="si-material" role="note">${esc(mnp)}</p>`:''}<div class="field"><label for="live-asset-category">Category ${ai(a.category,'category')}</label><input id="live-asset-category" value="${esc(cur.category??a.category)}" maxlength="120"></div><div class="field" style="margin-top:12px"><label for="live-asset-bucket">Class ${ai(BUCKETS[a.bucket]||a.bucket,'bucket')}</label><select id="live-asset-bucket">${Object.entries(BUCKETS).map(([k,l])=>`<option value="${k}" ${(cur.bucket||a.bucket)===k?'selected':''}>${l}</option>`).join('')}</select></div><div class="field" style="margin-top:12px"><label for="live-asset-period">Years ${ai(a.recovery_period,'recovery_period','bucket')}</label><input id="live-asset-period" inputmode="decimal" value="${esc(cur.recovery_period??a.recovery_period)}"></div><div class="field" style="margin-top:12px"><label for="live-asset-irs">IRS section ${ai(a.irs_section,'irs_section')}</label><input id="live-asset-irs" value="${esc(cur.irs_section??a.irs_section??'')}" maxlength="64"></div><fieldset class="live-asset-quantity"><legend>Measured quantity</legend><div class="field"><label for="live-asset-qty">Quantity ${folded?`<small class="live-ai-hint" title="On the ${esc(SI.group(folded))} row${seen!=null?`; ${esc(seen)} seen here`:''}">On another row</small>`:ai(a.takeoff?.quantity!=null?Number(a.takeoff.quantity):null,'quantity','measurement')}</label><input id="live-asset-qty" inputmode="decimal" value="${esc(cur.quantity??(folded?'':a.takeoff?.quantity!=null?Number(a.takeoff.quantity):''))}"${folded?` placeholder="${seen!=null?`${esc(seen)} seen`:'None'}"`:''}></div><div class="field"><label for="live-asset-unit">Unit ${ai(a.takeoff?.unit,'quantity_unit','measurement')}</label><select id="live-asset-unit" data-native="true">${[...new Set(['EA','SF','LF','SY',...(a.takeoff?.unit?[a.takeoff.unit]:[])])].map(u=>`<option ${(cur.quantity_unit||a.takeoff?.unit)===u?'selected':''}>${u}</option>`).join('')}</select></div><div class="field live-asset-qty-source"><label for="live-asset-qty-source">Where it was measured</label><input id="live-asset-qty-source" maxlength="300" placeholder="e.g. sketch p. 4" value="${esc(cur.quantity_source||'')}"></div></fieldset>${Live.caps?.unitCostOverride?`<div class="live-field-pair"><div class="field"><label for="live-asset-price">Unit price, USD <small class="live-ai-hint">${a.cost?.override?`Set by ${esc(a.cost.override.by_name||'an engineer')}: ${esc(new Intl.NumberFormat('en-US',{style:'currency',currency:'USD'}).format(Number(a.cost.unit_cost)))}`:a.cost?.unit_cost!=null?`Cost table: ${esc(new Intl.NumberFormat('en-US',{style:'currency',currency:'USD'}).format(Number(a.cost.unit_cost)))}`:folded?'On another row':'Unpriced'}</small></label><input id="live-asset-price" inputmode="decimal" value="${esc(cur.unit_cost??'')}" placeholder="Cost table"></div><div class="field"><label for="live-asset-price-source">Price source</label><input id="live-asset-price-source" maxlength="300" value="${esc(cur.unit_cost_source??'')}" placeholder="e.g. Vendor quote, Nov 2026"></div></div>${a.cost?.override?`<label class="live-asset-clear"><input type="checkbox" id="live-asset-price-clear"> Use the cost table’s price again</label>`:''}`:''}<div class="field" style="margin-top:12px"><label for="live-asset-reason">Reason</label><textarea id="live-asset-reason" rows="2">${esc(pending('assets_review').get(id)?.reason||'')}</textarea></div>${a.room?.name&&!scope?`<p class="live-asset-route">Count wrong? The count comes from ${esc(a.room.name)}’s inventory at Components, which is approved; the assets review cannot change it. Once the study completes, Change Components reopens it.</p>`:''}${Live.caps?.unitCostOverride?'':'<p class="live-asset-limits">Prices come from the firm’s cost table.</p>'}${SI&&a.component_id?(scope?.kind==='linked'?`<p class="si-pick-line">You marked it as the same item as the ${esc(SI.group(scope.host))} row. <button type="button" class="button small" id="si-open-undo">Undo the link</button></p>`:`<p class="si-pick-line">The same item as another row, seen in another photo group? <button type="button" class="button small" id="si-open-pick">Same item as…</button></p>`):''}`,`<span class="live-modal-left">${pending('assets_review').get(id)?'<button class="button quiet" id="live-reset-ai">Reset to Basis AI</button>':Live.standingCorrection(a)?'<button class="button quiet" id="live-reset-standing">Reset to Basis AI</button>':''}${a.component_id&&Live.actions['row-remove']?'<button class="button quiet danger" id="live-remove-asset">Remove from the study</button>':''}</span><span class="live-modal-right">${closeBtn}<button class="button primary" id="live-save">Add correction</button></span>`);
  m.querySelector('#live-remove-asset')?.addEventListener('click',()=>{m.remove();Live.actions['row-remove'](el,id)});
  // One item in several photo groups (live/same-items.js): a row linked to another holds no
  // quantity while the link stands, so its quantity fields wait for the link to be undone.
  if(scope?.kind==='linked')for(const sel of ['#live-asset-qty','#live-asset-unit','#live-asset-qty-source'])m.querySelector(sel)?.setAttribute('disabled','');
  m.querySelector('#si-open-pick')?.addEventListener('click',()=>{m.remove();Live.actions['si-pick'](el,id)});
  m.querySelector('#si-open-undo')?.addEventListener('click',()=>{m.remove();Live.actions['si-undo'](el,id)});
  // A correction sent in an earlier revision stands until the engineer changes it (EVAL_REPORT 114):
  // {reset:true} alone drops it, and the next revision builds the row from Basis's own values.
  m.querySelector('#live-reset-standing')?.addEventListener('click',()=>{const was=Live.standingCorrection(a),reason=m.querySelector('#live-asset-reason')?.value.trim()||null;m.remove();
   addCorrection('assets_review',{key:id,entity_type:'asset',entity_id:id,before:was,after:{reset:true},reason,title:a.label?name(a.label):a.category,summary:'Back to Basis AI’s values'});toast('Set to go back to Basis AI’s values. Send it with Review & send.')});
  m.querySelector('#live-reset-ai')?.addEventListener('click',()=>{pending('assets_review').delete(id);changed('assets_review');m.remove();Live.render();toast('Back to Basis AI’s values.')});
  m.querySelector('#live-save').onclick=()=>{const after={},cat=m.querySelector('#live-asset-category').value.trim(),b=m.querySelector('#live-asset-bucket').value,p=m.querySelector('#live-asset-period').value.trim(),irs=m.querySelector('#live-asset-irs').value.trim(),reason=m.querySelector('#live-asset-reason').value.trim()||null;
   if(cat&&cat!==a.category)after.category=cat;if(b!==a.bucket)after.bucket=b;if(p&&p!==String(a.recovery_period))after.recovery_period=p;if(irs!==(a.irs_section||''))after.irs_section=irs||null;
   if(p&&!(Number(p)>0&&Number(p)<1000)){toast('The recovery period is a positive number of years.');return}
   // A measured quantity goes with its unit and where it was measured (EVAL_REPORT 78).
   const qRaw=m.querySelector('#live-asset-qty').value.trim(),unit=m.querySelector('#live-asset-unit').value,src=m.querySelector('#live-asset-qty-source').value.trim(),q=Number(qRaw);
   const wasQ=a.takeoff?.quantity!=null?Number(a.takeoff.quantity):null,qChanged=qRaw!==''&&(q!==wasQ||unit!==(a.takeoff?.unit||unit));
   if(qChanged){
    if(!(Number.isFinite(q)&&q>0&&q<=10000000)){toast('The quantity is a positive number up to 10,000,000.');return}
    if(!src){toast('Say where the quantity was measured.');return}
    Object.assign(after,{quantity:q,quantity_unit:unit,quantity_source:src});
   }
   // Proposed unit_cost_override (GET /v1/capabilities): a price the engineer sets, with its source and a reason.
   if(Live.caps?.unitCostOverride){const raw=m.querySelector('#live-asset-price').value.trim().replace(/[$,\s]/g,''),psrc=m.querySelector('#live-asset-price-source').value.trim();
    // An engineer's price from an earlier revision goes back to the cost table with unit_cost null.
    if(m.querySelector('#live-asset-price-clear')?.checked){if(!reason){toast('Say why the cost table’s price applies again.');return}after.unit_cost=null}
    else if(raw){const n=Number(raw);if(!Number.isFinite(n)||n<=0||n>1e7){toast('Enter a unit price above $0 and up to $10,000,000.');return}
     if(!psrc){toast('Say where the price comes from.');return}if(!reason){toast('Say why the cost table’s price is wrong.');return}
     if(n!==Number(a.cost?.unit_cost))Object.assign(after,{unit_cost:n,unit_cost_source:psrc})}}
   // A traced measurement stays with the classification edited beside it (one correction per asset).
   const traced=pending('assets_review').get(id)?.after?.measurement;if(traced&&after.quantity===undefined)after.measurement=traced;
   // A queued link stays with the row's other changes (one correction per asset); the API refuses
   // a quantity sent with it, so the dialog says so instead.
   const queued=pending('assets_review').get(id)?.after||{};for(const k of ['same_item_as','own_item'])if(k in queued)after[k]=queued[k];
   if(after.same_item_as!=null&&(after.quantity!==undefined||after.measurement)){toast('A row that is the same item as another holds no quantity of its own. Undo the link first, or set the quantity on the row that carries the item.');return}
   m.remove();if(!Object.keys(after).length){pending('assets_review').delete(id);changed('assets_review');Live.render();return}
   addCorrection('assets_review',{key:id,entity_type:'asset',entity_id:id,before:{category:a.category,bucket:a.bucket,recovery_period:a.recovery_period,irs_section:a.irs_section,...(after.quantity!==undefined?{quantity:a.takeoff?.quantity??null,quantity_unit:a.takeoff?.unit??null}:{})},after,reason,title:a.label?name(a.label):a.category,summary:Object.entries(after).filter(([k])=>!['quantity_unit','quantity_source'].includes(k)).map(([k,v])=>k==='quantity'?`quantity → ${v} ${after.quantity_unit}`:`${k} → ${k==='bucket'?BUCKETS[v]:v??'none'}`).join(', ')});
  }};

 /* ---------- completed schedule ---------- */
 complete=function(){return Live.resultScreen?Live.resultScreen():Live.loading('Loading results…')};
 Live.actions['export-csv']=()=>{const items=assetsEntry(L.study).data.items,rows=[['component','category','room','class','recovery_period','method','quantity','unit','unit_cost','total','needs_review']].concat(items.map(a=>[a.label||'',a.category,a.room?.name||'',BUCKETS[a.bucket],a.recovery_period,a.method,a.takeoff?.quantity??'',a.takeoff?.unit||'',a.cost?.unit_cost??'',a.cost?.total??'',a.needs_review]));
  const csv=rows.map(r=>r.map(v=>{const s=String(v??'');return /[",\n]/.test(s)?'"'+s.replace(/"/g,'""')+'"':s}).join(',')).join('\n'),url=URL.createObjectURL(new Blob([csv],{type:'text/csv'}));
  const a=Object.assign(document.createElement('a'),{href:url,download:`${L.study.property_name.replace(/[^\w-]+/g,'_')}_schedule_r${L.study.revision}.csv`});document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000)};
 Live.render();
})();
