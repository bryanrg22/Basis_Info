(function(scope){
 'use strict';
 const fields=['purchase_price','acquisition_costs','land_method','appraisal_site_value','appraisal_effective_date','land_appraisal_value','land_appraisal_date','assessor_land_value','assessor_improvement_value','flat_land_percentage','flat_land_source','property_use','dwelling_unit_income_share','transient_lodging','placed_in_service_date','acquisition_date','state','zip'];
 const categories=['abstract_fees','title_search','title_insurance_owner','legal_fees','recording_fees','survey','transfer_taxes','broker_commission','appraisal_buyer','inspection','utility_connection','seller_obligations_paid','other_facilitative'];
 function body(d){const v=Object.fromEntries(fields.filter(k=>k in d).map(k=>[k,d[k]===''?null:d[k]]));v.acquisition_costs=(d.acquisition_costs||[]).map(c=>({category:c.category,amount:c.amount,description:c.description||null}));v.transient_lodging=!!d.transient_lodging;return v}
 // What a start needs that no document carries (basis/domain/intake.py START_REQUIRED), in the
 // form's words. A stored intake already has the first five (the document's own rules), so on
 // one only the state can be missing; a study with no intake lacks them all.
 const START_NEEDS=[['purchase_price','the purchase price'],['acquisition_costs','the acquisition costs'],['land_method','the land value'],['property_use','the property use'],['placed_in_service_date','the placed-in-service date'],['state','the state']];
 const present=v=>v!==null&&v!==undefined&&v!=='';
 function missingForStart(intake){return START_NEEDS.filter(([k])=>!intake||!present(intake[k])).map(([k])=>k)}
 const sentence=list=>list.length<2?list.join(''):`${list.slice(0,-1).join(', ')} and ${list[list.length-1]}`;
 // The fields named, as one phrase. The acquisition costs are left out beside the others: an
 // empty list is an answer, and the form always sends one.
 function needs(keys){const named=START_NEEDS.filter(([k])=>(keys||[]).includes(k)),shown=named.length>1?named.filter(([k])=>k!=='acquisition_costs'):named;return sentence(shown.map(([,label])=>label))}
 // The fields a refused start named (422 intake-required: each errors[].loc is ["intake", <field>]).
 function refusedFields(error){return (error?.errors||[]).map(e=>(e.loc||[])[1]).filter(k=>START_NEEDS.some(([n])=>n===k))}
 // Why a start was refused, in the engineer's words; null for a refusal this page does not explain.
 function startRefusal(error){
  const type=String(error?.type||'').split('/').pop();
  if(error?.code==='BASIS-STUDY-001'||type==='intake-required'){const named=refusedFields(error);return `Basis cannot start this study yet. It needs ${needs(named.length?named:START_NEEDS.map(([k])=>k))}. Add ${named.length===1?'it':'them'} in Study inputs, then start again.`}
  if(error?.code==='BASIS-STUDY-002'||type==='appraisal-required')return 'Basis cannot start this study yet. Its appraisal has not finished uploading.';
  return null;
 }
 // What a study that has not started needs next: its inputs, then its appraisal, then the start.
 function startState(study){
  const docs=study?.documents||[],confirmed=docs.filter(d=>d.uploaded_at),missing=missingForStart(study?.intake);
  const appraisal=confirmed.some(d=>d.kind==='appraisal');
  return {step:missing.length?'inputs':appraisal?'ready':'files',missing,appraisal,confirmed:confirmed.length,total:docs.length};
 }
 const api={fields,categories,body,START_NEEDS,missingForStart,needs,refusedFields,startRefusal,startState};if(typeof module==='object'&&module.exports)module.exports=api;else scope.BasisIntakeView=api;
})(globalThis);
(function(){
 if(!globalThis.BasisLive)return;
 const Live=BasisLive,{api,state:L}=Live,V=BasisResultView,I=BasisIntakeView;
 const canEdit=s=>s.status!=='archived'&&Live.me?.()?.memberships?.some(m=>m.org_id===s.org_id&&['owner','engineer'].includes(m.role));
 const notStarted=s=>s.status==='draft'&&s.current_stage==='uploading';
 // What the engineer has typed is kept while they move between pages, until the stored inputs
 // change under it (saved here, or in another session): then the form shows what is stored.
 const draft=s=>{const key=s.id;if(L.intakeEdit?.key!==key||L.intakeEdit.original!==JSON.stringify(s.intake))L.intakeEdit={key,original:JSON.stringify(s.intake),value:JSON.parse(JSON.stringify(s.intake||{land_method:'appraisal_site_value',property_use:'residential_rental',acquisition_costs:[],transient_lodging:false}))};return L.intakeEdit};
 const field=(d,key,label,extra='')=>`<div class="field"><label for="intake-${key}">${V.esc(label)}</label><input id="intake-${key}" name="${key}" value="${V.esc(d[key]??'')}" ${extra}></div>`;
 const select=(d,key,label,options)=>`<div class="field"><label for="intake-${key}">${label}</label><select data-native="true" id="intake-${key}" name="${key}">${options.map(([v,n])=>`<option value="${v}" ${d[key]===v?'selected':''}>${n}</option>`).join('')}</select></div>`;
 const costRow=(c,i)=>`<div class="intake-cost-row" data-cost-row="${i}"><label><span class="sr-only">Cost category ${i+1}</span><select data-native="true" data-cost="category">${I.categories.map(k=>`<option value="${k}" ${c.category===k?'selected':''}>${V.words(k)}</option>`).join('')}</select></label><label><span class="sr-only">Amount ${i+1}</span><input data-cost="amount" inputmode="decimal" type="number" min="0" step="0.01" required value="${V.esc(c.amount??'')}" placeholder="Amount"></label><label><span class="sr-only">Description ${i+1}</span><input data-cost="description" maxlength="200" value="${V.esc(c.description||'')}" placeholder="Description (optional)"></label><button type="button" class="button small" data-live="remove-intake-cost" data-value="${i}" aria-label="Remove acquisition cost ${i+1}">Remove</button></div>`;
 Live.screens.intake=()=>Live.withStudy(s=>{
  // The API takes the inputs only until the study starts (409 intake-locked after): before the
  // start this page is the last step of starting a study; after it, a record of what was used.
  const d=draft(s).value,open=notStarted(s),disabled=!open||!canEdit(s),state=I.startState(s);
  const lead=open?`<div class="note intake-start-note"><h3>Basis needs these before it can start</h3><p>They come from the closing statement and the appraisal. Basis reads the appraisal only after the study starts, so it cannot fill them in for you. Check them before you start: they are locked once the study starts.</p></div>`:'<p class="result-warning">These inputs were set when the study started and are locked: the results and the report are priced from them.</p>';
  return heading('Study inputs',open?'The last step before Basis starts: the purchase, the land and the use.':'Purchase, land and use information behind the basis worksheet.',s.status==='completed'?V.link('complete',s.id,'Back to results'):V.link('processing',s.id,'Back to the study'))+`<form id="study-intake-form" class="results-workspace" data-intake-mode="${open?'start':'locked'}">${lead}<div id="intake-errors" role="alert" tabindex="-1" hidden></div><fieldset ${disabled?'disabled':''}><legend class="sr-only">Study inputs</legend><div class="result-columns"><div>${V.section('Purchase and use',`<div class="form-grid">${field(d,'purchase_price','Purchase price (USD)','type="number" min="0.01" max="1000000000000" step="0.01" required')}${select(d,'property_use','Property use',[['residential_rental','Residential rental'],['nonresidential','Nonresidential']])}${field(d,'dwelling_unit_income_share','Dwelling-unit income share (0–1)','type="number" min="0" max="1" step="0.000001"')}${field(d,'placed_in_service_date','Placed-in-service date','type="date" required')}${field(d,'acquisition_date','Acquisition date (optional)','type="date"')}${field(d,'state','State','pattern="[A-Z]{2}" maxlength="2" required placeholder="CA"')}${field(d,'zip','ZIP code','pattern="[0-9]{5}(-[0-9]{4})?" placeholder="90001"')}</div><label class="result-checkbox"><input type="checkbox" name="transient_lodging" ${d.transient_lodging?'checked':''}>More than half of units are transient lodging</label>` )}</div><div>${V.section('Land value',`${select(d,'land_method','Valuation method',[['appraisal_site_value','Appraisal site value'],['land_appraisal','Separate land appraisal'],['flat_percentage','Cited percentage']])}<div class="form-grid" data-land="appraisal_site_value">${field(d,'appraisal_site_value','Appraisal site value (USD)','type="number" min="0" step="0.01"')}${field(d,'appraisal_effective_date','Appraisal effective date','type="date"')}</div><div class="form-grid" data-land="land_appraisal">${field(d,'land_appraisal_value','Land appraisal value (USD)','type="number" min="0" step="0.01"')}${field(d,'land_appraisal_date','Land appraisal date','type="date"')}</div><div data-land="flat_percentage">${field(d,'flat_land_percentage','Land percentage (12 means 12%)','type="number" min="0.000001" max="99.999999" step="0.000001"')}${field(d,'flat_land_source','Source for percentage','maxlength="200"')}</div>${V.disclosure('Assessor cross-check (optional)',`<div class="form-grid">${field(d,'assessor_land_value','Assessor land value (USD)','type="number" min="0" step="0.01"')}${field(d,'assessor_improvement_value','Assessor improvements (USD)','type="number" min="0" step="0.01"')}</div>`)}`)}</div></div>${V.section('Capitalized acquisition costs',`<p class="small">Enter eligible closing-statement costs. An empty list means there are none.</p><div id="intake-costs">${(d.acquisition_costs||[]).map(costRow).join('')}</div><button class="button small" type="button" data-live="add-intake-cost">Add acquisition cost</button>`)}${!open?'':disabled?'<p class="small">An engineer or admin can set the inputs and start the study.</p>':`<div class="actionbar"><p>${state.appraisal?'Saving starts the study: Basis reads the appraisal and analyzes the photos.':'The appraisal has not finished uploading, so the study cannot start yet. Saving keeps these inputs.'}</p><button type="submit" class="button primary">${state.appraisal?'Save and start the study':'Save study inputs'}</button></div>`}</fieldset></form>`;
 });
 Live.actions['add-intake-cost']=()=>{if(!canEdit(L.study))return;const d=draft(L.study).value;if(d.acquisition_costs.length>=100){toast('Up to 100 acquisition costs are supported.');return}d.acquisition_costs.push({category:'title_insurance_owner',amount:'',description:''});Live.render()};
 Live.actions['remove-intake-cost']=(el,i)=>{if(canEdit(L.study)){draft(L.study).value.acquisition_costs.splice(Number(i),1);Live.render()}};
 Live.afterRender.push(()=>{
  const form=root.querySelector('#study-intake-form');if(!form)return;const s=L.study,d=draft(s).value;
  // The land method's own fields are required with it (the API refuses the method without them),
  // and only while shown: a hidden required field would block the save with nothing to see.
  const LAND={appraisal_site_value:['appraisal_site_value'],land_appraisal:['land_appraisal_value'],flat_percentage:['flat_land_percentage','flat_land_source']};
  const visibility=()=>{form.querySelectorAll('[data-land]').forEach(el=>{el.hidden=el.dataset.land!==d.land_method});form.elements.dwelling_unit_income_share.required=d.property_use==='residential_rental';for(const [method,names] of Object.entries(LAND))for(const name of names)form.elements[name].required=d.land_method===method};
  visibility();
  form.oninput=form.onchange=e=>{const el=e.target;if(el.dataset.cost){const i=Number(el.closest('[data-cost-row]').dataset.costRow);d.acquisition_costs[i][el.dataset.cost]=el.value}else if(el.name){if(el.name==='state'&&el.value!==el.value.toUpperCase())el.value=el.value.toUpperCase();d[el.name]=el.type==='checkbox'?el.checked:el.value}visibility()};
  let busy=false;
  const fail=(error,text)=>{error.textContent=text;error.className='result-warning';error.hidden=false;error.focus()};
  form.onsubmit=async e=>{e.preventDefault();if(busy||!canEdit(s)||!notStarted(s))return;const error=form.querySelector('#intake-errors'),submit=form.querySelector('[type=submit]');error.hidden=true;busy=true;submit.disabled=true;
   try{
    const current=await api.getStudy(s.id);if(JSON.stringify(current.intake)!==draft(s).original)throw new Error('The study inputs changed in another session. Reload this page and review the latest values before saving.');
    const body=I.body(d);await api.setIntake(s.id,body);L.intakeEdit=null;for(const prefix of ['result:','audit:','timeline:'])Live.invalidate(prefix);const fresh=await Live.reloadStudy();
    // Saved. The study starts from here when its appraisal is in; otherwise its page says what is left.
    const next=I.startState(fresh?.id===s.id?fresh:{...current,intake:body});
    if(next.step!=='ready'){toast(next.step==='files'?'Study inputs saved. The study can start once its appraisal is uploaded.':'Study inputs saved.');Live.go('processing',s.id);return}
    try{await Live.startStudy(s.id)}
    catch(err){fail(error,`Your inputs are saved, but the study did not start. ${I.startRefusal(err)||Live.errorText(err)}`);return}
    Live.invalidate('studies');await Live.reloadStudy();toast('Study started. Basis is reading the appraisal and analyzing the photos.');Live.go('processing',s.id);
   }
   catch(err){fail(error,err.errors?.length?err.errors.map(x=>`${(x.loc||[]).filter(x=>x!=='body').join(' · ')}: ${x.detail||x.msg}`).join('\n'):Live.errorText(err))}finally{busy=false;if(submit.isConnected)submit.disabled=false}
  };
 });
})();
