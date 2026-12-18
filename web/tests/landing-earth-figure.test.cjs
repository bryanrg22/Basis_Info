// The demo page's overhead figure (site/landing/src/earth.js, src/data/earth.json written by
// tools/earth_measure.py from the product's own lidar shell): the dots are the survey's points on
// the picture, the roof dots are inside the drafted outline, the side view's heights are the
// shell's, the steps play in the order the founder asked for, and every number shown is the engine's.
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const landing=path.join(__dirname,'../site/landing');
const raw=fs.readFileSync(path.join(landing,'src/data/earth.json'),'utf8');
const data=JSON.parse(raw);
const script=fs.readFileSync(path.join(landing,'src/earth.js'),'utf8');
const entry=fs.readFileSync(path.join(landing,'src/entry.js'),'utf8');
const page=fs.readFileSync(path.join(landing,'demo.html'),'utf8');
const config=path.join(__dirname,'../../backEnd/basis/config.py');
const {width:W,height:H}=data.photo;
const inside=(p,ring)=>{let c=false;for(let i=0,j=ring.length-1;i<ring.length;j=i++){const [xi,yi]=ring[i],[xj,yj]=ring[j];if((yi>p[1])!==(yj>p[1])&&p[0]<(xj-xi)*(p[1]-yi)/(yj-yi)+xi)c=!c}return c};
const rows=data.dots.rows;

test('the dots are the product\'s shell under the settings it was drawn with, from the public survey',()=>{
 assert.equal(data.engine.shell,'basis.geo.shell.derive_kept');
 assert.deepEqual(data.engine.settings,{outline:'grid',pieces:'one',old_classes:'read',wall_planes:'drop',datum:'nad83',keep:'larger'});
 assert.match(data.engine.points,/^USGS 3DEP lidar /);
 assert.equal(data.engine.datum_shift_m.length,2);
});

// The figure was drawn on the grid outline, the default until EVAL_REPORT 194 made it squared;
// every other setting it records is still the product's default.
test('the figure records the grid outline, and its other settings are the product\'s defaults, where this checkout has them',(t)=>{
 const src=fs.existsSync(config)?fs.readFileSync(config,'utf8'):'';
 if(!/geo_shell_keep:/.test(src))return t.skip('this checkout predates the settings');
 const def=(name)=>src.match(new RegExp(`${name}:[^=]*= "([a-z0-9]+)"`))[1];
 const s=data.engine.settings;
 assert.equal(def('geo_lidar_datum'),s.datum);assert.equal(s.outline,'grid');assert.equal(def('geo_lidar_outline'),'squared');
 assert.equal(def('geo_shell_pieces'),s.pieces);assert.equal(def('geo_shell_old_classes'),s.old_classes);
 assert.equal(def('geo_shell_wall_planes'),s.wall_planes);assert.equal(def('geo_shell_keep'),s.keep);
});

test('every dot of the survey inside the picture, of four kinds, with a height above the ground',()=>{
 assert.deepEqual(data.dots.fields,['x','y','height_m','kind']);
 assert.deepEqual(data.dots.kinds,['ground','not roof','roof','this roof']);
 assert.equal(rows.length,data.engine.points_in_picture,'no dot is thinned out');
 assert(rows.length>=5000,`${rows.length} dots`);
 assert(raw.length<300*1024,`${raw.length} bytes`);
 for(const r of rows){assert.equal(r.length,4);const [x,y,h,k]=r;assert(x>=0&&x<=W&&y>=0&&y<=H&&h>=0&&[0,1,2,3].includes(k),JSON.stringify(r))}
 // ground, other things and this roof always; other roofs only where a neighbour's roof is in the picture
 for(const k of [0,1,3])assert(rows.filter(r=>r[3]===k).length>=100,`kind ${k}`);
});

test('this roof\'s dots are inside the drafted roof outline, and no other roof\'s are',()=>{
 for(const r of rows.filter(r=>r[3]===3))assert(inside(r,data.roof),`${r} outside the outline`);
 const others=rows.filter(r=>r[3]===2),strays=others.filter(r=>inside(r,data.roof));
 assert(strays.length<=0.02*others.length,`${strays.length} other-roof dots inside the outline`);
 // a roof stands up: this roof's dots are well above the ground, the ground's are on it
 const med=(a)=>a.sort((p,q)=>p-q)[a.length>>1];
 assert(med(rows.filter(r=>r[3]===3).map(r=>r[2]))>3);
 assert(med(rows.filter(r=>r[3]===0).map(r=>r[2]))<0.5);
});

test('the outlines sit on the picture, the walls inside the roof, the pin on the house',()=>{
 for(const ring of [data.roof,data.walls]){assert(ring.length>=4);for(const [x,y] of ring)assert(x>8&&x<W-8&&y>8&&y<H-8)}
 for(const p of data.walls)assert(inside(p,data.roof),`wall corner ${p} outside the roof`);
 assert(inside(data.pin,data.walls));
});

test('the side view is the shell\'s heights, in order, across the house',()=>{
 const s=data.side;
 assert(s.ridge_m>s.eave_m&&s.eave_m>2,`eave ${s.eave_m}, ridge ${s.ridge_m}`);
 assert(s.roof_x[0]<s.walls_x[0]&&s.walls_x[0]<s.ridge_x&&s.ridge_x<s.walls_x[1]&&s.walls_x[1]<s.roof_x[1]);
 // the picture's ground width, in the units the side view's heights are scaled by
 assert(Math.abs(s.metres_per_px*W/data.photo.ground_m[0]-1)<0.01);
});

test('the record holds the outline\'s size, and the page claims no accuracy',()=>{
 const o=data.check.roof_outline;
 assert(o.plan_area_m2>0&&o.long_side_m>=o.short_side_m&&o.short_side_m>0);
 // the outline's own area, from the record's rings (turned, but a turn keeps area): within 2 %
 const area=(r)=>Math.abs(r.reduce((a,[x,y],i)=>{const [u,w]=r[(i+1)%r.length];return a+x*w-u*y},0))/2*data.side.metres_per_px**2;
 assert(Math.abs(area(data.roof)/o.plan_area_m2-1)<0.02,`${area(data.roof)} vs ${o.plan_area_m2}`);
 assert(!/\d|%|accura|within/.test(data.note),'the note says no number and no accuracy');
});

test('the steps play in the order asked for: picture, dots, roof dots, outline, side view, picture with the outline',()=>{
 const ids=[...script.matchAll(/\{ id: '([a-z]+)', name: '/g)].map(m=>m[1]);
 assert.deepEqual(ids,['picture','scan','roof','outline','side']);
 const body=script.slice(script.indexOf('async function play('));
 const at=(s)=>{const i=body.indexOf(s);assert(i>=0,s);return i};
 const order=["step('picture')","step('scan')","tween({ arrive: 1 }","tween({ cull: 1 }","trace(outline","trace(walls","tween({ tilt: 1 }","trace(profile","tween({ tilt: 0","tween({ gone: 1"];
 const seen=["step('picture')","step('scan')","step('roof')","step('outline')","step('side')","step('all')"].map(at);
 assert.deepEqual(seen,[...seen].sort((a,b)=>a-b));
 const beats=order.filter(s=>!s.startsWith('step(')).map(at);
 // (the dots arrive after the scan step is named)
 assert(at("step('scan')")<at("tween({ arrive: 1 }"));
 assert.deepEqual(beats,[...beats].sort((a,b)=>a-b));
 // the corner label names the source: the aerial photo on the picture, Lidar on the dots
 assert.match(script,/id: 'picture'[^\n]*label: 'Aerial photo'/);
 assert.match(script,/id: 'scan'[^\n]*label: 'Lidar'/);
});

test('the card shows no numbers: steps, sentences, labels and description',()=>{
 const strings=[...script.matchAll(/(?:name|say|label): '([^']*)'/g)].map(m=>m[1]);
 assert(strings.length>=15);
 for(const s of strings)assert(!/\d/.test(s),s);
 const aria=script.match(/setAttribute\('aria-label', '([^']*)'\)/)[1];
 assert(!/\d/.test(aria));
});

test('the house is a private home: the card names its county, never its street, number or place',()=>{
 assert.equal(data.address,'A house in Fairfax County, VA');
 assert(!/\d/.test(data.address));
 // nothing in the record locates the house: no longitude or latitude, only picture pixels
 const rec=JSON.stringify({...data,dots:null});
 assert(!/"(lon|lat|lonlat|longitude|latitude|[a-z_]*_lonlat)"/.test(rec),'no coordinate field in the record');
 assert(!/-?\d{2,3}\.\d{5,}/.test(rec),'no coordinate-like number in the record');
});

test('the figure credits the public photo and survey, hides without the photo, and loads no viewer or key',()=>{
 assert.equal(data.photo.source,'Aerial photo');
 assert.match(data.photo.credit,/Fairfax County, Virginia/);
 assert.equal(data.photo.credit_short,'Fairfax County');
 assert.match(script,/`Photo: \$\{d\.photo\.credit_short\} \$\{String\.fromCharCode\(0xb7\)\} Lidar: USGS`/);
 assert(!/google|maps\.googleapis|key=/i.test(script.replace(/^\/\/.*$/gm,'')),'no Google picture or viewer in the code');
 assert.match(script,/box\.hidden = true/);
 assert.equal(data.photo.src,'../../assets/aerial-house.webp');
 assert(fs.readFileSync(path.join(__dirname,'../../.gitignore'),'utf8').split('\n').includes('web/assets/aerial-house.webp'));
 assert(entry.indexOf("import './earth.js'")<entry.indexOf("import './street.js'"),'earth.js runs first, so its preview swap happens before street.js mounts');
});

test('the card is empty until the address is typed, on the first play and on every loop',()=>{
 const body=script.slice(script.indexOf('async function play('),script.indexOf('function settle('));
 // the loop branch empties the card; the typing and the photo's arrival are outside any branch
 const loop=body.indexOf('if (!first) {'),empty=body.indexOf('setState(true);',loop),typing=body.indexOf("addr.classList.add('is-typing')"),photo=body.indexOf("box.classList.remove('is-hold')");
 assert(loop>=0&&loop<empty&&empty<typing&&typing<photo);
 // the typing runs on every play: it stands at the top level of the sequence, under no condition
 assert.match(body,/\n      addr\.classList\.add\('is-typing'\);\n      for \(let i = 1; i <= d\.address\.length/);
 assert.match(body,/\n      box\.classList\.remove\('is-hold'\);\n/);
 // the empty card hides the photo in the stylesheet; the script only overrides it while the scan is on its side
 assert.match(script,/photo\.style\.opacity = credit\.style\.opacity = v\.side \? String\(1 - 0\.92 \* v\.side\) : '';/);
 assert.match(fs.readFileSync(path.join(landing,'src/entry.css'),'utf8'),/\.msr\.is-hold \.msr-photo,[^{]*\{opacity:0\}/);
});

test('the dots are drawn in the engine pictures\' colours: grey ground, red to yellow by height, then roof orange and the rest grey',()=>{
 assert.match(script,/if \(kind === GROUND \|\| h < 1\) return 'rgb\(95,95,100\)';/);
 assert.match(script,/Math\.round\(200 \+ 55 \* t\)\},\$\{Math\.round\(60 \+ 180 \* t\)\},\$\{Math\.round\(40 \+ 20 \* t\)\}/);
 assert.match(script,/ROOF_COLOUR = 'rgb\(255,150,40\)', OTHER_COLOUR = 'rgb\(45,45,52\)'/);
});

test('the numbers on the card are the engine\'s: the readings and the side view\'s heights come from the record, none is written by hand',()=>{
 const r=data.readings;
 assert.deepEqual(Object.keys(r),['roof_surface_m2','gutters_m','wall_height_m','wall_perimeter_m','siding_m2']);
 for(const v of Object.values(r))assert(typeof v==='number'&&v>0);
 assert.equal(r.wall_height_m,data.side.eave_m,'the wall height shown is the side view\'s wall top');
 // a wall face is the perimeter times the wall height (EVAL_REPORT 152)
 assert(Math.abs(r.siding_m2/(r.wall_perimeter_m*r.wall_height_m)-1)<0.02);
 // the script reads every reading and height from the record, and converts with the standard factors
 for(const k of Object.keys(r))assert(script.includes(`r.${k}`),k);
 assert.match(script,/feet\(side\.ridge_m\)/);assert.match(script,/feet\(side\.eave_m\)/);
 assert.match(script,/const FT = 3\.28084, SQFT = 10\.7639;/);
 // shown only at the end (and the heights only in the side view)
 const body=script.slice(script.indexOf('async function play('));
 assert(body.indexOf("read.classList.add('is-on')")>body.indexOf("tween({ gone: 1"));
 assert(body.indexOf("heights.classList.add('is-on')")>body.indexOf("trace(profile"));
 assert(body.indexOf("heights.classList.remove('is-on')")<body.indexOf("tween({ tilt: 0"));
});

test('each wall side of 3 m or more is labelled with its own length, inside the walls',()=>{
 const m=data.side.metres_per_px, w=data.walls;
 const lens=w.map((p,i)=>{const q=w[(i+1)%w.length];return Math.hypot(q[0]-p[0],q[1]-p[1])*m}).filter(l=>l>=3);
 assert.equal(data.sides.length,lens.length,'one label per side of 3 m or more');
 for(const [x,y,len] of data.sides){
  assert(lens.some(l=>Math.abs(l-len)<0.02),`${len} m is not a wall side`);
  assert(inside([x,y],data.walls),`label for ${len} m is outside the walls`);
 }
 // shown with the outline and at the end, never in the side view
 const body=script.slice(script.indexOf('async function play('));
 assert(body.indexOf("sides.classList.add('is-on')")>body.indexOf('trace(walls'));
 assert(body.indexOf("sides.classList.remove('is-on')")<body.indexOf('tween({ tilt: 1 }'));
 assert.match(script,/`\$\{Math\.round\(m \* FT\)\} ft`/);
});

test('no dot of this roof is drawn above the ridge, and the record says how many were left off',()=>{
 assert(Number.isInteger(data.engine.hidden_above_ridge)&&data.engine.hidden_above_ridge>=0);
 for(const r of rows.filter(r=>r[3]===3))assert(r[2]<=data.side.ridge_m+0.3+0.05,`${r} above the ridge`);
});

test('the demo page shows this card by default, described in words for screen readers',()=>{
 assert.match(page,/<div class="msr" data-earth role="img" aria-label="[^"]*laser scan[^"]*each wall&#8217;s length[^"]*measurements basis drafted\."><\/div>/);
 assert(!/data-street/.test(page),'the porch card is only reached with ?figure=street');
 assert(entry.indexOf("import './earth.js'")<entry.indexOf("import './street.js'"),'earth.js must load first so the swap runs before either mounts');
});

test('the bar shows the basis mark beside the word',()=>{
 assert.match(script,/assets\/basis-mark\.png/);
 assert.match(script,/brand\.append\(logo, el\('span', 'wm', 'basis'\)\)/);
 assert(fs.existsSync(path.join(__dirname,'../assets/basis-mark.png')));
});

test('reduced motion shows the finished picture and starts nothing',()=>{
 assert.match(script,/setState\(false\);\n  if \(reduce\.matches \|\| !\('IntersectionObserver' in window\) \|\| !box\.animate\) return;/);
});
