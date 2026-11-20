import http from "node:http";
import { readFile, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.dirname(fileURLToPath(import.meta.url));
const port = Number(process.env.PORT || 4173);
const spaceUrl = "https://space.bilibili.com/544336675/upload/video";

const mimeTypes = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".webp": "image/webp"
};

function sendJson(response, status, data) {
  response.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store"
  });
  response.end(JSON.stringify(data));
}

async function readBody(request) {
  const chunks = [];
  for await (const chunk of request) chunks.push(chunk);
  if (!chunks.length) return {};
  try {
    return JSON.parse(Buffer.concat(chunks).toString("utf8"));
  } catch {
    return {};
  }
}

async function fetchVideoPage() {
  const cookie = process.env.BILIBILI_COOKIE;
  const response = await fetch(spaceUrl, {
    headers: {
      "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
      ...(cookie ? { cookie } : {})
    }
  });
  const html = await response.text();
  if (html.includes("验证码") || html.includes("gentleman")) {
    throw new Error("Bilibili requires verification. Set BILIBILI_COOKIE to a logged-in browser cookie and retry.");
  }
  return html;
}

function parseVideos(html) {
  const videos = [];
  const pattern = /"bvid":"(BV[^"]+)"[\s\S]{0,2500}?"title":"([\s\S]*?)"[\s\S]{0,1000}?"pic":"(http[^"]+?)"/g;
  let match;
  while ((match = pattern.exec(html))) {
    videos.push({
      id: match[1],
      title: JSON.parse(`"${match[2]}"`),
      cover: match[3].replace(/^http:/, "https:"),
      url: `https://www.bilibili.com/video/${match[1]}`
    });
  }
  return videos;
}

async function updateVideos() {
  const html = await fetchVideoPage();
  const videos = parseVideos(html);
  if (!videos.length) throw new Error("No videos found. Bilibili page structure may have changed.");
  const draftPath = path.join(root, "data", "pending-videos.json");
  const current = existsSync(draftPath)
    ? JSON.parse(await readFile(draftPath, "utf8"))
    : { videos: [] };
  const known = new Set(current.videos.map((item) => item.id));
  const completed = new Set();
  // 已入图或明确排除的视频不应在每次“一键更新”时重新出现。
  const restaurantsPath = path.join(root, "data", "restaurants.json");
  if (existsSync(restaurantsPath)) {
    const restaurants = JSON.parse(await readFile(restaurantsPath, "utf8"));
    restaurants.forEach((item) => item.sourceVideoId && completed.add(item.sourceVideoId));
  }
  const excludedPath = path.join(root, "data", "excluded-videos.json");
  if (existsSync(excludedPath)) {
    const excluded = JSON.parse(await readFile(excludedPath, "utf8"));
    excluded.forEach((item) => item.id && completed.add(item.id));
  }
  completed.forEach((id) => known.add(id));
  current.videos = current.videos.filter((item) => !completed.has(item.id));
  current.videos = [...videos.filter((item) => !known.has(item.id)), ...current.videos];
  current.updatedAt = new Date().toISOString();
  await writeFile(draftPath, `${JSON.stringify(current, null, 2)}\n`, "utf8");
  return { added: videos.filter((item) => !known.has(item.id)).length, total: current.videos.length };
}

const server = http.createServer(async (request, response) => {
  const url = new URL(request.url, `http://${request.headers.host}`);
  try {
    if (request.method === "POST" && url.pathname === "/api/update") {
      const result = await updateVideos();
      return sendJson(response, 200, result);
    }

    if (request.method === "POST" && url.pathname === "/api/confirm") {
      const body = await readBody(request);
      if (!body.video || !body.restaurant) {
        return sendJson(response, 400, { error: "video and restaurant are required" });
      }
      const dataPath = path.join(root, "data", "restaurants.json");
      const data = JSON.parse(await readFile(dataPath, "utf8"));
      const restaurant = {
        ...body.restaurant,
        sourceVideoId: body.video.id,
        coverImage: existsSync(path.join(root, "assets", "images", "covers", `${body.video.id}.jpg`))
          ? `assets/images/covers/${body.video.id}.jpg`
          : body.restaurant.coverImage
      };
      if (!data.some((item) => item.videoUrl === restaurant.videoUrl && item.name === restaurant.name)) {
        data.unshift(restaurant);
        await writeFile(dataPath, `${JSON.stringify(data, null, 2)}\n`, "utf8");
      }
      const draftPath = path.join(root, "data", "pending-videos.json");
      if (existsSync(draftPath)) {
        const drafts = JSON.parse(await readFile(draftPath, "utf8"));
        drafts.videos = drafts.videos.filter((item) => item.id !== body.video.id);
        drafts.updatedAt = new Date().toISOString();
        await writeFile(draftPath, `${JSON.stringify(drafts, null, 2)}\n`, "utf8");
      }
      return sendJson(response, 200, { confirmed: restaurant.name });
    }

    let pathname = decodeURIComponent(url.pathname);
    if (pathname === "/") pathname = "/index.html";
    const filePath = path.join(root, path.normalize(pathname).replace(/^([/\\])+/, ""));
    if (!filePath.startsWith(root)) {
      response.writeHead(403);
      return response.end("Forbidden");
    }
    const file = await readFile(filePath);
    response.writeHead(200, {
      "content-type": mimeTypes[path.extname(filePath)] || "application/octet-stream"
    });
    response.end(file);
  } catch (error) {
    sendJson(response, error.message.includes("Bilibili") ? 502 : 500, { error: error.message });
  }
});

server.listen(port, "127.0.0.1", () => {
  console.log(`Food map: http://127.0.0.1:${port}`);
});
