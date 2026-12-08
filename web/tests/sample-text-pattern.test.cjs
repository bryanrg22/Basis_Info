// The sample API checks one-line text with the pattern the API publishes (FRONTEND_BACKLOG 31,
// EVAL_REPORT 125): copied from docs/api/openapi.json, its characters listed by code point, so the
// sample accepts and refuses exactly what the API does (it used \s, which in JavaScript refuses a
// text of only U+FEFF that the API accepts).
const {test}=require('node:test');const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const ROOT=path.join(__dirname,'..','..'),A=require('../live/sample-api.js');
const published=()=>{const found=new Set();const walk=o=>{if(Array.isArray(o))o.forEach(walk);else if(o&&typeof o==='object'){if(typeof o.pattern==='string'&&o.pattern.startsWith('^[^\\x00-\\x1f\\x7f-\\x9f]*[^\\x00-\\x20')&&!o.pattern.includes('/'))found.add(o.pattern);Object.values(o).forEach(walk)}};walk(JSON.parse(fs.readFileSync(path.join(ROOT,'docs/api/openapi.json'),'utf8')));return [...found]};
test('the sample’s one-line check is the published pattern, character for character',()=>{
 const p=published();assert.equal(p.length,1,'one one-line pattern in the document');
 const src=fs.readFileSync(path.join(__dirname,'../live/sample-api.js'),'utf8'),line=src.split('\n').find(l=>l.includes('const TEXT='));
 assert.ok(line.includes('/'+p[0]+'/.test(v)'),line);assert.doesNotMatch(line,/\\s/);
 assert.ok([...line].every(c=>c.charCodeAt(0)<128),'written as escapes, not as the characters');
});
test('through the signer route: what the API accepts and refuses',async()=>{
 const put=async name=>{const s=A.create({state:'assets',now:()=>Date.parse('2026-11-23T20:00:00Z'),fetchAsset:()=>Buffer.from('')});return (await s.call('PUT','/v1/me/signer',{body:{name,credentials:'PE',license_number:null,license_state:null}})).status};
 assert.equal(await put(String.fromCodePoint(0xfeff)),200,'U+FEFF alone is accepted, as by the API');
 assert.equal(await put('Alex Morgan'),200);
 for(const bad of [String.fromCodePoint(0xa0),String.fromCodePoint(0x3000),' ','A'+String.fromCodePoint(0x0a)+'B',String.fromCodePoint(0x85)+'x'+String.fromCodePoint(0x85)])assert.equal(await put(bad),422,JSON.stringify(bad));
});
