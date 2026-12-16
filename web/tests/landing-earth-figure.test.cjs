// The demo page's overhead figure (site/landing/src/earth.js, src/data/earth.json written by
// tools/earth_measure.py from the product's own lidar shell): the dots are the survey's points on
// the picture, the roof dots are inside the drafted outline, the side view's heights are the
// shell's, the steps play in the order the founder asked for, and the card shows no numbers.
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const landing=path.join(__dirname,'../site/landing');
const raw=fs.readFileSync(path.join(landing,'src/data/earth.json'),'utf8');
const data=JSON.parse(raw);
const script=fs.readFileSync(path.join(landing,'src/earth.js'),'utf8');
const entry=fs.readFileSync(path.join(landing,'src/entry.js'),'utf8');
const config=path.join(__dirname,'../../backEnd/basis/config.py');
const {width:W,height:H}=data.photo;
const inside=(p,ring)=>{let c=false;for(let i=0,j=ring.length-1;i<ring.length;j=i++){const [xi,yi]=ring[i],[xj,yj]=ring[j];if((yi>p[1])!==(yj>p[1])&&p[0]<(xj-xi)*(p[1]-yi)/(yj-yi)+xi)c=!c}return c};
const rows=data.dots.rows;

test('the dots are the product\'s shell under today\'s settings, from the public survey',()=>{
 assert.equal(data.engine.shell,'basis.geo.shell.derive_kept');
 assert.deepEqual(data.engine.settings,{outline:'grid',pieces:'one',old_classes:'read',wall_planes:'drop',datum:'nad83',keep:'larger'});
 assert.match(data.engine.points,/^USGS 3DEP lidar /);
 assert.equal(data.engine.datum_shift_m.length,2);
});

test('the settings the figure was drawn with are the product\'s defaults, where this checkout has them',(t)=>{
 const src=fs.existsSync(config)?fs.readFileSync(config,'utf8'):'';
 if(!/geo_shell_keep:/.test(src))return t.skip('this checkout predates the settings');
 const def=(name)=>src.match(new RegExp(`${name}:[^=]*= "([a-z0-9]+)"`))[1];
 const s=data.engine.settings;
 assert.equal(def('geo_lidar_datum'),s.datum);assert.equal(def('geo_lidar_outline'),s.outline);
 assert.equal(def('geo_shell_pieces'),s.pieces);assert.equal(def('geo_shell_old_classes'),s.old_classes);
 assert.equal(def('geo_shell_wall_planes'),s.wall_planes);assert.equal(def('geo_shell_keep'),s.keep);
});

test('a few thousand dots, each on the picture, of four kinds, with a height above the ground',()=>{
 assert.deepEqual(data.dots.fields,['x','y','height_m','kind']);
 assert.deepEqual(data.dots.kinds,['ground','not roof','roof','this roof']);
 assert(rows.length>=1500&&rows.length<=5000,`${rows.length} dots`);
 assert(raw.length<90*1024,`${raw.length} bytes`);
 for(const r of rows){assert.equal(r.length,4);const [x,y,h,k]=r;assert(x>=0&&x<=W&&y>=0&&y<=H&&h>=0&&[0,1,2,3].includes(k),JSON.stringify(r))}
 for(const k of [0,1,2,3])assert(rows.filter(r=>r[3]===k).length>=100,`kind ${k}`);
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
 const [x0,,x1]=data.photo.crop;
 assert(Math.abs(s.metres_per_px-data.photo.pixel_size_m*(x1-x0)/W)<1e-4);
});

test('the record holds the outline against the drawings, and the page claims no accuracy',()=>{
 for(const [k,[d,t,e]] of Object.entries(data.check.roof_outline)){if(k==='columns')continue;assert(Math.abs(d/t-1-e)<1e-3,k)}
 assert(!/\d|%|accura|within/.test(data.note),'the note says no number and no accuracy');
});

test('the steps play in the order asked for: picture, dots, roof dots, outline, side view, picture with the outline',()=>{
 const ids=[...script.matchAll(/\{ id: '([a-z]+)', name: '/g)].map(m=>m[1]);
 assert.deepEqual(ids,['picture','scan','roof','outline','side']);
 const body=script.slice(script.indexOf('async function play('));
 const at=(s)=>{const i=body.indexOf(s);assert(i>=0,s);return i};
 const order=["step('picture')","tween({ arrive: 1 }","step('scan')","tween({ cull: 1 }","trace(outline","tween({ tilt: 1 }","trace(profile","tween({ tilt: 0","tween({ gone: 1"];
 const seen=["step('picture')","step('scan')","step('roof')","step('outline')","step('side')","step('all')"].map(at);
 assert.deepEqual(seen,[...seen].sort((a,b)=>a-b));
 const beats=order.filter(s=>!s.startsWith('step(')).map(at);
 assert.deepEqual(beats,[...beats].sort((a,b)=>a-b));
 // the corner label names the source: Google Earth on the picture, Lidar on the dots
 assert.match(script,/id: 'picture'[^\n]*label: 'Google Earth'/);
 assert.match(script,/id: 'scan'[^\n]*label: 'Lidar'/);
});

test('the card shows no numbers: steps, sentences, labels and description',()=>{
 const strings=[...script.matchAll(/(?:name|say|label): '([^']*)'/g)].map(m=>m[1]);
 assert(strings.length>=15);
 for(const s of strings)assert(!/\d/.test(s),s);
 const aria=script.match(/setAttribute\('aria-label', '([^']*)'\)/)[1];
 assert(!/\d/.test(aria));
});

test('the address is the one the street figure already types, and nothing more',()=>{
 const street=JSON.parse(fs.readFileSync(path.join(landing,'src/data/street.json'),'utf8'));
 assert.equal(data.address,street.address);
});

test('the figure names its picture\'s source, hides without the picture, and loads no viewer or key',()=>{
 assert.equal(data.photo.source,'Google Earth');
 assert.match(script,/Imagery \$\{String\.fromCharCode\(0xa9\)\} Google/);
 assert(!/maps\.googleapis|earth\.google|key=/.test(script));
 assert.match(script,/box\.hidden = true/);
 assert.equal(data.photo.src,'../../assets/earth-house.webp');
 assert(fs.readFileSync(path.join(__dirname,'../../.gitignore'),'utf8').split('\n').includes('web/assets/earth-house.webp'));
 assert(entry.indexOf("import './earth.js'")<entry.indexOf("import './street.js'"),'earth.js runs first, so its preview swap happens before street.js mounts');
});

test('reduced motion shows the finished picture and starts nothing',()=>{
 assert.match(script,/setState\(false\);\n  if \(reduce\.matches \|\| !\('IntersectionObserver' in window\) \|\| !box\.animate\) return;/);
});
