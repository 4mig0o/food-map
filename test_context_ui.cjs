const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
(async () => {
  const base = process.env.FOOD_MAP_TEST_URL || 'http://127.0.0.1:4174';
  const report = await fs.readFile(path.join(__dirname, 'data', 'dish-backfill-report.json'), 'utf8')
    .then(JSON.parse)
    .catch(async error => {
      if (error.code !== 'ENOENT') throw error;
      const response = await fetch(base + '/api/dishes/backfill', { signal: AbortSignal.timeout(120000) });
      assert.ok(response.ok, '读取核对列表失败');
      return response.json();
    });
  const contextRow = report.restaurants.find(row => row.id === 'BV1hP4y1e7Hh');
  assert.ok(contextRow);
  // Exercise context classification in the current review layout. Old-version
  // results use a different section even when their original context is present.
  contextRow.analysisValid = true;
  const browser = await chromium.launch({executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe',headless:true});
  try {
    for (const width of [1440,390]) {
      const page = await browser.newPage({viewport:{width,height:900}});
      const errors=[];
      page.on('pageerror',e=>errors.push(e.message));
      await page.route('**/*', route => {
        const request = route.request();
        const url = new URL(request.url());
        return request.method() === 'GET' && url.origin === new URL(base).origin && !url.pathname.startsWith('/assets/images/covers/')
          ? route.continue()
          : route.abort();
      });
      await page.route('**/api/bilibili/auth-status', route => route.fulfill({ json: { loginState: 'not-configured' } }));
      await page.route('**/api/dishes/backfill', route => route.fulfill({ json: report }));
      await page.route('**/api/analysis/*/diagnostics', route => route.fulfill({ json: {} }));
      await page.goto(base + "/maintenance.html", {waitUntil:'domcontentloaded'});
      if(width===390) await page.getByRole('button',{name:'展开工具栏'}).click();
      await page.getByRole('button',{name:/^菜品补全与核对/}).click();
      await page.locator('.backfill-row').first().waitFor();
      const row=page.locator('.backfill-row').filter({hasText:contextRow.name});
      // 已核对完成的店现在单独收在「已核对店铺」分栏里，按需切过去。
      if(await row.count()===0){
        await page.locator('.backfill-switch button').nth(1).click();
        await page.waitForTimeout(350);
      }
      await row.getByRole('button',{name:/核对候选|核对菜品|查看旧候选|^菜品$|^查看菜品$/}).click();
      const form=page.locator('.dish-review-form');
      await form.waitFor();
      const details=form.locator('details').filter({has:page.locator('summary',{hasText:/^归属待确认/})});
      assert.equal(await details.getAttribute('open'),null);
      await details.locator('summary').click();
      for(const box of await details.locator('.review-check input').all()) assert.equal(await box.isChecked(),false);
      const checkbox=details.locator('.review-check input:not([disabled])').first();
      if(await checkbox.count()) {await checkbox.check(); assert.equal(await checkbox.isChecked(),true);}
      assert.ok(await form.locator('details summary').filter({hasText:/^已排除内容/}).count());
      assert.equal(await form.evaluate(e=>e.scrollWidth>e.clientWidth+2),false);
      await page.screenshot({path:`work/context-ui-${width}.png`,fullPage:false});
      assert.deepEqual(errors,[]);
      console.log(JSON.stringify({width,folded:true,unselected:true,noOverflow:true,errors}));
      await page.close();
    }
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
