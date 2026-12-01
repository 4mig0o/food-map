const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { chromium } = require("playwright");

const base = "http://127.0.0.1:4174";
const video = {
  id: "BV1ATest0001", title: "测试饭馆探店",
  url: "https://www.bilibili.com/video/BV1ATest0001/"
};
const otherVideo = {
  id: "BV1ATest0002", title: "地址队列新店",
  url: "https://www.bilibili.com/video/BV1ATest0002/"
};
const existing = {
  id: "video-" + video.id, sourceVideoId: video.id, name: "测试饭馆", province: "北京", city: "北京",
  address: "测试路1号", latitude: 39.91, longitude: 116.39, mapLatitude: 39.92, mapLongitude: 116.40,
  coordinateSystem: "WGS84", coordinatePrecision: "shop",
  mapRouteUrl: "https://uri.amap.com/navigation?coordinate=gaode",
  dishes: ["水饺", "豆腐", "炒饭"].map((name, index) => ({ name, legacyNote: [null, index] }))
};
const expansionRow = {
  id: "a0000000000000000000000000000000", version: 3, name: "队列新店", province: "北京", city: "北京",
  status: "located", address: "测试路8号", latitude: 39.82, longitude: 116.29,
  videos: [otherVideo],
  coordinates: { latitude: 39.81, longitude: 116.28, system: "WGS84", precision: "building", url: "https://example.com/point" }
};
const newDish = { name: "炖牛肉", sourceTime: 55, evidence: "来一份炖牛肉" };
const staticTypes = new Map([
  ["/maintenance.html", ["maintenance.html", "text/html"]], ["/css/style.css", ["css/style.css", "text/css"]],
  ...["vendor/vue.js", "js/app.js", "js/store-expansion.js", "js/price-review.js"]
    .map(name => ["/" + name, [name, "application/javascript"]])
]);

async function main() {
  const leaflet = await fs.readFile(path.join(__dirname, "vendor/leaflet.js"), "utf8");
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.FOOD_MAP_BROWSER || "C:/Program Files/Google/Chrome/Application/chrome.exe"
  });
  try {
    const page = await browser.newPage();
    const pageErrors = [];
    page.on("pageerror", error => pageErrors.push(error.message));
    const code = await fs.readFile(path.join(__dirname, "js/app.js"), "utf8");
    const appVersion = code.match(/const APP_VERSION = "([^"]+)"/)[1];
    let useRevisit = false;
    let store = existing;
    let pending = [video];
    let version = "version-1";
    const confirmWrites = [];
    const dishWrites = [];
    await page.route("**/*", async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== base) return route.abort();
      if (url.pathname === "/vendor/leaflet.js") {
        const recordMarkers = "window.foodMapTestPoints = []; const createMarker = L.marker;" +
          "L.marker = (point, options) => { foodMapTestPoints.push(point); return createMarker(point, options); };";
        return route.fulfill({ body: leaflet + "\n" + recordMarkers, contentType: "application/javascript" });
      }
      const fixture = staticTypes.get(url.pathname);
      if (fixture) {
        return route.fulfill({ path: path.join(__dirname, fixture[0]), contentType: fixture[1] + "; charset=utf-8" });
      }
      const reply = (json, status = 200) => route.fulfill({ json, status });
      switch (url.pathname) {
        case "/api/health": return reply({ok:true,appVersion,analysisApi:true});
        case "/data/restaurants.json": return reply([store]);
        case "/data/pending-videos.json": return reply({ videos: pending });
        case "/data/candidate-restaurants.json":
        case "/data/regions.json": return reply([]);
        case "/data/analysis-index.json": return reply({});
        case "/api/store-expansion":
          return reply({ restaurants: [expansionRow], videos: [otherVideo], inventory: {}, counts: {} });
        case "/api/confirm": {
          const payload = request.postDataJSON();
          confirmWrites.push(payload);
          if (useRevisit) {
            if (!payload.linkVisitTo) return reply({code:"repeat-visit",storeId:store.id,name:store.name,address:store.address},409);
            assert.equal(payload.linkVisitTo,store.id);
            store={...store,repeatVisits:[otherVideo]};
            return reply({confirmed:store.name,repeatVisit:true});
          }
          if (payload.fromExpansionId) return reply({ confirmed: expansionRow.name });
          return reply({
            code: "restaurant-exists", restaurantVersion: version,
            changedFields: ["address", "dishes"]
          }, 409);
        }
        case "/api/restaurants/" + video.id + "/dishes": {
          if (request.method() === "GET") return reply({ restaurant: store, restaurantVersion: version });
          const payload = request.postDataJSON();
          dishWrites.push(payload);
          if (payload.expectedVersion !== version) return reply({ error: "正式资料已更新" }, 409);
          store = { ...store, dishes: payload.dishes };
          pending = [];
          return reply({ dishes: store.dishes.length });
        }
        default: return reply({}, 404);
      }
    });

    await page.goto(base + "/maintenance.html", { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.foodMapTestPoints?.length > 0);
    assert.deepEqual(await page.evaluate(() => window.foodMapTestPoints[0]), [existing.mapLatitude, existing.mapLongitude]);
    await page.locator(".draft-toggle").click();
    await page.getByRole("button", { name: "补充信息", exact: true }).click();
    const form = page.locator(".draft-form");
    await form.getByLabel("店名", { exact: true }).fill(existing.name);
    await form.getByLabel("省份", { exact: true }).fill(existing.province);
    await form.getByLabel("城市", { exact: true }).fill(existing.city);
    await form.getByLabel("地址", { exact: true }).fill("未经入库的草稿地址");
    await form.getByLabel("经度", { exact: true }).fill("116.39");
    await form.getByLabel("纬度", { exact: true }).fill("39.91");
    await form.getByLabel("已核对菜品 JSON").fill(JSON.stringify([existing.dishes[0], newDish]));
    await form.getByRole("checkbox").check();
    await form.getByRole("button", { name: "确认入图并完成视频" }).click();
    const preview = form.getByRole("region", { name: "合并菜品预览" });
    await preview.waitFor();
    const previewText = await preview.innerText();
    assert.match(previewText, /保留 3 道正式菜品/);
    assert.match(previewText, /追加 1 道菜/);
    assert.match(previewText, /地址/);
    assert.match(previewText, /以下菜品已有同名同规格记录.*水饺/);
    assert.equal(dishWrites.length, 0);

    version = "version-2";
    await preview.getByRole("button", { name: "确认追加菜品" }).click();
    await form.getByText(/正式资料已更新/).waitFor();
    assert.equal(await preview.getByRole("button", { name: "确认追加菜品" }).isDisabled(), true);
    assert.deepEqual(dishWrites[0].dishes, [...existing.dishes, newDish]);
    assert.deepEqual(pending, [video]);
    await preview.getByRole("button", { name: "返回草稿" }).click();
    await form.getByRole("button", { name: "确认入图并完成视频" }).click();
    await preview.getByRole("button", { name: "确认追加菜品" }).click();
    await page.locator(".detail-panel").getByText("炖牛肉", { exact: true }).waitFor();
    assert.equal(dishWrites[1].expectedVersion, "version-2");
    assert.equal(dishWrites[1].preserveExisting, true);
    assert.deepEqual(store.dishes, [...existing.dishes, newDish]);
    assert.equal(store.address, existing.address);
    assert.equal(await page.locator(".detail-panel").getByRole("link", { name: "路线" }).getAttribute("href"), existing.mapRouteUrl);

    await page.goto(base + "/maintenance.html?queue=addresses", { waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: "补充菜品并发布" }).click();
    assert.equal(await form.getByLabel("店名", { exact: true }).inputValue(), expansionRow.name);
    assert.equal(await form.getByLabel("纬度", { exact: true }).inputValue(), "39.81");
    await form.getByRole("checkbox").check();
    await form.getByRole("button", { name: "确认入图并完成视频" }).click();
    await form.waitFor({ state: "detached" });
    assert.equal(confirmWrites[2].fromExpansionId, expansionRow.id);
    assert.equal(confirmWrites[2].expansionVersion, 3);
    assert.equal(confirmWrites[2].restaurant.coordinatePrecision, "building");
    useRevisit = true;
    await page.goto(base + "/maintenance.html?queue=addresses", {waitUntil:"domcontentloaded"});
    await page.getByRole("button", {name:"补充菜品并发布"}).click();
    await form.getByRole("checkbox").check();
    const submit = form.getByRole("button", {name:"确认入图并完成视频"});
    const dismissed = new Promise((resolve,reject) => page.once("dialog", dialog => dialog.dismiss().then(resolve,reject)));
    await submit.click();
    await dismissed;
    assert.equal(await form.isVisible(), true);
    const accepted = new Promise((resolve,reject) => page.once("dialog", dialog => dialog.accept().then(resolve,reject)));
    await submit.click();
    await accepted;
    const revisit = page.locator(".detail-panel").getByRole("link", {name:/复访视频/});
    assert.equal(await revisit.getAttribute("href"), otherVideo.url);
    assert.deepEqual(pageErrors, []);
    console.log("发布预览、过期版本、保留原有菜品、导航和扩充队列发布通过");
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
