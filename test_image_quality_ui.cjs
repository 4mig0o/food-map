const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fixture=new Map(Object.entries({"BV1SoRSBfEX1": true}));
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
  await page.route('**/api/**',route=>route.request().method()==='GET'?route.continue():route.abort());
  await page.route('**/api/dishes/backfill',route=>route.fulfill({json:reviewReport}));
  await page.route('**/data/restaurants.json*',route=>route.fulfill({json:restaurants}));
  await page.route(url=>url.origin!=='http://127.0.0.1:4174',route=>route.abort());
  await page.goto('http://127.0.0.1:4174/maintenance.html',{waitUntil:'domcontentloaded',timeout:60000});
  await page.waitForFunction(()=>document.querySelector('#app')?.__vue_app__ && !document.body.innerText.includes('{{'),{},{timeout:60000});
  if(width===390)await page.getByRole('button',{name:'展开工具栏'}).click();
  await page.getByRole('button',{name:/^菜品补全与核对/}).click();
  await page.locator('.backfill-row').first().waitFor();
  await page.getByPlaceholder('输入店名或视频标题').fill('金盛');
  const store=page.locator('.backfill-row').filter({hasText:'金盛'});await store.waitFor();
  await store.getByRole('button',{name:/核对候选|核对菜品|^菜品$|^查看菜品$/}).click();
  const dish=page.locator('.review-dish-row').filter({has:page.locator('strong',{hasText:'萝卜干煎鸡蛋'})});
  await dish.waitFor();
  assert.match(await dish.locator('img').first().getAttribute('src'),/000136250/);
  assert.equal(await dish.getByText('博主吃过，建议采用',{exact:true}).count(),1);
  assert.equal(await dish.getByText('推荐画面来自当前菜品介绍片段，仍需核对菜名、价格和图片后再确认。').count(),1);
  assert.equal(await dish.locator('input[type=checkbox]').first().isChecked(),false);
  await dish.getByLabel('菜名',{exact:true}).fill('萝卜干煎鸡蛋（人工编辑）');
  await page.getByRole('button',{name:'采用建议结果',exact:true}).click();
  assert.equal(await dish.getByLabel('菜名',{exact:true}).inputValue(),'萝卜干煎鸡蛋（人工编辑）');
  assert.equal(await dish.locator('input[type=checkbox]').first().isChecked(),true);
  await dish.scrollIntoViewIfNeeded();
  await page.waitForFunction(()=>Array.from(document.querySelectorAll('.review-dish-row img')).some(i=>i.src.includes('000136250')&&i.naturalWidth>0));
  const uncertain=page.locator('details').filter({has:page.locator('summary',{hasText:/^归属待确认/})});
  assert.equal(await uncertain.getAttribute('open'),null);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  assert.deepEqual(errors,[]);
  await page.screenshot({path:`work/image-quality-${width}.png`});
  console.log(JSON.stringify({width,errors,episodeImage:true,editPreserved:true,uncertainCollapsed:true}));
  await page.close();
 }}finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
