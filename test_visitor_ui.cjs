// Read-only visitor regression. FOOD_MAP_TEST_DATA may point at a clean snapshot.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {chromium} = require('playwright');
const root=process.env.FOOD_MAP_TEST_DATA || __dirname;
const stores=JSON.parse(execFileSync('python',['-c',
  'import json,pathlib,sys,server; print(json.dumps(server.visitor_stores(pathlib.Path(sys.argv[1]))))',root],
  {cwd:__dirname,maxBuffer:32*1024*1024}).toString());
const base='http://127.0.0.1:4174';
const chrome=process.env.FOOD_MAP_BROWSER || (process.platform==='win32'?'C:/Program Files/Google/Chrome/Application/chrome.exe':undefined);
async function run() {
  const browser=await chromium.launch({executablePath:chrome});
  try {
    for(const width of [1440,768,390]) {
      const page=await browser.newPage({viewport:{width,height:width===390?844:900}});
      const errors=[],api=[];let fail=true, data=stores, responseGate;
      page.on('pageerror',e=>errors.push(e.message));
      await page.route('**/*',async route=>{
        const u=new URL(route.request().url());
        if(u.origin!==base) return route.abort();
        if(u.pathname.startsWith('/api/')) {
          api.push(route.request().method()+' '+u.pathname);
          if(responseGate) await responseGate;
          return route.fulfill({status:fail?503:200,json:{stores:data}});
        }
        const file=u.pathname==='/'?'index.html':decodeURIComponent(u.pathname.slice(1));
        try {await route.fulfill({path:path.join(/^(assets|analysis-work)\//.test(file)?root:__dirname,file)});}
        catch {await route.fulfill({status:404,body:''});}
      });
      await page.goto(base+'/?q='+encodeURIComponent('爱文生'),{waitUntil:'domcontentloaded'});
      await page.getByRole('button',{name:'免责声明'}).click();
      await page.locator('#notice:popover-open').waitFor();
      await page.getByRole('button',{name:'关闭说明'}).click();
      await page.locator('#notice').waitFor({state:'hidden'});
      assert.equal(await page.locator('#find').inputValue(),'爱文生');
      await page.getByText('重新加载').waitFor();fail=false;
      let release;
      responseGate=new Promise(resolve=>{release=resolve;});
      await page.getByText('重新加载').click();
      await page.locator('#find').fill('牛杂面');
      release();responseGate=null;
      await page.locator('.results button').filter({hasText:'阿波牛肉'}).waitFor();
      assert.equal(await page.locator('#find').inputValue(),'牛杂面');
      assert.equal(new URL(page.url()).searchParams.get('q'),'牛杂面');
      await page.locator('#find').fill('');
      await page.getByText('找到 '+stores.length+' 家店铺').waitFor();
      if(width===1440) {
        const measurements=await page.evaluate(async ()=>{
          let redraws=0;
          const clear=L.LayerGroup.prototype.clearLayers;
          L.LayerGroup.prototype.clearLayers=function(){redraws++;return clear.apply(this,arguments);};
          const samples=[];
          try {
            for(const term of ['牛杂面','','爱文生','','牛杂面']) {
              const started=performance.now(), input=document.querySelector('#find');
              input.value=term;input.dispatchEvent(new Event('input',{bubbles:true}));
              await Vue.nextTick();
              const resultsMs=performance.now()-started;
              await new Promise(requestAnimationFrame);
              samples.push({resultsMs:Math.round(resultsMs),nextFrameMs:Math.round(performance.now()-started)});
            }
          } finally {L.LayerGroup.prototype.clearLayers=clear;}
          return {samples,redraws};
        });
        console.log('Search results, next frame (ms) and marker rebuilds:',measurements);
        assert.equal(measurements.redraws,5);
        await page.locator('#find').fill('');
      }
      const panel=page.locator('aside'), cards=page.locator('.results button'), search=page.locator('#find');
      assert.equal(await page.locator('.store-pin').evaluateAll(nodes=>nodes.reduce((n,e)=>n+Number(e.dataset.count),0)),
        stores.filter(r=>Number.isFinite(r.latitude)&&Number.isFinite(r.longitude)&&Math.abs(r.latitude)<=90&&Math.abs(r.longitude)<=180).length);
      const covers=page.locator('.results img');
      await page.waitForFunction(()=>document.querySelector('.results img[src]')?.complete);
      const distantCover=covers.last();
      assert.equal(await distantCover.getAttribute('src'),null);
      await distantCover.scrollIntoViewIfNeeded();
      await page.waitForFunction(()=>Array.from(document.querySelectorAll('.results img')).at(-1)?.getAttribute('src'));
      await page.getByText('显示更多店铺').click();
      const card=cards.nth(42), id=await card.getAttribute('id');
      await card.scrollIntoViewIfNeeded();
      const y=await panel.evaluate(e=>e.scrollTop);
      await card.click();await page.locator('.details').waitFor();
      await page.getByText('返回结果',{exact:false}).click();
      await card.waitFor();
      assert.equal(await page.evaluate(()=>document.activeElement.id),id);
      assert.ok(Math.abs(y-await panel.evaluate(e=>e.scrollTop))<=2);
      await card.click();await page.goBack();await card.waitFor();
      assert.equal(await cards.count(),80);
      await search.fill('牛杂面');await page.locator('.hit').first().waitFor();
      assert.equal(await search.evaluate(e=>document.activeElement===e),true);
      await cards.filter({hasText:'阿波牛肉'}).click();
      const thumb=page.locator('.dish-thumb').first(), dialog=page.getByRole('dialog');
      await thumb.scrollIntoViewIfNeeded();
      const scrollBefore=await panel.evaluate(el=>el.scrollTop);
      await thumb.click();await dialog.waitFor();
      const large=dialog.locator('img');
      await large.evaluate(img=>img.decode());
      assert.equal(await large.getAttribute('src'),await thumb.locator('img').getAttribute('src'));
      assert.ok(await large.evaluate(img=>img.clientWidth>76));
      if(width===390) await dialog.getByRole('button',{name:'关闭'}).click();
      else await page.keyboard.press('Escape');
      await dialog.waitFor({state:'hidden'});
      assert.ok(await thumb.evaluate(el=>el===document.activeElement));
      assert.ok(Math.abs(scrollBefore-await panel.evaluate(el=>el.scrollTop))<=2);
      const share=page.url();
      const storeId=new URL(share).searchParams.get('store');
      const canonical=new URL('https://4mig0o.github.io/food-map/');
      canonical.searchParams.set('store',storeId);
      let snapshotRequests=0;
      await page.route('https://4mig0o.github.io/food-map/stores.json',route=>{
        snapshotRequests++;
        return route.fulfill({status:snapshotRequests===1?503:200,json:{stores:[{id:storeId}]}});
      });
      const send=page.getByRole('button',{name:'分享这家店',exact:true});
      await send.click();
      await page.getByText('暂时无法确认公网链接').waitFor();
      assert.ok(!(await page.getByLabel('分享文本').inputValue()).includes('http'));
      await page.evaluate(()=>{
        Object.defineProperty(navigator,'share',{configurable:true,value:async payload=>{window.shared=payload;}});
      });
      await send.click();
      await page.waitForFunction(()=>!!window.shared);
      const payload=await page.evaluate(()=>window.shared);
      assert.equal(payload.url,canonical.href);
      assert.equal(payload.title,await page.locator('.details h2').innerText());
      assert.ok(payload.text.includes(stores.find(r=>r.id===storeId).address));
      await page.evaluate(()=>{
        navigator.__defineGetter__('share',()=>async()=>{throw new DOMException('Cancelled','AbortError');});
      });
      await send.click();
      assert.equal(await page.getByLabel('分享文本').count(),0);
      await page.evaluate(()=>{
        Object.defineProperty(navigator,'share',{configurable:true,value:undefined});
        Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async text=>{window.copied=text;}}});
      });
      await send.click();
      await page.getByText('已复制店名、地址和链接').waitFor();
      assert.equal(await page.evaluate(()=>window.copied),payload.text+'\n'+payload.url);
      await page.evaluate(()=>{navigator.clipboard.writeText=async()=>{throw Error('Denied');};});
      await send.click();
      assert.equal(await page.getByLabel('分享文本').inputValue(),payload.text+'\n'+payload.url);
      assert.equal(snapshotRequests,2);
      assert.equal(page.url(),share);
      await page.reload();await page.locator('h2').filter({hasText:'阿波牛肉'}).waitFor();
      assert.equal(page.url(),share);await page.locator('.back').click();await search.waitFor();
      await search.fill('爱文生');await cards.first().click();
      await send.click();await page.getByText('这家店尚未发布到公网').waitFor();
      assert.match(await page.locator('.dish').filter({hasText:'乳鸽'}).innerText(),/HK\$/);
      await page.locator('.back').click();await search.fill('享悦中餐厅');await cards.first().click();
      await page.getByText('定位到建筑，请按店名确认入口').waitFor();
      assert.match(await page.getByText('按地址搜店').getAttribute('href'),/maps\/search/);
      await page.locator('.back').click();await search.fill('任意不存在门店000');
      await page.locator('.empty').waitFor();await page.locator('.summary button').click();
      if(width===390) await page.locator('.filter-toggle').click();
      const province=page.getByLabel('地区',{exact:true}), city=page.getByLabel('城市',{exact:true});
      await province.selectOption({label:'北京'});
      assert.equal(await city.locator('option').filter({hasText:/^北京市?$/}).count(),1);
      assert.equal(await province.locator('option').filter({hasText:/^北京市?$/}).count(),1);
      await province.selectOption({label:'福建'});await city.selectOption({label:'泉州'});
      if(width===390) await page.getByText('应用筛选').click();
      await page.waitForFunction(()=>location.search.includes('city='));
      if(process.env.FOOD_MAP_SCREENSHOTS) {
        await fs.mkdir(process.env.FOOD_MAP_SCREENSHOTS,{recursive:true});
        await page.screenshot({path:path.join(process.env.FOOD_MAP_SCREENSHOTS,'visitor-'+width+'.png')});
      }
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      const sample=stores.find(r=>r.name.includes('阿波牛肉'));
      data=[sample,{...sample,id:'same-point',name:'同点分店'}, {...sample,id:'no-point',latitude:null}];
      await page.goto(base+'/?store=obsolete');await page.getByText('找到 3 家店铺').waitFor();
      assert.equal(new URL(page.url()).searchParams.get('store'),null);
      await page.getByText('这家店的分享链接已失效，可以搜索其他店铺').waitFor();
      if(width===390) await page.locator('.view-toggle').click();
      const cluster=page.locator('.cluster').first();
      await cluster.locator('.cover-front img').evaluate(img=>img.decode());
      await cluster.click();
      assert.equal(await page.locator('.choice:visible').count(),2);
      await page.locator('.choice').filter({hasText:'同点分店'}).click();
      await page.locator('h2').filter({hasText:'同点分店'}).waitFor();
      if(width===390) {
        data=[sample];await page.goto(base+'/?view=map');await page.locator('.single-pin').click();
        await page.getByRole('button',{name:'查看店铺',exact:true}).click();await page.locator('.details').waitFor();
      }
      assert.deepEqual(errors,[]);assert.deepEqual([...new Set(api)],['GET /api/visitor/stores']);
      console.log(width+'px passed, '+stores.length+' stores');await page.close();
    }
  } finally {await browser.close();}
}
run().catch(e=>{console.error(e);process.exitCode=1;});
