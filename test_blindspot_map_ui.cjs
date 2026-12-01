// Real draft display regression; every non-GET request is blocked.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe'});
 // Exercise the draft state even after the reviewed rows have been published.
 const ids=new Set(['BV1umNJe3EtP','BV1KSxGzfE4w','BV1Hu411u7Yv','BV1eD4y1p7Vu','BV1VdKg6TEfe','BV13pKd64Ewj','BV1nhKbzjECc','BV1a8411J74U']);
 const restaurants=JSON.parse(await fs.readFile('data/restaurants.json','utf8')).map(row=>ids.has(row.sourceVideoId)
   ? {...row,dishes:[]} : row);
 const report=await fs.readFile('data/dish-backfill-report.json','utf8').then(JSON.parse,async error=>{
   if(error.code!=='ENOENT')throw error;
   return (await fetch('http://127.0.0.1:4174/api/dishes/backfill')).json();
 });
 const reviewReport={...report,restaurants:report.restaurants.map(row=>ids.has(row.id)
   ? {...row,reviewState:'pending'} : row)};
 const results=[];
 try {for(const width of [1440,390]){
  const page=await browser.newPage({viewport:{width,height:900}});const errors=[];let blockedWrites=0;
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/api/**',r=>{if(r.request().method()==='GET')return r.continue();blockedWrites++;return r.abort();});
  await page.route('**/api/dishes/backfill',route=>route.fulfill({json:reviewReport}));
  await page.route('**/data/restaurants.json*',route=>route.fulfill({json:restaurants}));
  await page.route(url=>url.origin!=='http://127.0.0.1:4174',route=>route.abort());
  await page.goto('http://127.0.0.1:4174/maintenance.html',{waitUntil:'domcontentloaded'});
  if(width===390)await page.getByRole('button',{name:'展开工具栏'}).click();
  await page.getByRole('button',{name:/^菜品补全与核对/}).click();
  await page.locator('.backfill-row').first().waitFor();
  for(const vid of ids){
   const restaurant=restaurants.find(x=>x.sourceVideoId===vid||x.id==='video-'+vid);assert.ok(restaurant);
   const row=page.locator('.backfill-row').filter({hasText:restaurant.name});assert.equal(await row.count(),1);
   await row.scrollIntoViewIfNeeded();await row.getByRole('button',{name:/核对候选|核对菜品|查看旧候选|^菜品$|^查看菜品$/}).click();
   const form=page.locator('.dish-review-form');await form.waitFor();
   await form.locator('details').evaluateAll(items=>items.forEach(x=>x.open=true));
   const cards=form.locator('.review-dish-row');
   const names=await cards.locator('label:has(> span:text-is("菜名")) input').evaluateAll(xs=>xs.map(x=>x.value));
   if(vid==='BV1umNJe3EtP'){
    for(const name of ['鲜虾和牛肉双拼','厚力排骨汤','玉米马蹄猪肉'])assert.ok(names.includes(name));
    for(const name of ['蒸饺炖汤','蒸饺辣汤','两笼汤','两盅汤'])assert.ok(!names.includes(name));
    const excluded=form.locator('details').filter({has:page.locator('summary',{hasText:/已排除内容/})});
    assert.equal(await excluded.count(),1);assert.match(await excluded.innerText(),/蒸饺炖汤/);assert.match(await excluded.innerText(),/整顿餐食说明/);
   }
   if(vid==='BV1KSxGzfE4w'){
    const conflict=cards.filter({has:page.locator('select option[value="conflict"]:checked')});
    assert.equal(await conflict.count(),1);const text=await conflict.innerText();
    for(const number of ['428','299','299.6'])assert.ok(text.includes(number));
    assert.equal(await conflict.locator('.review-check input[type="checkbox"]').isChecked(),false);
    assert.equal(await conflict.locator('label:has(> span:text-is("价格（元）")) input').count(),0);
   }
   if(vid==='BV1Hu411u7Yv'){
    assert.ok(names.includes('七味春鸡'));assert.ok(!names.includes('茭白鸡油菌'));
    for(const name of ['和牛塔塔脆猪皮','包浆豆腐丸子','和牛小排/淮山/花椒酱'])assert.ok(names.includes(name));
   }
   if(vid==='BV1eD4y1p7Vu'){
    for(const name of ['茴香头','笋','土豆','节瓜花','毛豆腐','萝卜煲仔饭'])assert.ok(names.includes(name));
    assert.ok(!names.includes('喝茶'));assert.ok(!names.includes('素十几个菜'));
   }
   if(vid==='BV1VdKg6TEfe'){
    for(const name of ['冰上海鲜拼盘','炙烤鱿鱼','羊排'])assert.ok(names.includes(name));
    for(const name of ['炎烤鱿鱼','龙虾意面','烤五指山黑猪肋排','鱿鱼铁板章鱼'])assert.ok(!names.includes(name));
   }
   if(vid==='BV13pKd64Ewj'){
    const data=JSON.parse(await fs.readFile('analysis-results/'+vid+'.json','utf8'));
    assert.equal(data.dishCandidates.find(x=>x.name==='黄咖喱蟹').price,150);
    assert.equal(data.dishCandidates.find(x=>x.name==='黑胡椒炒蟹').price,null);
    assert.ok(names.includes('黑胡椒炒蟹'));
   }
   if(vid==='BV1nhKbzjECc'){
    assert.ok(names.includes('一口香扶风臊子面'));assert.ok(!names.includes('口香扶风臊子面'));
    assert.ok(await form.getByText('证据来源：原图文字复读（待核对）',{exact:false}).count());
    assert.ok(!names.includes('腊汁肉火丝'));
    const shown=await cards.count();
    assert.ok(shown>=9);
    assert.ok((await form.innerText()).includes('当前分析草稿：'+shown+' 条'));
    assert.match(await form.innerText(),/本店已补充漏菜审计草稿/);
   }
   if(vid==='BV1a8411J74U'){
    assert.ok(names.includes('花生汤'));
    const data=JSON.parse(await fs.readFile('analysis-results/'+vid+'.json','utf8'));
    const soup=data.dishCandidates.find(x=>x.name==='花生汤');
    assert.equal(soup.image,'');assert.equal(soup.imageSelection.status,'needs-presentation');
    assert.deepEqual(soup.imageCandidates,[]);
   }
   for(const c of await cards.all())assert.equal(await c.locator('.review-check input[type="checkbox"]').isChecked(),false);
   await form.locator('img').evaluateAll(xs=>xs.forEach(x=>x.loading='eager'));
   await page.waitForFunction(()=>[...document.querySelectorAll('.dish-review-form img')].every(x=>x.complete),{},{timeout:30000});
   assert.equal(await form.locator('img').evaluateAll(xs=>xs.filter(x=>!x.naturalWidth).length),0);
   assert.ok(await form.evaluate(x=>x.scrollWidth<=x.clientWidth+2));
   await page.screenshot({path:`work/blindspot-map-${vid}-${width}.png`});
   results.push({width,id:vid,names,brokenImages:0,unselected:true});
   await page.getByRole('button',{name:'返回列表'}).click();
  }
  assert.equal(blockedWrites,0);assert.deepEqual(errors,[]);await page.close();
 }}finally{await browser.close();}
 await fs.writeFile('work/blindspot-map-ui-results-20261028.json',JSON.stringify(results,null,2));
 console.log(JSON.stringify(results.map(x=>({width:x.width,id:x.id,names:x.names.length,brokenImages:0,unselected:true}))));
})().catch(e=>{console.error(e);process.exitCode=1});
