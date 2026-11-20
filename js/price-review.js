/* Price adaptation is read-only: original observations and manual edits stay intact. */
(function (root, factory) { const api=factory(); if(typeof module==='object'&&module.exports)module.exports=api; else root.FoodMapPrices=api; })(typeof globalThis!=='undefined'?globalThis:this, function(){
 const number=v=>v!==null&&v!==''&&v!==undefined&&Number.isFinite(Number(v))&&Number(v)>=0;
 const currencies=new Set(['CNY','HKD','THB','MOP','KRW','OTHER']);
 const symbols={CNY:'¥',HKD:'HK$',THB:'฿',MOP:'MOP$',KRW:'₩',OTHER:'其他币种 '};
 const unique=xs=>[...new Map(xs.map(q=>[JSON.stringify([q.price,q.currency,q.evidence,q.time,q.unit]),q])).values()];
 function context(analysis={},restaurant={}) {
  const rows=[];
  for(const f of analysis.ocr?.items||[])for(const l of f.subtitleLines||[])rows.push({text:l.text,time:f.time,image:f.image,source:'ocr'});
  if(analysis.subtitle?.usableForDishes)for(const c of analysis.subtitle.cues||[])rows.push({text:c.text,time:c.start,source:'bilibili-subtitle'});
  const location=(restaurant.province||'')+(restaurant.city||'');
  return {rows,hongKong:/香港/.test(location),macau:/澳门|澳門/.test(location),
   domestic:!!restaurant.province&&!/香港|澳门|澳門|海外|台湾|臺灣/.test(location),currencyEvidence:[...new Map(rows.filter(r=>/人民币|港币|港元|RMB|HKD|HK\$/i.test(r.text||'')).map(r=>[r.text,r])).values()].slice(0,100)};
 }
 function suggest(item,ctx={}) {
  const raw=[...(item.priceObservations||[])];
  // Only a verbatim compact label near this already identified dish can supply
  // a missing quote. Never scan a menu to create new dishes or infer a unit price.
  if(ctx.hongKong && number(item.sourceTime)) {
   const name=String(item.baseName||item.name||'').replace(/[（(].*?[）)]/g,'');
   for(const r of ctx.rows||[]) {
    if(Math.abs(Number(r.time)-Number(item.sourceTime))>3 || !String(r.text||'').startsWith(name))continue;
    const tail=r.text.slice(name.length).trim();
    const match=tail.match(/^(?:半只|整只|小份|大份|每份|一份)?\s*([0-9]+(?:\.[0-9]+)?)(?:\s*(?:港币|港元|人民币|元|块|[¥￥]))?(?:\s*(?:一只|一个|一份|每份|每只))?$/);
    if(match)raw.push({price:Number(match[1]),currency:'',evidence:r.text,time:r.time,source:r.source});
   }
  }
  if(number(item.price)&&item.priceEvidence)raw.unshift({price:Number(item.price),currency:item.priceCurrency,evidence:item.priceEvidence,time:item.priceTime??item.sourceTime,source:item.priceSource||item.evidenceSource});
  const ce=ctx.currencyEvidence||[],hasCny=ce.some(x=>/人民币|RMB/i.test(x.text)),hasHkd=ce.some(x=>/港币|港元|HKD|HK\$/i.test(x.text));
  const quotes=unique(raw.map(q=>({...q,time:q.time??q.sourceTime,currency:q.currency||''}))).map(q=>{
   let currency=q.currency;
   if(/人民币|RMB|CNY/i.test(q.evidence||''))currency='CNY';
   else if(/港币|港元|HKD|HK\$/i.test(q.evidence||''))currency='HKD';
   else if(/泰铢|泰銖|THB|฿/i.test(q.evidence||''))currency='THB';
   else if(/澳门币|澳門幣|澳门元|澳門元|MOP/i.test(q.evidence||'') || (ctx.macau && /澳币|奧比|奥比/.test(q.evidence||'')))currency='MOP';
   else if(/韩元|韓元|KRW|₩/i.test(q.evidence||''))currency='KRW';
   else if(/[¥￥]/.test(q.evidence||'')&&hasCny)currency='CNY';
   else if(!currencies.has(currency)&&currency!=='RMB'&&hasHkd&&!hasCny&&!/[¥￥]/.test(q.evidence||''))currency='HKD';
   else if((ctx.domestic??!ctx.hongKong)&&!currency&&number(item.price))currency='CNY';
   if(currency==='RMB')currency='CNY';
   return {...q,currency,eligible:number(q.price)&&number(q.time)&&!!q.evidence&&currencies.has(currency)&&!q.verification&&!/错识|错词|待核线索/.test(q.basis||'')};
  });
  for(const q of quotes) {
   const prefix=(q.evidence||'').match(/^([\u4e00-\u9fff]{2,12})[0-9]/)?.[1]||'';
   const base=item.baseName||String(item.name||'').replace(/[（(].*?[）)]/g,'');
   if(/[?？*]/.test(q.evidence||'') || (prefix && !prefix.includes(base) && !base.includes(prefix) && !/[个只条份碗位花]/.test(prefix) && !(q.evidence||'').includes(base))) {
    q.eligible=false; q.verification=q.verification||'amount-or-name-association-unconfirmed';
   }
  }
  let eligible=quotes.filter(q=>q.eligible);
  const half=/半只/.test(item.variant||item.name||'');
  if(half)eligible=eligible.filter(q=>!/整只|^只\d/.test(q.evidence||''));
  if(Number(item.quantity)>1&&/笼|份/.test(item.priceUnit||''))eligible=eligible.filter(q=>!/一个|每个|一只|每只/.test(q.evidence||''));
  const preferred=eligible.filter(q=>q.currency==='CNY');if(preferred.length)eligible=preferred;
  const values=new Set(eligible.map(q=>q.currency+'|'+Number(q.price)));
  const base={priceObservations:quotes.map(({eligible,...q})=>q),priceCurrencyEvidence:ce};
  if(item.priceConflict && item.priceStatus==='conflict')return {...base,price:null,priceStatus:'conflict',priceConflict:true,priceCurrency:'',priceEvidence:'',priceTime:null,priceHint:'已有多个价格或规格，请核对后选择报价'};
  if(!eligible.length)return {...base,price:null,priceStatus:'unknown',priceCurrency:'',priceEvidence:'',priceTime:null,priceBasis:'',priceHint:raw.length?'已有报价线索，金额或币种仍需核对':'尚未找到可靠的单道菜报价'};
  if(values.size>1)return {...base,price:null,priceStatus:'conflict',priceConflict:true,priceCurrency:eligible[0].currency,priceEvidence:'',priceTime:null,priceHint:'同币种同规格有不同报价，请选择正确报价'};
  const q=eligible[0];return {...base,price:Number(q.price),priceStatus:'known',priceConflict:false,priceCurrency:q.currency,priceEvidence:q.evidence,priceTime:Number(q.time),priceBasis:(item.priceBasis==='video-converted'||(q.currency==='CNY'&&(hasHkd||quotes.some(quote=>quote.eligible&&quote.currency!=='CNY'))))?'video-converted':'video-quoted',priceHint:''};
 }
 function format(dish,hongKong=false){if(!number(dish.price))return '';const c=dish.priceCurrency;return (symbols[c] || (!hongKong&&!c?'¥':'币种待核 '))+dish.price;}
 return {context,suggest,format};
});
