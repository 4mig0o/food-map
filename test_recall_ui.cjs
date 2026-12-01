const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fixture=new Map(Object.entries({"BV1JW4y1T7cu": true, "BV1szfSYiEkP": false}));
// Exercise the candidate panel before these stores enter the review archive.
const restaurants=require('./data/restaurants.json').map(row=>fixture.has(row.sourceVideoId)
  ? {...row,dishes:[]} : row);
(async()=>{
 const reportPath='./data/dish-backfill-report.json';
 const report=require('node:fs').existsSync(reportPath) ? require(reportPath)
   : await (await fetch('http://127.0.0.1:4174/api/dishes/backfill')).json();
 const reviewReport={...report,restaurants:report.restaurants.map(row=>fixture.has(row.id)
   ? {...row,reviewState:'pending',analysisValid:fixture.get(row.id)} : row)};
 const browser=await chromium.launch({headless:true,executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe'});
 try{for(const width of [1440,390]){
  const page=await browser.newPage({viewport:{width,height:900}});const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/api/**',r=>r.request().method()==='GET'?r.continue():r.abort());
  await page.route('**/api/dishes/backfill',route=>route.fulfill({json:reviewReport}));
  await page.route('**/data/restaurants.json*',route=>route.fulfill({json:restaurants}));
  await page.route(url=>url.origin!=='http://127.0.0.1:4174',route=>route.abort());
  await page.goto('http://127.0.0.1:4174/maintenance.html',{waitUntil:'domcontentloaded',timeout:60000});
  await page.waitForFunction(()=>document.querySelector('#app')?.__vue_app__ && !document.body.innerText.includes('{{'),{},{timeout:60000});
  if(width===390)await page.getByRole('button',{name:'展开工具栏'}).click();
  await page.getByRole('button',{name:/^菜品补全与核对/}).click();
  await page.locator('.backfill-row').first().waitFor();
  await page.getByText(/已按你的要求暂停扩批/).waitFor();
  assert.equal(await page.getByRole('button',{name:'分析下一批（最多 3 家）'}).isDisabled(),true);
  await page.getByPlaceholder('输入店名或视频标题').fill('云和');
  await page.locator('.backfill-row').getByRole('button',{name:/核对候选|核对菜品|^菜品$|^查看菜品$/}).click();
  const row=page.locator('.review-dish-row').filter({has:page.locator('strong',{hasText:'菜品候选 · 四喜烤麸'})});
  await row.waitFor();assert.equal(await row.locator('input[type=checkbox]').first().isChecked(),false);
  const price=row.getByLabel(/^价格（/);assert.equal(await price.inputValue(),'28');
  const time=row.locator('label').filter({hasText:/证据时间（秒）|视频时间（秒）/}).locator('input');const oldTime=await time.inputValue();
  const name=row.locator('label').filter({hasText:'菜名'}).locator('input');await name.fill('四喜烤麸（人工编辑测试）');
  const imageButton=row.locator('.review-image-options button').first();if(await imageButton.count())await imageButton.click();
  assert.equal(await name.inputValue(),'四喜烤麸（人工编辑测试）');assert.equal(await time.inputValue(),oldTime);
  const uncertain=page.locator('details').filter({has:page.locator('summary',{hasText:/^归属待确认/})});
  assert.equal(await uncertain.getAttribute('open'),null);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  assert.deepEqual(errors,[]);await page.screenshot({path:`work/recall-ui-${width}.png`});
  await page.getByRole('button',{name:'返回列表',exact:true}).click();
  await page.getByPlaceholder('输入店名或视频标题').fill('Soffitto');
  await page.locator('.backfill-row').getByRole('button',{name:/^查看旧候选$|^菜品$|^查看菜品$/}).click();
  const stale=page.locator('details').filter({has:page.locator('summary',{hasText:/^旧版分析线索（[1-9]/})});
  await stale.waitFor();assert.equal(await stale.getAttribute('open'),null);await stale.locator('summary').click();
  assert.equal(await stale.locator('.review-dish-row input[type=checkbox]').first().isChecked(),false);
  assert.equal(await stale.getByText('建议采用',{exact:true}).count(),0);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));assert.deepEqual(errors,[]);
  console.log(JSON.stringify({width,errors,pauseVisible:true,restoredPrice:28,selected:false,editProtected:true}));await page.close();
 }}finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
