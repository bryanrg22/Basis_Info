/* Room order and room titles for the review pages. Pure: nothing here changes a room.
 *
 * Order. The API lists a revision's rooms A to Z by name, which mixes the floors. No standard
 * sets an order for rooms (EVAL_REPORT 198.1), so the pages follow the engineer's own: a room
 * sits where its first photo sits in file-name order, the order the photos were numbered or
 * shot in. Numbers in a name compare as numbers, so `9_Shed` comes before `10_Rear`.
 *
 * Title. A room's name is its file name without the floor words, so "Basement Bed 2" and
 * "2nd Floor Bed 2" are both named "Bed 2". The title puts the floor back in front. Floor 0
 * (and below) is below ground: file names say "Basement" for it (backEnd/basis/vision/rooms.py
 * `name_hint`) and the photo model answers 0 or a negative number (vision/schemas.py).
 */
(function(scope){
 'use strict';
 const DIGITS='0123456789';
 // A name as runs of digits and runs of everything else: "21_1st Floor" -> [21,"_",1,"st floor"].
 function runs(name){
  const out=[];let run='',numeric=null;
  for(const ch of String(name??'').toLowerCase()){
   const digit=DIGITS.includes(ch);
   if(numeric!==null&&digit!==numeric){out.push(numeric?Number(run):run);run=''}
   run+=ch;numeric=digit;
  }
  if(run)out.push(numeric?Number(run):run);
  return out;
 }
 /* File names in the order a person reads a numbered list. */
 function compareNames(a,b){
  const x=runs(a),y=runs(b);
  for(let i=0;i<Math.min(x.length,y.length);i++){
   const p=x[i],q=y[i];
   if(p===q)continue;
   if(typeof p!==typeof q)return typeof p==='number'?-1:1; // a number sorts before text
   return p<q?-1:1;
  }
  if(x.length!==y.length)return x.length-y.length;
  const s=String(a??''),t=String(b??'');return s<t?-1:s>t?1:0;
 }
 function firstPhoto(room){
  let first=null;
  for(const p of room?.photos||[])if(first===null||compareNames(p.filename,first)<0)first=p.filename;
  return first;
 }
 /* The rooms in the order of their first photo. `basis` is the same rooms as the revision was
  * loaded, when the list given is a draft being edited: a card then keeps its place while
  * photos are dragged about. A room with no photo of its own (just created) goes last, in the
  * order given. */
 function sort(rooms,basis){
  const loaded=new Map((basis||[]).map(r=>[r.id,r]));
  const keyed=rooms.map((room,index)=>({room,index,first:firstPhoto(loaded.get(room.id))??firstPhoto(room)}));
  keyed.sort((a,b)=>{
   if((a.first===null)!==(b.first===null))return a.first===null?1:-1;
   if(a.first!==null){const c=compareNames(a.first,b.first);if(c)return c}
   return a.index-b.index;
  });
  return keyed.map(k=>k.room);
 }
 function ordinal(n){
  const tens=n%100,ones=n%10;
  return n+(tens>=11&&tens<=13?'th':ones===1?'st':ones===2?'nd':ones===3?'rd':'th');
 }
 const wholeNumber=text=>{
  const body=text.startsWith('-')?text.slice(1):text;
  return body.length>0&&[...body].every(ch=>DIGITS.includes(ch));
 };
 /* What a floor is called: "Basement", "1st floor", "2nd floor"; text an engineer typed
  * ("Attic") is shown as typed; no floor is ''. */
 function floorLabel(floor){
  const text=String(floor??'').trim();
  if(!text)return '';
  if(!wholeNumber(text))return text;
  const n=Number(text);
  if(n===0)return 'Basement';
  if(n<0)return 'Below ground, level '+(-n);
  return ordinal(n)+' floor';
 }
 /* The room's name with its floor in front, unless the name already says the floor. */
 function title(room){
  const name=String(room?.name??''),label=floorLabel(room?.floor);
  if(!label||name.toLowerCase().includes(label.toLowerCase()))return name;
  return label+' · '+name;
 }
 const api={compareNames,firstPhoto,sort,floorLabel,title};
 if(typeof module==='object'&&module.exports)module.exports=api;else scope.BasisRoomOrder=api;
})(typeof globalThis==='object'?globalThis:this);
