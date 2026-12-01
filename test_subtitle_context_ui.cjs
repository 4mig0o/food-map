const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fixture=new Map(Object.entries({"BV1ax4y1b7ZT": true}));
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
  await page.getByPlaceholder('输入店名或视频标题').fill('车桥头');
  await page.locator('.backfill-row').getByRole('button',{name:/核对候选|核对菜品|^菜品$|^查看菜品$/}).click();
  await page.getByText(/1 条字幕比较词与同时间重复画面文字不符/).waitFor();
  // 车桥头现在没有旧版分析线索了（缓存已按当前规则重算，7 条都进了正常分区）；
  // 炸鸡卷、炸鱼卷因为没有报价，落在默认收起的「待核线索」里。先把默认状态钉住：
  // 菜品候选默认展开、待核线索默认收起，再展开去找炸鸡卷。
  const candidateGroup=page.locator('.dish-review-form details').filter({has:page.locator('summary',{hasText:/^菜品候选/})});
  assert.notEqual(await candidateGroup.getAttribute('open'),null,'菜品候选分区应默认展开');
  const staleGroup=page.locator('.dish-review-form details').filter({has:page.locator('summary',{hasText:/^待核线索/})});
  assert.equal(await staleGroup.getAttribute('open'),null,'待核线索分区应默认收起');
  await staleGroup.locator('summary').click();
  const chicken=page.locator('.review-dish-row').filter({has:page.locator('strong',{hasText:'炸鸡卷'})});
  await chicken.waitFor();
  const chickenTitle=await chicken.locator('strong').innerText();
  // 带字幕比较冲突的菜不能被悄悄升成「菜品候选」，也不能被预选/标成建议采用。
  assert.ok(!chickenTitle.includes('菜品候选'),`炸鸡卷不该被升成菜品候选：${chickenTitle}`);
  assert.match(chickenTitle,/旧版线索|待核线索/,`炸鸡卷应留在线索层：${chickenTitle}`);
  assert.equal(await chicken.locator('input[type=checkbox]').first().isChecked(),false,'带比较冲突的线索不该被预选');
  assert.equal(await chicken.getByText('建议采用',{exact:true}).count(),0,'线索不该被标成建议采用');
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  assert.deepEqual(errors,[]);
  await page.screenshot({path:`work/subtitle-context-${width}.png`});
  console.log(JSON.stringify({width,errors,conflictVisible:true,restoredNotSelected:true,chickenTitle,staleCollapsed:true,candidateOpen:true}));
  await page.close();
 }}finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
