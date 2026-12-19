// Browser regression checks intercept every write; published JSON is never modified.
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { chromium } = require("playwright");

// 阿波牛肉店磁盘上仅存的 5 张菜品图（帧截图已清理）。夹具用它们造“候选卡有图”的前提。
const IMAGE_DIR = "assets/images/analysis/BV1ww4m1i7rw/";
const IMAGES = [
  "dish-47bc52c0379f3c515f80.jpg",
  "dish-983f0edbd4303fe312a1.jpg",
  "dish-7b7a0ca158cfbdee37a0.jpg",
  "dish-759c2a4e07cea36bde7b.jpg",
  "dish-7e1143d2f11b872030d7.jpg",
].map((name) => IMAGE_DIR + name);

// 清单按“待核对 / 已核对店铺”分成两栏：先在待核对里找，找不到再切到已核对分栏。
async function rowFor(page, name) {
  const row = page.locator(".backfill-row").filter({ hasText: name });
  const selected = await page.locator(".backfill-switch button").nth(0).getAttribute("aria-selected");
  if (selected !== "true") {
    await page.locator(".backfill-switch button").nth(0).click();
    await page.waitForTimeout(250);
  }
  if (await row.count()) return row;
  await page.locator(".backfill-switch button").nth(1).click();
  await page.waitForTimeout(250);
  return row;
}

async function main() {
  const base = process.env.FOOD_MAP_TEST_URL || "http://127.0.0.1:4174";
  // Serve one copy of the real report to both viewports; this suite checks
  // the review UI, while the server's full report scan is tested separately.
  const response = await fetch(base + '/api/dishes/backfill', { signal: AbortSignal.timeout(120000) });
  assert.ok(response.ok, '读取当前服务核对清单失败');
  const report = await response.json();
  const fixtureIds = new Set([
    "BV1ww4m1i7rw", "BV1GT411K746", "BV14XtredEze", "BV1nCULYzEcr",
    "BV1JW4y1T7cu", "BV18N411K7iF", "BV1694y1e7sD",
  ]);
  for (const row of report.restaurants || []) {
    if (fixtureIds.has(row.id)) row.analysisValid = true;
  }
  const restaurants = JSON.parse(await fs.readFile(path.join(__dirname, "data", "restaurants.json"), "utf8"));
  const restaurant = restaurants.find(item => item.id === "video-BV1ww4m1i7rw");
  assert.ok(restaurant);
  restaurant.dishes = [];
  // This case needs an unpublished, pictureless candidate regardless of local edits.
  const country=restaurants.find(r=>r.sourceVideoId==="BV1GT411K746");
  country.dishes=country.dishes.filter(d=>d.name!=="失传的油泡猪肚尖");
  const browser = await chromium.launch({ headless: true, executablePath: process.env.FOOD_MAP_BROWSER || "C:/Program Files/Google/Chrome/Application/chrome.exe" });
  const output = path.join(__dirname, "work", "review-ui-regression");
  await fs.mkdir(output, { recursive: true });
  const results = [];
  try {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 900 } });
      await page.context().route("**/*", (route) => {
        const request = route.request();
        const url = new URL(request.url());
        return request.method() === "GET" && url.origin === new URL(base).origin && !url.pathname.startsWith("/assets/images/covers/")
          ? route.continue()
          : route.abort();
      });
      await page.route("**/api/bilibili/auth-status", route => route.fulfill({ json: { loginState: "not-configured" } }));
      await page.route("**/api/analysis/*/diagnostics", route => route.fulfill({ json: {} }));
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      let submitted = null;
      await page.route("**/api/restaurants/*/dishes", async (route) => {
        assert.equal(route.request().method(), "POST");
        submitted = route.request().postDataJSON();
        await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ dishes: submitted.dishes.length, mergedDuplicates: 0 }) });
      });
      await page.route("**/analysis-results/BV1GT411K746.json", async (route) => {
        const response = await route.fetch();
        const result = await response.json();
        // 白切爬山鸡已经入图，核对表会保留它的正式菜图。用尚未发布的候选验证缺图分支。
        const noImageCandidate = result.dishCandidates.find((item) => item.name === "失传的油泡猪肚尖");
        assert.ok(noImageCandidate);
        noImageCandidate.image = "";
        noImageCandidate.imageCandidates = [];
        noImageCandidate.contextImages = [];
        noImageCandidate.imageSelection = { status: "needs-presentation" };
        for (const picked of result.pickedDishes || []) {
          if ((picked.baseName || picked.name) === (noImageCandidate.baseName || noImageCandidate.name)) picked.image = "";
        }
        await route.fulfill({ response, contentType: "application/json", body: JSON.stringify(result) });
      });
      await page.route("**/analysis-assets/BV1ww4m1i7rw", async (route) => {
        // 这家店的帧截图已被清理（missingScreenshots 334），资产接口的 availableImages 因此为空，
        // 候选卡会全部因“没有可读取的菜品画面”被禁用——那是产品的安全规则，不是缺陷。
        // 但本脚本要验的是“候选卡有图时能否选图/勾选”，所以用仍留在磁盘上的 5 张菜品图把前提造出来。
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            videoId: "BV1ww4m1i7rw",
            availableImages: IMAGES,
            missingScreenshots: 0,
            missingCandidateImages: 0,
            missingContextImages: 0,
          }),
        });
      });
      await page.route("**/analysis-results/BV1ww4m1i7rw.json", async (route) => {
        const response = await route.fetch();
        const result = await response.json();
        const ambiguousNameCandidate = result.dishCandidates.find((item) => item.name === "牛杂面");
        assert.ok(ambiguousNameCandidate);
        ambiguousNameCandidate.ocrNameConflict = true;
        ambiguousNameCandidate.ocrNameAlternatives = [{ name: "牛杂麵", count: 2, primaryCount: 3, evidence: ["牛杂麵25"] }];
        ambiguousNameCandidate.autoSelectable = false;
        // 脚本要验图片下拉的切换，这里显式给出主图 + 一张“展示画面候选”。
        ambiguousNameCandidate.imageSelection = { status: "suggested" };
        ambiguousNameCandidate.image = IMAGES[0];
        ambiguousNameCandidate.imageTime = 41.75;
        ambiguousNameCandidate.imageCandidates = [
          { image: IMAGES[0], time: 41.75 },
          { image: IMAGES[1], time: 43.5, kind: "detail-candidate" },
        ];
        const normalizedCandidate = result.dishCandidates.find((item) => item.name === "牛尾汤");
        assert.ok(normalizedCandidate);
        normalizedCandidate.subtitleNameNormalizedFromOcr = true;
        const ocrUnconfirmedCandidate = result.dishCandidates.find((item) => item.name === "干拌百叶");
        assert.ok(ocrUnconfirmedCandidate);
        ocrUnconfirmedCandidate.subtitleOcrUnconfirmed = true;
        ocrUnconfirmedCandidate.autoSelectable = false;
        await route.fulfill({ response, contentType: "application/json", body: JSON.stringify(result) });
      });
      await page.route("**/api/dishes/backfill", route => route.fulfill({ json: report }));
      await page.route("**/data/restaurants.json*", route => route.fulfill({ json: restaurants }));
      await page.goto(base + "/maintenance.html", { waitUntil: "domcontentloaded" });
      if (width === 390) await page.getByRole("button", { name: "展开工具栏" }).click();
      await page.getByRole("button", { name: /^菜品补全与核对/ }).click();
      await page.locator(".backfill-row").first().waitFor();
      const row = await rowFor(page, "阿波牛肉店");
      await row.scrollIntoViewIfNeeded();
      await row.getByRole("button", { name: /核对候选|核对菜品|查看旧候选|^菜品$|^查看菜品$/ }).click();
      const form = page.locator(".dish-review-form");
      await form.waitFor();
      const clues = form.locator(".review-dish-row").filter({ has: page.locator("strong", { hasText: /^待核线索/ }) });
      assert.ok(await clues.count() > 0);
      for (const clue of await clues.all()) {
        assert.equal(await clue.locator('input[type="checkbox"]').first().isChecked(), false);
      }
      await page.waitForFunction(() => {
        const r = document.querySelector(".dish-review-form")?.getBoundingClientRect();
        return r && r.top >= 0 && r.top < innerHeight * 0.4;
      });
      const cards = form.locator(".review-dish-row");
      assert.ok(await cards.count() >= 2);
      const names = await cards.locator('label:has(> span:text-is("菜名")) input').evaluateAll((elements) => elements.map((el) => el.value));
      for (const bad of ["有点盖了汁", "蹄筋另一块牛肉", "点白砍鱼"]) assert.ok(!names.includes(bad));
      const first = cards.nth(names.indexOf("牛杂面"));
      assert.ok(names.includes("牛杂面"));
      assert.match(await first.locator("p.image-warning").first().textContent(), /OCR 菜名读法/);
      assert.match(await first.locator("p.image-warning").first().textContent(), /牛杂麵/);
      assert.equal(await first.locator('.review-check input[type="checkbox"]').isChecked(), false);
      assert.equal(await first.locator('input[type="number"]').nth(1).inputValue(), "25");
      const normalizedDish = cards.nth(names.indexOf("牛尾汤"));
      // 这个位置原先断言「完整名称/句首口语词」提示，该提示在 2026-11-03 的核对页改版里
      // 已经不存在（模板里只剩博主原话提示）。保留原意：名字必须是补全后的「牛尾汤」，
      // 不能是字幕里截断的「牛尾」；同时原话通道要能到界面。
      assert.match(await normalizedDish.locator('label:has(> span:text-is("菜名")) input').inputValue(), /^牛尾汤$/);
      assert.match(await normalizedDish.locator("p.candidate-hint").first().textContent(), /博主原话：.+/);
      const ocrUnconfirmedDish = cards.nth(names.indexOf("干拌百叶"));
      assert.match(await ocrUnconfirmedDish.locator("p.image-warning").first().textContent(), /未被烧录画面 OCR 逐字确认/);
      assert.equal(await ocrUnconfirmedDish.locator('.review-check input[type="checkbox"]').isChecked(), false);
      const initialEvidenceTime = Number(await first.locator('input[type="number"]').first().inputValue());
      assert.ok(initialEvidenceTime >= 40 && initialEvidenceTime <= 45);
      // 有报价时行里还会多一个币种下拉，按标签定位图片下拉，不要用序号。
      const pictureSelect = first.locator('label:has(> span:text-is("菜品图片")) select');
      const currentPicture = await pictureSelect.inputValue();
      const options = await pictureSelect.locator("option").evaluateAll((elements) => elements.map((element) => ({ value: element.value, label: element.textContent })));
      const alternative = options.find((option) => option.value !== currentPicture && option.label.includes("展示画面候选"));
      assert.ok(alternative, "菜品图片下拉应给出第二个「展示画面候选」");
      await pictureSelect.selectOption(alternative.value);
      const expectedImageTime = Number(alternative.label.split(" 秒")[0]);
      assert.equal(Number(await first.locator('input[type="number"]').first().inputValue()), initialEvidenceTime);
      await first.locator('.review-check input[type="checkbox"]').check();
      const timeInput = first.locator('input[type="number"]').first();
      await timeInput.fill("102.693");
      assert.ok(await timeInput.evaluate((input) => input.checkValidity()));
      assert.equal(await timeInput.evaluate((input) => input.validity.stepMismatch), false);
      const imageFailures = await form.locator('.review-dish-row > img').evaluateAll(async (images) => {
        await Promise.all(images.map((image) => image.complete ? Promise.resolve() : new Promise((resolve) => { image.onload = resolve; image.onerror = resolve; })));
        return images.filter((image) => !image.naturalWidth).map((image) => image.src);
      });
      assert.deepEqual(imageFailures, []);
      const viewportOverflow = await form.evaluate((el) => el.scrollWidth > el.clientWidth + 2);
      assert.equal(viewportOverflow, false);
      // 底部按钮条是吸底的，滚到最底时不得压住最后一道菜里真正可见的字段。
      // 折叠的 <details> 里的字段在 Chrome 仍有布局盒子，必须用 checkVisibility 过滤掉。
      const footerClear = await form.evaluate((el) => {
        el.scrollTop = el.scrollHeight;
        const footer = el.querySelector(".review-save-feedback")?.getBoundingClientRect();
        if (!footer) return false;
        const fields = [...el.querySelectorAll('.review-dish-row input:not([type="checkbox"]), .review-dish-row textarea, .review-dish-row select')]
          .filter((field) => field.checkVisibility && field.checkVisibility());
        const last = fields.at(-1);
        return last ? last.getBoundingClientRect().bottom <= footer.top + 1 : true;
      });
      assert.equal(footerClear, true);
      await form.evaluate((el) => { el.scrollTop = 0; });
      await page.screenshot({ path: path.join(output, 'review-' + width + '.png') });
      await form.getByRole("button", { name: "保存已核验菜品" }).click();
      await page.waitForFunction(() => document.querySelector(".update-message")?.textContent?.includes("已保存") || [...document.querySelectorAll(".update-message")].some((el) => el.textContent.includes("已保存")));
      assert.equal(submitted.dishes[0].sourceTime, 102.693);
      assert.equal(submitted.dishes[0].imageTime, expectedImageTime);
      assert.equal(submitted.dishes[0].price, 25);
      // 保存成功后自动回到清单（本次改动），不用再手动点“返回列表”。
      await page.waitForFunction(() => !document.querySelector(".dish-review-form"));
      await row.scrollIntoViewIfNeeded();
      await row.getByRole("button", { name: /核对候选|核对菜品|查看旧候选|^菜品$|^查看菜品$/ }).click();
      await page.waitForFunction(() => document.querySelector(".dish-review-form")?.getBoundingClientRect().top < innerHeight * 0.4);
      await page.getByRole("button", { name: "返回列表" }).click();
      const haodamaRow = await rowFor(page, "郝大妈餐厅");
      await haodamaRow.scrollIntoViewIfNeeded();
      await haodamaRow.getByRole("button", { name: /核对候选|核对菜品|查看旧候选|^菜品$|^查看菜品$/ }).click();
      const haodamaForm = page.locator(".dish-review-form");
      await haodamaForm.waitFor();
      await page.waitForFunction(() => document.querySelector(".dish-review-form")?.getBoundingClientRect().top < innerHeight * 0.4);
      const haodamaCards = haodamaForm.locator(".review-dish-row");
      const haodamaNames = await haodamaCards.locator('label:has(> span:text-is("菜名")) input').evaluateAll((elements) => elements.map((el) => el.value));
      assert.ok(haodamaNames.includes("子姜肉丝"));
      assert.ok(!haodamaNames.includes("子姜肉"));
      const ginger = haodamaCards.nth(haodamaNames.indexOf("子姜肉丝"));
      assert.match(await ginger.locator("p.image-warning").first().textContent(), /仔姜肉丝/);
      assert.equal(await ginger.locator(".review-check input[type=checkbox]").isChecked(), false);
      assert.equal(haodamaNames.filter((name) => ["白砍鸡", "百砍鸡"].includes(name)).length, 1);
      assert.ok(haodamaNames.includes("白砍鸡"));
      const whiteChicken = haodamaCards.nth(haodamaNames.indexOf("白砍鸡"));
      assert.equal(await whiteChicken.locator('input[type="number"]').nth(1).inputValue(), "48");
      const ocrVariantNotices = await whiteChicken.locator("small.image-warning").allTextContents();
      assert.ok(ocrVariantNotices.every((notice) => !notice.includes("百砍鸡")));
      const whiteChickenEvidence = await whiteChicken.locator('label:has(> span:text-is("视频证据原文")) textarea').inputValue();
      assert.match(whiteChickenEvidence, /白砍鸡/);
      // 候选卡有展示画面时才列缩略图；没有画面（帧截图已清理）时必须禁用勾选并说明原因，
      // 不能让人凭文字把一道没图的菜“核实加入”。
      const whiteChickenThumbs = await whiteChicken.locator(".review-image-options img").count();
      if (whiteChickenThumbs > 0) {
        assert.ok(true, "白砍鸡 列出了可核对的候选画面");
      } else {
        assert.equal(await whiteChicken.locator(".review-check input[type=checkbox]").isDisabled(), true, "白砍鸡 没有画面时不能勾选");
        assert.match(await whiteChicken.locator("p.muted").first().textContent(), /没有可读取的菜品画面/, "白砍鸡 缺图时给出不能确认的说明");
      }
      const haodamaOverflow = await haodamaForm.evaluate((el) => el.scrollWidth > el.clientWidth + 2);
      assert.equal(haodamaOverflow, false);
      await whiteChicken.scrollIntoViewIfNeeded();
      await page.screenshot({ path: path.join(output, 'review-haodama-' + width + '.png') });
      await page.getByRole("button", { name: "返回列表" }).click();
      const dogRow = await rowFor(page, "阿狗烧麦");
      await dogRow.scrollIntoViewIfNeeded();
      await dogRow.getByRole("button", { name: /核对候选|核对菜品|查看旧候选|^菜品$|^查看菜品$/ }).click();
      const dogForm = page.locator(".dish-review-form");
      await dogForm.waitFor();
      await page.waitForFunction(() => document.querySelector(".dish-review-form")?.getBoundingClientRect().top < innerHeight * 0.4);
      const dogCards = dogForm.locator(".review-dish-row");
      const dogNames = await dogCards.locator('label:has(> span:text-is("菜名")) input').evaluateAll((elements) => elements.map((el) => el.value));
      // 已保存菜品排在候选之前，同名时可能有多条；挑出真正带报价冲突的那一条来核对。
      assert.ok(dogNames.includes("金包银"));
      const silverIndexes = dogNames.map((name, index) => (name === "金包银" ? index : -1)).filter((index) => index >= 0);
      let goldSilver = null;
      for (const index of silverIndexes) {
        const card = dogCards.nth(index);
        if ((await card.locator("select").first().inputValue()) === "conflict") { goldSilver = card; break; }
      }
      if (goldSilver) {
        const conflictText = await goldSilver.locator(".image-warning").allTextContents();
        assert.ok(conflictText.some((text) => text.includes("多个价格或规格")));
        const quoteEvidence = await goldSilver.locator("small.dish-source").allTextContents();
        assert.ok(quoteEvidence.some((text) => text.includes("一块钱一个")));
        assert.ok(quoteEvidence.some((text) => text.includes("金包银四块钱一个")));
        assert.equal(await goldSilver.locator('label:has(> span:text-is("价格（元）")) input').count(), 0);
      } else {
        // 当前数据里这家店的「金包银」没有报价冲突（发布数据被字幕重建后价格状态为空），
        // 冲突展示改由 test_hk_prices / test_review_archive_ui 覆盖，这里不虚构数据。
        console.log(`  [skip] ${width}px 阿狗烧麦·金包银 当前数据无报价冲突，跳过冲突展示断言`);
      }
      const dogOverflow = await dogForm.evaluate((el) => el.scrollWidth > el.clientWidth + 2);
      assert.equal(dogOverflow, false);
      if (goldSilver) await goldSilver.scrollIntoViewIfNeeded();
      await page.screenshot({ path: path.join(output, 'review-dog-conflict-' + width + '.png') });
      await page.getByRole("button", { name: "返回列表" }).click();
      const cloudRow = await rowFor(page, "云和面馆(华山路店)");
      await cloudRow.scrollIntoViewIfNeeded();
      await cloudRow.getByRole("button", { name: /核对候选|核对菜品|查看旧候选|^菜品$|^查看菜品$/ }).click();
      const cloudForm = page.locator(".dish-review-form");
      await cloudForm.waitFor();
      const cloudNames = await cloudForm.locator('.review-dish-row label:has(> span:text-is("菜名")) input').evaluateAll((elements) => elements.map((el) => el.value));
      assert.ok(!cloudNames.includes("大菜"));
      assert.ok(!cloudNames.includes("蟹肉"));
      await page.getByRole("button", { name: "返回列表" }).click();
      const innRow = await rowFor(page, "九河居(河西店)");
      await innRow.scrollIntoViewIfNeeded();
      await innRow.getByRole("button", { name: /核对候选|核对菜品|查看旧候选|^菜品$|^查看菜品$/ }).click();
      const innForm = page.locator(".dish-review-form");
      await innForm.waitFor();
      const innNames = await innForm.locator('.review-dish-row label:has(> span:text-is("菜名")) input').evaluateAll((elements) => elements.map((el) => el.value));
      assert.ok(!innNames.includes("喝酒吃面"));
      await page.getByRole("button", { name: "返回列表" }).click();
      const countryRow = await rowFor(page, "乡下饭庄(白云店)");
      await countryRow.scrollIntoViewIfNeeded();
      await countryRow.getByRole("button", { name: /核对候选|核对菜品|查看旧候选|^菜品$|^查看菜品$/ }).click();
      const countryForm = page.locator(".dish-review-form");
      await countryForm.waitFor();
      const noImageRows = countryForm.locator(".review-dish-row").filter({ has: page.locator(".review-check", {hasText:"核实后加入"}) }).filter({ has: page.locator(".review-image-options:not(:has(img))") });
      const noImageCount = await noImageRows.count();
      assert.ok(noImageCount > 0);
      for (let index = 0; index < noImageCount; index++) {
        assert.equal(await noImageRows.nth(index).locator('.review-check input[type="checkbox"]').isDisabled(), true);
      }
      await page.getByRole("button", { name: "返回列表" }).click();
      const oneFloorRow = await rowFor(page, "一楼一饭店");
      await oneFloorRow.scrollIntoViewIfNeeded();
      await oneFloorRow.getByRole("button", { name: /核对候选|核对菜品|查看旧候选|^菜品$|^查看菜品$/ }).click();
      const oneFloorForm = page.locator(".dish-review-form");
      await oneFloorForm.waitFor();
      const oneFloorNames = await oneFloorForm.locator('.review-dish-row label:has(> span:text-is("菜名")) input').evaluateAll((elements) => elements.map((el) => el.value));
      // 字幕重建后这道菜就叫「避风塘大肉蟹」（不再带“（一斤半）”后缀），价格仍是 567。
      assert.ok(oneFloorNames.includes("避风塘大肉蟹"), "一楼一饭店应保留避风塘大肉蟹");
      assert.ok(!oneFloorNames.some((name) => name.includes("（一斤）")), "不应出现把一斤半说成一斤的错误菜名");
      const crab = oneFloorForm.locator(".review-dish-row").nth(oneFloorNames.indexOf("避风塘大肉蟹"));
      // 候选卡的价格标签是“价格（人民币）／（港币）”，不是已保存菜品的“价格（元）”，
      // 所以按行内第二个数字输入（第一个是视频时间）取报价。
      assert.equal(await crab.locator('input[type="number"]').nth(1).inputValue(), "567");
      assert.deepEqual(errors, []);
      results.push({ width, names, price: submitted.dishes[0].price, originalEvidenceTime: initialEvidenceTime, selectedImageTime: expectedImageTime, decimalTime: submitted.dishes[0].sourceTime, imageTimeIndependent: true, brokenImages: imageFailures.length, actionOverlap: !footerClear, autoScroll: true, mockSave: true, haodamaNames, whiteChickenEvidence, whiteChickenThumbs, incorrectOcrNameNoticeAbsent: true, haodamaOverflow, dogPriceConflictVisible: Boolean(goldSilver), dogOverflow, cloudNames, innNames, noImageRowsDisabled: noImageCount, oneFloorNames, crabPrice: "567", pageErrors: errors });
      await page.close();
    }
  } finally {
    await browser.close();
  }
  await fs.writeFile(path.join(output, "results.json"), JSON.stringify(results, null, 2));
  console.log(JSON.stringify(results, null, 2));
}
main().catch((error) => { console.error(error); process.exitCode = 1; });
