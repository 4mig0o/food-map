const assert=require('node:assert/strict'),fs=require('fs'),vm=require('vm'); const sandbox={module:{exports:{}}};vm.runInNewContext(fs.readFileSync('js/price-review.js','utf8'),sandbox);const P=sandbox.module.exports;
const stores=JSON.parse(fs.readFileSync('data/restaurants.json','utf8'));let report=[];
for(const r of stores.filter(r=>/香港/.test((r.province||'')+(r.city||'')))){const a=JSON.parse(fs.readFileSync(`analysis-results/${r.sourceVideoId}.json`,'utf8'));const before=JSON.stringify(a);const context=P.context(a,r);const rows=a.dishCandidates.map(c=>({name:c.name,variant:c.variant||'',...P.suggest(c,context)}));assert.equal(JSON.stringify(a),before);report.push({id:r.sourceVideoId,name:r.name,rows,counts:{CNY:rows.filter(x=>x.priceStatus==='known'&&x.priceCurrency==='CNY').length,HKD:rows.filter(x=>x.priceStatus==='known'&&x.priceCurrency==='HKD').length,conflict:rows.filter(x=>x.priceStatus==='conflict').length,pending:rows.filter(x=>x.priceStatus==='unknown').length}});}
const oi=report.find(r=>r.id==='BV14J4m1479M');assert.deepEqual(Array.from(oi.rows,x=>x.price),[71.7,126.9,126.9,90.1,248.4]);assert.ok(oi.rows.every(x=>x.priceCurrency==='CNY'&&x.priceEvidence&&Number.isFinite(x.priceTime)));
const ying=report.find(r=>r.id==='BV1HuFmzQEkY');assert.equal(ying.rows.find(r=>r.name==='碧绿虾饺皇').price,96);assert.equal(ying.rows.find(r=>r.name==='豉油鸡').price,360);
assert.ok(report.find(r=>r.id==='BV1mx4y1Z7d5').rows.every(r=>r.priceCurrency==='HKD'&&r.priceStatus==='known'));
assert.ok(report.find(r=>r.id==='BV1sKfuBjEB2').rows.every(r=>r.priceStatus==='unknown'));
assert.equal(P.format({price:110,priceCurrency:'HKD'},true),'HK$110');assert.equal(P.format({price:110},true),'币种待核 110');
assert.equal(P.suggest({priceObservations:[{price:3,currency:'CNY',evidence:'汤3',time:1},{price:4,currency:'CNY',evidence:'汤4',time:2}]},{}).priceStatus,'conflict');
if(process.argv.includes('--report'))fs.writeFileSync('work/hk-price-save-fix-20261031/price-report.json',JSON.stringify(report,null,2));
console.log(JSON.stringify(report.map(r=>({name:r.name,...r.counts}))));

assert.equal(P.suggest({name:'炒饭',sourceTime:10},{hongKong:true,currencyEvidence:[{text:'这顿港币1000',time:20}],rows:[{text:'炒饭88',time:10,source:'ocr'}]}).price,88);
assert.equal(P.suggest({name:'炒饭',sourceTime:10},{hongKong:true,currencyEvidence:[{text:'港币1000'}],rows:[{text:'炒饭88',time:30,source:'ocr'}]}).priceStatus,'unknown');
assert.equal(P.suggest({name:'鱼',priceObservations:[{price:280,currency:'HKD',evidence:'*280',time:1}]},{}).priceStatus,'unknown');
assert.equal(P.format({price:550,priceCurrency:'THB'}),'฿550');
assert.equal(P.format({price:68,priceCurrency:'MOP'}),'MOP$68');
const thai=P.suggest({name:'扇贝',price:550,priceCurrency:'CNY',priceEvidence:'扇贝550泰铢',priceTime:65},{domestic:false});
assert.equal(thai.priceCurrency,'THB');assert.equal(thai.price,550);
const macau=P.context({}, {province:'澳门'});
assert.equal(P.suggest({name:'金钱肚',price:68,priceEvidence:'金钱肚68奥比',priceTime:30},macau).priceCurrency,'MOP');
assert.equal(P.suggest({name:'饮料',price:20,priceEvidence:'饮料20',priceTime:1},{domestic:false}).priceStatus,'unknown');
assert.equal(P.suggest({name:'捞饭',priceConflict:true,priceStatus:'conflict',priceObservations:[{price:299,evidence:'小份299',time:1}]},{}).priceStatus,'conflict');
