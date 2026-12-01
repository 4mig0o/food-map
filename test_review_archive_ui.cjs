const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const BASE='http://127.0.0.1:4174/';
// 轮询等 Vue 挂载完成：失败时把真实状态打出来，别只留一句超时。
async function waitForMount(page,errors,net){
 for(let i=0;i<60;i++){
  const state=await page.evaluate(()=>({mounted:!!document.querySelector('#app')?.__vue_app__,raw:(document.body.innerText||'').includes('{{'),vue:typeof window.Vue,scripts:document.querySelectorAll('script[src]').length,ready:document.readyState,cloak:!!document.querySelector('#app')?.hasAttribute('v-cloak')}));
  if(state.mounted&&!state.raw)return;
  if(i===59)throw new Error('Vue 未就绪：'+JSON.stringify(state)+' 报错：'+JSON.stringify(errors)+' 网络：'+JSON.stringify(net.slice(0,12)));
  await page.waitForTimeout(500);
 }
}
(async()=>{
 // 清单按“待核对 / 已核对店铺”分成两栏，两栏加起来才是全部店铺；
 // 期望值从接口现取，避免店铺数量变动后测试写死。
 const api=await (await fetch(BASE+'api/dishes/backfill')).json();
 const rows=api.restaurants||[];
 const completed=rows.filter(r=>r.reviewState==='completed').length;
 const pending=rows.length-completed;
 const browser=await chromium.launch({headless:true,executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe'});
 try{for(const width of [1440,390]){
 const page=await browser.newPage({viewport:{width,height:900}});const errors=[];const net=[];
 page.on('pageerror',e=>errors.push(e.message));
 page.on('console',m=>{if(m.type()==='error')net.push('console: '+m.text().slice(0,120));});
 page.on('requestfailed',r=>net.push('failed '+r.url()+' '+(r.failure()?.errorText||'')));
 page.on('response',r=>{if(/app\.js|vue\.js/.test(r.url()))net.push(r.status()+' '+r.url());});
 await page.route('**/api/restaurants/*/review-state',r=>r.fulfill({status:200,contentType:'application/json',body:'{}'}));
 await page.goto(BASE+"maintenance.html",{waitUntil:'domcontentloaded',timeout:60000});
 // 窄屏工具栏默认收起；先等 Vue 挂载完成，再按真实状态决定要不要展开，
 // 不要假设初始一定是收起（否则偶发取不到按钮）。
 if(width===390){
  await waitForMount(page,errors,net);
  const toggle=page.locator('.toolbar .icon-button').first();
  await toggle.waitFor({state:'visible',timeout:30000});
  if(await toggle.getAttribute('aria-label')==='展开工具栏')await toggle.click();
 }
 await page.getByRole('button',{name:/^菜品补全与核对/}).click();
 await page.locator('.backfill-row').first().waitFor();

 // 1) 默认停在待核对分栏，统计行给出剩余数量
 assert.equal(await page.locator('.backfill-row').count(),pending);
 const labels=await page.locator('.backfill-switch button').allInnerTexts();
 assert.ok(labels[0].replace(/\s/g,'')===`待核对（${pending}）`,`待核对分栏标题应为 ${pending}：${labels[0]}`);
 assert.ok(labels[1].replace(/\s/g,'')===`已核对店铺（${completed}）`,`已核对分栏标题应为 ${completed}：${labels[1]}`);
 const tally=(await page.locator('.backfill-tally').innerText()).replace(/\s/g,'');
 assert.ok(tally.includes(`还剩${pending}家未核对`),`统计行应写还剩多少家：${tally}`);
 assert.ok(tally.includes(`共${rows.length}家`),`统计行应写总数：${tally}`);
 // 已核对的店不再混在待核对列表里
 assert.equal(await page.locator('.backfill-row').filter({hasText:'阿波牛肉店'}).count(),0);

 // 2) 已核对分栏：只列已核对店铺，带完成信息和“恢复核对”
 await page.locator('.backfill-switch button').nth(1).click();
 await page.waitForTimeout(350);
 assert.equal(await page.locator('.backfill-row').count(),completed);
 assert.equal(await page.locator('.backfill-row').filter({hasText:'阿波牛肉店'}).count(),1);
 assert.equal(await page.locator('.backfill-row .done-mark').count(),completed);
 assert.equal(await page.locator('.backfill-row-actions button').filter({hasText:'恢复核对'}).count(),completed);
 assert.equal(await page.locator('.backfill-row-actions button').filter({hasText:'完成全部核对'}).count(),0);

 // 3) 恢复核对后出现撤销入口
 await page.locator('.backfill-row').first().locator('.backfill-row-actions button').filter({hasText:'恢复核对'}).click();
 await page.getByRole('button',{name:'撤销上次归档操作'}).waitFor();
 assert.deepEqual(errors,[]);
 await page.screenshot({path:`work/review-archive-${width}.png`});
 console.log(JSON.stringify({width,total:rows.length,pending,completed,errors}));await page.close();
 }}finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
