// The demo page's street figure (site/landing/src/street.js, src/data/street.json written by
// tools/street_measure.py): what the page draws is the record's own arithmetic, the lines sit
// inside the picture, and the page's words for it match the record.
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const landing=path.join(__dirname,'../site/landing');
const data=JSON.parse(fs.readFileSync(path.join(landing,'src/data/street.json'),'utf8'));
const page=fs.readFileSync(path.join(landing,'demo.html'),'utf8');
const script=fs.readFileSync(path.join(landing,'src/street.js'),'utf8');
const PRIME=String.fromCharCode(0x2032),DPRIME=String.fromCharCode(0x2033);
const feetInches=n=>`${Math.floor(n/12)}${PRIME} ${n%12}${DPRIME}`;

test('each dimension is its pixels times the scale, and reads in feet and inches',()=>{
 assert.equal(data.lines.length,3);
 for(const l of data.lines){
  const px=Math.hypot(l.to[0]-l.from[0],l.to[1]-l.from[1]);
  assert(Math.abs(px*data.scale.in_per_px-l.inches)<=0.5+1e-9,`${l.id}: ${px} px at ${data.scale.in_per_px} in/px is not ${l.inches} in`);
  assert.equal(l.text,feetInches(l.inches),l.id);
 }
});

test('the scale is the brick course over the median period, carried to the framing capture',()=>{
 const s=data.scale,sorted=[...s.periods_px].sort((a,b)=>a-b),mid=(sorted[sorted.length/2-1]+sorted[sorted.length/2])/2;
 assert(Math.abs(s.course_in/mid-s.close_in_per_px)<1e-4);
 assert(Math.abs(s.close_in_per_px/s.framing_over_close-s.in_per_px)<1e-4);
});

test('the note claims no more than the check found',()=>{
 const worst=Math.max(...['front','bay'].map(k=>Math.abs(data.check.readings[k].difference)));
 const claimed=Number(data.note.match(/within (\d+) %/)[1]);
 assert(worst*100<=claimed,`the widths are ${(worst*100).toFixed(2)} % off, the note says within ${claimed} %`);
 for(const k of ['front','bay'])assert(Math.abs(data.check.readings[k].picture_in/data.check.readings[k].survey_in-1-data.check.readings[k].difference)<1e-3);
});

test('every line, tick and label anchor sits inside the picture',()=>{
 const {width:w,height:h}=data.photo;
 for(const l of data.lines)for(const [x,y] of [l.from,l.to,...l.reach.flat()])assert(x>=8&&x<=w-8&&y>=8&&y<=h-8,`${l.id}: ${x}, ${y} outside ${w} x ${h}`);
});

test('the figure is reached at demo.html?figure=street, and loads no viewer or key',()=>{
 // the demo page carries the overhead card; ?figure=street swaps it for this one before either mounts
 const earth=fs.readFileSync(path.join(landing,'src/earth.js'),'utf8');
 assert.match(page,/class="msr" data-earth role="img"/);
 assert.match(earth,/get\('figure'\) === 'street'/);
 assert.match(earth,/setAttribute\('data-street', ''\)/);
 assert(!/maps\.googleapis|key=/.test(page+script));
 assert.match(script,/box\.hidden = true/);// no picture, no figure
 assert.equal(data.photo.src,'../../assets/street-house.webp');
 assert(fs.readFileSync(path.join(__dirname,'../../.gitignore'),'utf8').split('\n').includes('web/assets/street-house.webp'));
});
