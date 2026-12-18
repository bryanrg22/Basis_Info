/* Room order and titles (web/room-order.js, EVAL_REPORT 198). */
const {test}=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const R=require('../room-order.js');
const photo=name=>({document_id:name,filename:name});
const room=(id,files=[],extra={})=>({id,name:id,room_type:'other',floor:null,photos:files.map(photo),...extra});
const ids=rooms=>rooms.map(r=>r.id);

test('file names compare as a person reads a numbered list',()=>{
 const sorted=names=>[...names].sort(R.compareNames);
 assert.deepEqual(sorted(['10_Rear.JPG','9_Shed.JPG','1_Front.JPG','21_Kitchen.JPG','2_Side.JPG']),['1_Front.JPG','2_Side.JPG','9_Shed.JPG','10_Rear.JPG','21_Kitchen.JPG']);
 assert.deepEqual(sorted(['IMG_0010.JPG','IMG_0009.JPG','IMG_0100.JPG']),['IMG_0009.JPG','IMG_0010.JPG','IMG_0100.JPG']);
 // "photo 2" before "photo 10" inside one room's name, and case does not split a room's photos
 assert.deepEqual(sorted(['21_Kitchen photo 10.JPG','21_Kitchen photo 2.JPG']),['21_Kitchen photo 2.JPG','21_Kitchen photo 10.JPG']);
 assert.ok(R.compareNames('05_property front.jpg','06_Property Left.JPG')<0);
 assert.ok(R.compareNames('img_2.jpg','IMG_10.jpg')<0);assert.deepEqual(sorted(['b_2.jpg','A_3.jpg','a_1.jpg']),['a_1.jpg','A_3.jpg','b_2.jpg']);
 // a number sorts before text, a shorter name before the one it starts
 assert.ok(R.compareNames('7.jpg','front.jpg')<0);assert.ok(R.compareNames('front.jpg','7.jpg')>0);
 assert.ok(R.compareNames('Kitchen','Kitchen 2')<0);
 // the same name is equal; names equal but for case or leading zeros still have one fixed order
 assert.equal(R.compareNames('a1.jpg','a1.jpg'),0);
 assert.equal(Math.sign(R.compareNames('01_a.jpg','1_a.jpg')),-Math.sign(R.compareNames('1_a.jpg','01_a.jpg')));assert.notEqual(R.compareNames('01_a.jpg','1_a.jpg'),0);
 assert.equal(Math.sign(R.compareNames('A.jpg','a.jpg')),-Math.sign(R.compareNames('a.jpg','A.jpg')));assert.notEqual(R.compareNames('A.jpg','a.jpg'),0);
 // nothing is a name too
 assert.equal(R.compareNames(null,undefined),0);assert.ok(R.compareNames('','a')<0);
});

test('the first photo of a room is its lowest file name, whatever order the photos arrive in',()=>{
 assert.equal(R.firstPhoto(room('k',['22_Kitchen photo 2.JPG','21_Kitchen photo 1.JPG'])),'21_Kitchen photo 1.JPG');
 assert.equal(R.firstPhoto(room('empty')),null);assert.equal(R.firstPhoto(null),null);assert.equal(R.firstPhoto({}),null);
});

// The shape of the study the defect was seen on: the API lists rooms A to Z, and the names
// drop the floor, so the basement and second-floor rooms mix.
const AZ=()=>[
 room('AC Condenser',['09_AC Condenser.JPG'],{room_type:'exterior'}),
 room('Bath b',['45_Basement Bath.JPG'],{name:'Bath',floor:'0'}),
 room('Bath 1',['17_1st Floor Bath.JPG'],{name:'Bath',floor:'1'}),
 room('Bed 2 b',['47_Basement Bed 2.JPG'],{name:'Bed 2',floor:'0'}),
 room('Bed 2 2',['29_2nd Floor Bed 2 .JPG'],{name:'Bed 2',floor:'2'}),
 room('Bed 2 Bath',['28_2nd Floor Bed 2 Bath.JPG'],{floor:'2'}),
 room('Bed 3 b',['48_Basement Bed 3.JPG'],{name:'Bed 3',floor:'0'}),
 room('Kitchen',['22_1st Floor Kitchen photo 2.JPG','21_1st Floor Kitchen photo 1.JPG'],{floor:'1'}),
 room('Mechanicals',['50_Mechanicals.JPG','49_Mechanicals.JPG'],{room_type:'mechanical'}),
 room('Property Front',['04_Property Front.JPG','05_Property Front.JPG'],{room_type:'exterior'}),
 room('Stairs to Garage',['51_Basement Stairs to Garage.JPG'],{floor:'0'}),
];
test('rooms follow the engineer\'s photo order: outside, first floor, second floor, basement',()=>{
 const input=AZ(),before=JSON.stringify(input),sorted=R.sort(input);
 assert.deepEqual(ids(sorted),['Property Front','AC Condenser','Bath 1','Kitchen','Bed 2 Bath','Bed 2 2','Bath b','Bed 2 b','Bed 3 b','Mechanicals','Stairs to Garage']);
 // a room with no floor in its name stays where the engineer shot it, between the basement rooms
 assert.deepEqual(ids(sorted).slice(-3),['Bed 3 b','Mechanicals','Stairs to Garage']);
 // the list given is not changed, and every room is still there once
 assert.equal(JSON.stringify(input),before);assert.notEqual(sorted,input);assert.deepEqual(ids(sorted).sort(),ids(input).sort());
 // the same answer from any starting order
 assert.deepEqual(ids(R.sort([...AZ()].reverse())),ids(sorted));
});

test('a room being edited keeps its place: the order is the loaded revision\'s, new empty rooms go last',()=>{
 const loaded=AZ(),draft=JSON.parse(JSON.stringify(loaded));
 // the engineer drags the kitchen's first photo and the front photo into the basement bath
 const bath=draft.find(r=>r.id==='Bath b'),kitchen=draft.find(r=>r.id==='Kitchen'),front=draft.find(r=>r.id==='Property Front');
 bath.photos.push(kitchen.photos.pop(),front.photos.shift());
 draft.push(room('New A'),room('New B'));
 const placed=ids(R.sort(draft,loaded));
 assert.deepEqual(placed.slice(0,-2),ids(R.sort(loaded)));assert.deepEqual(placed.slice(-2),['New A','New B']);
 // without the loaded revision the moved photo would pull the bath to the top: that is what `basis` prevents
 assert.equal(ids(R.sort(draft))[0],'Bath b');
 // a room created in the draft and given a photo sorts by that photo
 const made=room('Made',['30_2nd Floor Bed 2 Seating Area.JPG']);
 assert.deepEqual(ids(R.sort([...loaded,made],loaded)).slice(5,8),['Bed 2 2','Made','Bath b']);
 // a room emptied in the draft still sits where the loaded revision had it
 const emptied=JSON.parse(JSON.stringify(loaded));emptied.find(r=>r.id==='Kitchen').photos=[];
 assert.deepEqual(ids(R.sort(emptied,loaded)),ids(R.sort(loaded)));
});

test('rooms with nothing to order by keep the order given, and equal first photos do not swap',()=>{
 assert.deepEqual(ids(R.sort([room('z'),room('a'),room('m')])),['z','a','m']);
 assert.deepEqual(ids(R.sort([room('second',['IMG_1.jpg']),room('first',['IMG_1.jpg'])])),['second','first']);
 assert.deepEqual(R.sort([]),[]);assert.deepEqual(ids(R.sort([room('only',['x.jpg'])])),['only']);
 assert.deepEqual(ids(R.sort([room('empty'),room('b',['2.jpg']),room('a',['1.jpg'])])),['a','b','empty']);
});

test('a floor is named the way a person says it',()=>{
 for(const [floor,label] of [[null,''],[undefined,''],['',''],['  ',''],[0,'Basement'],['0','Basement'],[' 0 ','Basement'],[1,'1st floor'],['1','1st floor'],[2,'2nd floor'],[3,'3rd floor'],[4,'4th floor'],
  [10,'10th floor'],[11,'11th floor'],[12,'12th floor'],[13,'13th floor'],[21,'21st floor'],[22,'22nd floor'],[23,'23rd floor'],[101,'101st floor'],[111,'111th floor'],[112,'112th floor'],
  [-1,'Below ground, level 1'],['-2','Below ground, level 2'],['Attic','Attic'],['Basement','Basement'],['2nd Floor','2nd Floor'],['1.5','1.5'],['-','-'],['1-2','1-2'],['Mezzanine ','Mezzanine']])
  assert.equal(R.floorLabel(floor),label,`floor ${JSON.stringify(floor)}`);
});

test('a title puts the floor in front of the name, once',()=>{
 assert.equal(R.title({name:'Bed 2',floor:'0'}),'Basement · Bed 2');
 assert.equal(R.title({name:'Bed 2',floor:2}),'2nd floor · Bed 2');
 assert.notEqual(R.title({name:'Bed 2',floor:'0'}),R.title({name:'Bed 2',floor:'2'}));
 assert.equal(R.title({name:'Shed',floor:null}),'Shed');assert.equal(R.title({name:'Shed'}),'Shed');
 // a name that already says its floor is not given it twice, whatever the case
 assert.equal(R.title({name:'Basement Bed 2',floor:0}),'Basement Bed 2');
 assert.equal(R.title({name:'2nd Floor Bath',floor:'2'}),'2nd Floor Bath');
 assert.equal(R.title({name:'Basement',floor:'0'}),'Basement');
 assert.equal(R.title({name:'Attic storage',floor:'Attic'}),'Attic storage');
 // ... but a different floor in the name does not hide the room's own
 assert.equal(R.title({name:'Access from 1st Floor',floor:'0'}),'Basement · Access from 1st Floor');
 assert.equal(R.title({name:'',floor:1}),'1st floor · ');assert.equal(R.title(null),'');
});

test('in a browser the helper is the global the pages read, loaded before them',()=>{
 const sandbox={};vm.createContext(sandbox);
 vm.runInContext(fs.readFileSync(path.join(__dirname,'../room-order.js'),'utf8'),sandbox);
 assert.deepEqual(Object.keys(sandbox.BasisRoomOrder).sort(),['compareNames','firstPhoto','floorLabel','sort','title']);
 const html=fs.readFileSync(path.join(__dirname,'../index.html'),'utf8'),at=name=>html.indexOf(`<script src="${name}`);
 assert.ok(at('room-order.js')>0);
 assert.ok(at('room-order.js')<at('live/live-review.js'));assert.ok(at('room-order.js')<at('live/room-placement.js'));
 for(const page of ['live/live-review.js','live/room-placement.js'])assert.match(fs.readFileSync(path.join(__dirname,'..',page),'utf8'),/BasisRoomOrder/);
});
