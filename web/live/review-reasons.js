/* Live mode: an asset's review_reasons (GET /v1/studies/{id}/assets) as sentences.
 *
 * The backend stores the reasons as one "; "-joined string (assets.review_reason) and the
 * API splits it back on "; " (basis.api.routes.outputs), so a model's own text that contains
 * "; " arrives as several items. Codes never contain whitespace; free text always does, so
 * an item with whitespace after a model: item is the rest of that text and is joined back.
 *
 * Every code the backend writes, by where it comes from:
 *   basis.classify.router      citation_unverified, missing_evidence, rule_contested:<label>,
 *                              model:<the model's text, cut at 300 characters>,
 *                              classifier_unavailable, and the residual loop's failures
 *                              (basis.classify.residual): no_answer, tool_cap_exceeded,
 *                              invalid_output, iteration_cap, timeout, budget_exceeded,
 *                              provider_error:<exception class>
 *   basis.domain.validators    validation:<code>, warnings and errors only
 *   basis.domain.cross_validation  cross:<code>, warnings and errors only
 *                              (basis.activities.process_assets)
 *   basis.domain.traced        measure:IMAGE_UNDATED, measure:IMAGE_AFTER_SERVICE,
 *                              measure:ERROR_UNKNOWN, measure:COARSE (a traced measurement)
 *   basis.domain.measure_drafts measure:DRAFT_UNVERIFIED (a row priced on Basis's draft)
 *   basis.domain.site_items,   site:SAME_ITEM_SUGGESTED, site:SAME_ITEM_FOLDED:<group>,
 *   basis.domain.counted_items site:SAME_ITEM_CARRIER:<groups>[ (the photographs count N from
 *                              outside and M from inside)], site:COUNT_SUMMED_OVER_VIEWS,
 *                              site:COUNT_BELOW_OTHER_SIDE, site:ROWS_COUNT_OVER_PROPERTY,
 *                              site:COUNT_NOT_SUBTRACTED, site:COUNT_ROW_APART:<group>,
 *                              site:FOLDED_ROW_DIFFERS:<group> (one item in several photo groups)
 *   basis.activities.process_assets cost:ENGINEER_MATERIAL_NOT_PRICED
 * Info-severity codes are never written; they are listed so a change there still reads well.
 */
(function(scope){
 'use strict';
 const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const words=s=>String(s).replace(/_+/g,' ').trim();
 const sentence=s=>{const w=words(s);return w?w[0].toUpperCase()+w.slice(1):w};
 // The fallback (basis.classify.router._fallback): no usable answer, so the asset is put in
 // the property class's building bucket (no accelerated depreciation) with confidence 0.
 const FALLBACK='The asset was put in the building class, with no accelerated depreciation, until you classify it.';
 const fallback=what=>`The classification model ${what}. ${FALLBACK}`;
 const PLAIN={
  'cost:ENGINEER_MATERIAL_NOT_PRICED':'The material you set on a row of this item is not the one priced: another row carries the item’s quantity, and the item is priced and printed as that row’s material.',
  citation_unverified:'Some of its citations, or all of them, could not be found in the reference documents. Check the classification against the guidance.',
  missing_evidence:'The classification model answered without searching the reference documents, so nothing in them backs its answer.',
  classifier_unavailable:`The classification model was not available. ${FALLBACK}`,
  no_answer:fallback('gave no answer'),
  tool_cap_exceeded:fallback('kept searching past its lookup limit without answering'),
  invalid_output:fallback('did not return a valid answer'),
  iteration_cap:fallback('reached its step limit without answering'),
  timeout:fallback('timed out'),
  budget_exceeded:fallback('stopped at the study’s model budget'),
  'takeoff:upper_bound':'Its quantity is an upper bound (the whole unbuilt lot), not a measurement. Measure or confirm it.',
  // measure: (basis.domain.traced, an engineer's traced measurement)
  'measure:IMAGE_UNDATED':'Its quantity was traced on an image with no capture date. Confirm the image shows the property as placed in service.',
  'measure:IMAGE_AFTER_SERVICE':'Its quantity was traced on an image captured well after the placed-in-service date, which may show work done after the purchase. Check that the item existed then.',
  'measure:ERROR_UNKNOWN':'Its quantity was traced on imagery with no stated pixel size, so how far off it may be is unknown. Confirm it another way or give the pixel size.',
  'measure:COARSE':'Its quantity was traced on an image too coarse for its size: the expected error is above the review threshold. Trace it on sharper imagery or a plan, or confirm it.',
  // basis.domain.measure_drafts (EVAL_REPORT 110): a row priced on Basis's draft, not verified yet
  'measure:DRAFT_UNVERIFIED':'Its quantity was drafted by Basis and nobody has verified it yet. Check it and verify it, or replace it with your own measurement.',
  'structure:building_rcn_review':'It comes from the building cost model, which needs your confirmation: check the quality class, building type and exterior wall under Concealed systems.',
 };
 const CHECKS={
  // validation: (basis.domain.validators)
  LAND_NOT_DEPRECIABLE:'It is classified as land, which is not depreciable.',
  SECTION_MISSING:'No IRS section is recorded.',
  SECTION_UNKNOWN:'The IRS section is neither 1245 nor 1250.',
  SECTION_BUCKET_MISMATCH:'The recovery period does not fit the IRS section: section 1245 takes 5, 7 or 15 years, section 1250 takes 15, 27.5 or 39.',
  RECOVERY_PERIOD_MISMATCH:'The recovery period in years does not match its class.',
  BUILDING_BUCKET_PROPERTY_CLASS:'The building class does not match the property: 27.5 years for residential rental, 39 for nonresidential.',
  STRUCTURAL_AS_PERSONAL:'It looks structural but is classified as section 1245 personal property.',
  PERSONAL_AS_BUILDING:'It looks like personal property but is classified as part of the building.',
  ROOM_CONTEXT:'Items in a mechanical room are often section 1245 equipment.',
  // cross: (basis.domain.cross_validation)
  SECTION_1245_SF_LARGE:'It is section 1245 but measured as more than 100 SF. Section 1245 property is usually equipment or removable finishes, not large areas.',
  COST_NEEDS_QUANTITY:'The cost table prices it by area or length, but the takeoff only counts it, so it has no cost yet. Measure it to price it.',
  COST_ROW_MISSING:'No cost table row matches it, so it has no cost yet.',
  COST_BELOW_RANGE:'Its unit cost is far below the typical range for this component.',
  COST_ABOVE_RANGE:'Its unit cost is far above the typical range for this component.',
  COST_TOTAL_MISMATCH:'Its total cost is not the unit cost times the quantity.',
  COST_MULTIPLIER_DETECTED:'Its unit cost includes a large year or location adjustment.',
  UNIT_BUCKET_MISMATCH:'Its takeoff unit is unusual for its recovery class.',
  '39_YEAR_EA_UNIT':'It is 39-year property counted in each (EA); building components are usually measured in SF or LF.',
 };
 // One item seen in several photo groups (REVIEW_RULES 7.6, 7.7): the group names follow the code.
 const SITE={
  SAME_ITEM_SUGGESTED:()=>'Another row may be the same item, seen in another photo group. Both rows stand as they are until you say whether they are one item.',
  SAME_ITEM_FOLDED:g=>`Basis counted it as the same item as the row in ${g}: it holds no quantity or dollars of its own; that row carries them.`,
  SAME_ITEM_CARRIER:g=>{const m=/^(.*?) \(the photographs count (\d+) from outside and (\d+) from inside\)$/.exec(g);return m?`It carries the item for the whole property: Basis counted the rows in ${m[1]} as the same item. The photographs count ${m[2]} from outside and ${m[3]} from inside.`:`It carries the item for the whole property: Basis counted the rows in ${g} as the same item.`},
  COUNT_SUMMED_OVER_VIEWS:()=>'Its count adds up several photo groups taken from the same side. Views that overlap can show the same windows or doors twice, so it may be high.',
  COUNT_BELOW_OTHER_SIDE:()=>'The count you set is below what the photographs from one side show by themselves.',
  ROWS_COUNT_OVER_PROPERTY:()=>'The rows you decided count more, together, than the property’s count: some may show the same windows or doors from both sides of the wall.',
  COUNT_NOT_SUBTRACTED:()=>'A row of this item holds a quantity that is not a count (an area or a length), so it could not be taken out of the property’s count: those openings may be counted twice.',
  COUNT_ROW_APART:g=>`This row and the row in ${g} share the property’s count: the row you decided stands on its own line with its own count, and the whole-property row holds the rest, taking that row’s openings to be among those it counts.`,
  FOLDED_ROW_DIFFERS:g=>`It reads another class or material than the row in ${g} it is counted on. The item is priced and classed as that row reads it.`,
 };
 const MODEL_MAX=300;// router: f"model:{reason}"[:300]
 // One code -> {code, kind, text}. kind "model" carries the model's own words in text.
 function explain(code){
  const raw=String(code??'').trim(),at=raw.indexOf(':'),prefix=at>0?raw.slice(0,at):'',rest=at>0?raw.slice(at+1):'';
  if(prefix==='model'){
   const own=rest.trim(),cut=raw.length>=MODEL_MAX&&!/[.!?)"'”’]$/.test(own);
   return {code:raw,kind:'model',text:!own||own==='requested review'?'':own+(cut?'…':'')};
  }
  let text;
  if(PLAIN[raw])text=PLAIN[raw];
  else if(prefix==='site'&&SITE[rest.split(':')[0]]){const k=rest.split(':')[0],g=rest.slice(k.length+1);text=SITE[k](g||'another photo group')}
  else if((prefix==='validation'||prefix==='cross')&&CHECKS[rest])text=CHECKS[rest];
  else if(prefix==='rule_contested')text=`Basis classified it by its rule for “${words(rest)}”, but the reference documents do not settle that treatment. Confirm the classification.`;
  else if(prefix==='provider_error')text=fallback(`call failed${rest?` (${rest})`:''}`);
  else text=(prefix==='validation'||prefix==='cross')&&rest?`${prefix==='cross'?'Cost and quantity check':'Classification check'}: ${words(rest).toLowerCase()}.`:sentence(raw.replace(/:/g,': '));
  return {code:raw,kind:'basis',text};
 }
 function explainAll(reasons){
  const out=[];
  for(const r of reasons||[]){
   const item=String(r??'').trim();
   if(!item)continue;
   const last=out[out.length-1];
   if(last?.kind==='model'&&/\s/.test(item)){last.code+='; '+item;Object.assign(last,explain(last.code));continue}
   out.push(explain(item));
  }
  return out;
 }
 const MODEL_ASKED='The classification model asked for review';
 const plain=r=>r.kind==='model'?(r.text?`${MODEL_ASKED}: “${r.text}”`:`${MODEL_ASKED}.`):r.text;
 // For a title attribute: one reason per line.
 const title=reasons=>explainAll(reasons).map(plain).join('\n');
 // <li> items for the asset page; the raw code stays on hover for whoever reads the logs.
 const items=reasons=>explainAll(reasons).map(r=>r.kind==='model'
  ?`<li title="${esc(r.code.length>80?r.code.slice(0,80)+'…':r.code)}">${MODEL_ASKED}${r.text?`, in its words: <q class="live-reason-model">${esc(r.text)}</q>`:'.'}</li>`
  :`<li title="${esc(r.code)}">${esc(r.text)}</li>`).join('');
 const api={explain,explainAll,title,items};
 if(typeof module==='object'&&module.exports)module.exports=api;else scope.BasisReasons=api;
})(typeof globalThis==='object'?globalThis:this);
