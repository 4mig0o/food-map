const { createApp, reactive, ref, computed, watch, onMounted, nextTick } = Vue;

// 菜品价格允许的币种（2026-11-20 用户要求新增泰铢、澳门币、其他）。
// 必须与 server.py 的 PRICE_CURRENCIES 保持一致。
const PRICE_CURRENCIES = ["CNY", "HKD", "THB", "MOP", "KRW", "OTHER"];
const CURRENCY_LABELS = {
  CNY: "价格（人民币）", HKD: "价格（港币）",
  THB: "价格（泰铢）", MOP: "价格（澳门币）", KRW: "价格（韩元）",
  OTHER: "价格（其他币种）",
};
const CURRENCY_SHORT = {
  CNY: "¥", HKD: "HK$", THB: "฿", MOP: "MOP$", KRW: "₩", OTHER: "",
};
function currencyLabel(code) {
  return CURRENCY_LABELS[code] || "价格（币种待确认）";
}
function currencyShort(code) {
  return CURRENCY_SHORT[code] ?? "";
}

function restaurantMapPoint(restaurant) {
  const lat = restaurant.mapLatitude ?? restaurant.latitude;
  const lon = restaurant.mapLongitude ?? restaurant.longitude;
  if (lat == null || lat === "" || lon == null || lon === "") return null;
  const point = [Number(lat), Number(lon)];
  return point.every(Number.isFinite) && Math.abs(point[0]) <= 90 && Math.abs(point[1]) <= 180 ? point : null;
}

function draftDishKey(dish) {
  return JSON.stringify([dish?.name, dish?.variant || ""].map(text =>
    String(text ?? "").normalize("NFKC").replace(/\s+/g, "").toLowerCase()));
}

function dishNameWithVariant(dish) {
  return dish.variant ? dish.name + "（" + dish.variant + "）" : dish.name;
}

const DRAFT_FIELD_LABELS = {
  name: "店名", province: "省份", city: "城市", address: "地址", longitude: "经度",
  latitude: "纬度", coordinateSystem: "坐标系", coordinatePrecision: "定位精度",
  coordinateSourceUrl: "坐标来源", averagePrice: "人均消费", totalSpend: "总消费",
  people: "用餐人数", cuisine: "菜系", coverImage: "封面", review: "评价", rating: "评分"
};

function jsonPost(body = {}) {
  return { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) };
}


createApp({
  setup() {
    const mapElement = ref(null);
    const restaurants = ref([]);
    const candidateRestaurants = ref([]);
    const pendingVideos = ref([]);
    const analysisIndex = ref({});
    const regions = ref({ aliases: {} });
    const analysisCapabilities = ref(null);
    const bilibiliAuth = ref({ status: "unknown", message: "尚未检测 B 站登录状态。" });
    const serviceStatus = ref({ state: "checking", message: "正在检查本机分析服务。" });
    const whisperModelPath = ref("");
    const analysisJob = ref(null);
    const dishBackfillOpen = ref(false);
    const dishBackfill = ref(null);
    const dishBackfillLoading = ref(false);
    const dishBackfillError = ref("");
    const dishBackfillQuery = ref("");
    const reviewUndo = ref(null);
    async function requireCurrentWriter() {
      const response = await fetch("/api/health", {cache:"no-store"});
      if (!response.ok || (await response.json()).appVersion !== APP_VERSION)
        throw new Error("服务版本已变化，请保存手头的草稿，重新启动本机地图后再提交。");
    }
    async function setReviewState(row, state) {
      try {
        if (dishReviewForm.value && state === "completed") throw new Error("请先保存当前表单，或取消编辑后再完成核对。");
        await requireCurrentWriter();
        const response = await fetch(`/api/restaurants/${row.id}/review-state`, {method:"POST", headers:{"content-type":"application/json"}, body:JSON.stringify({state, expectedVersion:row.restaurantVersion, expectedReviewRevision:row.reviewProgress?.revision ?? null})});
        const result = await response.json();
        if (!response.ok) throw new Error(result.error);
        reviewUndo.value = {row:{...row, reviewProgress:result.reviewProgress}, state:state === "completed" ? "pending" : "completed"};
        if (dishReviewForm.value?.restaurant.sourceVideoId === row.id) dishReviewForm.value = null;
        await refreshDishBackfill();
        actionMessage.value = state === "completed" ? "已完成核对并移出待办，地图记录保留。" : "已恢复到待核对。";
        return true;
      } catch(error) { actionMessage.value = error.message; return false; }
    }
    function useRecommendations() {
      for (const dish of dishReviewForm.value?.candidates || []) if (dish.recommended && dish.image) dish.selected = true;
    }
    const dishReviewForm = ref(null);
    // 菜品核对与整店评价共用同一个抽屉：pane 记住当前在看哪一栏，切换不丢数据。
    const reviewPane = ref("");
    const activeReviewRow = ref(null);
    const overallReviewInline = ref(false);
    let listScrollSnapshot = null;
    const backfillDrawer = () => document.querySelector(".backfill-panel");
    function rememberListScroll() {
      if (listScrollSnapshot === null) listScrollSnapshot = backfillDrawer()?.scrollTop ?? 0;
    }
    // 核对表单与整店评价各自是固定面板，抽屉里的清单不会被它们带着滚；这里再兜一层，
    // 无论从哪条路径回到列表，都停在上次那一行，不用重新滑回顶部。
    async function returnToReviewList(message = "") {
      if (overallReviewForm.value?.saving || saving.value) return;
      if (overallReviewForm.value) closeOverallReview();
      dishReviewForm.value = null;
      activeReviewRow.value = null;
      reviewPane.value = "";
      await nextTick();
      const drawer = backfillDrawer();
      if (drawer) drawer.scrollTop = listScrollSnapshot ?? 0;
      listScrollSnapshot = null;
      if (message) actionMessage.value = message;
    }
    function closeDishBackfill() {
      if (overallReviewForm.value?.saving || saving.value) return;
      dishReviewForm.value = null;
      if (overallReviewForm.value) closeOverallReview();
      activeReviewRow.value = null;
      reviewPane.value = "";
      listScrollSnapshot = null;
      dishBackfillOpen.value = false;
    }
    const dishReviewElement = ref(null);
    const selected = ref(null);
    // Overall reviews have their own version, save state and API; dish completion is independent.
    const overallReviewForm = ref(null);
    const overallReviewAudio = ref(null);
    const overallReviewVideo = ref(null);
    let overallReviewLoad = 0;
    const cloneOverall = value => JSON.parse(JSON.stringify(value));
    const overallReviewEndpoint = id => `/api/restaurants/${encodeURIComponent(id)}/overall-review`;
    function overallReviewStatusLabel(status, method) {
      if (status === 'verified' && method === 'text-transcript') return '已核对·据字幕（未听辨）';
      return ({pending:'待核对', 'needs-verification':'待核验', verified:'已听辨核验原话', 'no-summary':'已核对，无整店总结', 'missing-media':'缺少原媒体'})[status] || '待核对';
    }
    function overallReviewContract(payload = {}) {
      return { record: payload.record || {}, version: payload.version ?? payload.record?.version ?? null,
        materials: payload.record?.materials || payload.materials || {},
        subtitles: Array.isArray(payload.subtitles) ? payload.subtitles : [] };
    }
    async function readOverallReviewResponse(response) {
      let payload;
      try { payload = await response.json(); }
      catch { throw new Error(`服务返回了非 JSON 响应（${response.status}），输入已保留。`); }
      if (!response.ok) {
        const error = new Error(payload.error || payload.message || `请求失败（${response.status}）`);
        error.fields = payload.fields || payload.fieldErrors || {};
        error.conflict = response.status === 409;
        throw error;
      }
      return payload;
    }
    async function getOverallReview(id) {
      return readOverallReviewResponse(await fetch(overallReviewEndpoint(id), {cache:'no-store'}));
    }
    function getPublishedOverallReview(store) {
      const review = store?.overallReview;
      return review && (store.overallReviewStatus || review.status) === 'verified' && Array.isArray(review.segments) ? review : null;
    }
    const selectedOverallReview = computed(() => getPublishedOverallReview(selected.value));
    // 整段评价 = 逐句原话拼回一段。字幕是一句一行的，直接照搬会把 44 句读成 44 行；
    // 这里只在句子之间补「，」、段末补「。」，不改一个字，属于纯展示变换。
    function reviewParagraph(sentences = []) {
      const parts = sentences.map(sentence => String(sentence?.text ?? sentence ?? '').trim()).filter(Boolean);
      let out = '';
      for (const part of parts) {
        if (!out) { out = part; continue; }
        out += /[，。！？；：、]$/.test(out) ? part : `，${part}`;
      }
      return out && !/[。！？]$/.test(out) ? `${out}。` : out;
    }
    const selectedReviewSentences = computed(() => (selectedOverallReview.value?.segments || []).flatMap(segment => segment.sentences || []));
    const selectedReviewSentenceCount = computed(() => selectedReviewSentences.value.length);
    const selectedReviewParagraph = computed(() => (selectedOverallReview.value?.segments || [])
      .map(segment => segment.displayText || reviewParagraph(segment.sentences)).join('\n\n'));
    // 未核验的店给一段机器识别的草稿，明确标注待核验，不冒充博主原话。
    const selectedReviewDraft = computed(() => {
      if (selectedOverallReview.value) return null;
      const draft = selected.value?.reviewDraft;
      return draft?.text ? draft : null;
    });
    // 兼容旧模板：完整段落后不再需要「够长就折叠」，保留变量避免外部脚本读取报错。
    const overallReviewLong = computed(() => selectedReviewSentenceCount.value > 4);
    function overallReviewTimeLink(sentence, store = selected.value) {
      const id = sentence.sourceVideoId || sentence.evidence?.sourceVideoId || store?.sourceVideoId;
      return `https://www.bilibili.com/video/${encodeURIComponent(id || '')}/?t=${Math.max(0, Number(sentence.startTime) || 0)}`;
    }
    function overallReviewMaterialUrl(kind) {
      const value = overallReviewForm.value?.materials?.[kind];
      if (overallReviewForm.value?.materials?.available?.[kind] === false) return '';
      if (typeof value !== 'string' || !value) return '';
      try {
        const url = new URL(value.replace(/\\/g, '/'), document.baseURI);
        return url.origin === location.origin && /^https?:$/.test(url.protocol) ? url.href : '';
      } catch { return ''; }
    }
    function overallReviewEditableSentence(sentence = {}, id = '') {
      return {text:sentence.text || '', startTime:sentence.startTime ?? '', endTime:sentence.endTime ?? '',
        sourceVideoId:sentence.sourceVideoId || sentence.evidence?.sourceVideoId || id, evidenceSource:sentence.evidenceSource || 'original-media',
        evidence:cloneOverall(sentence.evidence || {}),
        rawText:sentence.rawText ?? sentence.text ?? ''};
    }
    async function openOverallReview(store = selected.value, inline = dishBackfillOpen.value) {
      if (!store || overallReviewForm.value?.saving) return;
      overallReviewInline.value = inline === true;
      const request = ++overallReviewLoad;
      const id = store.sourceVideoId || store.id;
      const form = {id, name:store.name || id, loading:true, saving:false, saved:false, message:'', error:false, fields:{},
        confirmed:false, noSummaryConfirmed:false, textConfirmed:false, materials:{}, audioLoaded:false, videoLoaded:false, mediaMessage:'', segments:[], candidates:[], subtitles:[], checkedRanges:[], expectedVersion:null, status:'pending', method:''};
      overallReviewForm.value = form;
      try {
        const payload = overallReviewContract(await getOverallReview(id));
        if (request !== overallReviewLoad || overallReviewForm.value?.id !== id) return;
        Object.assign(overallReviewForm.value, {expectedVersion:payload.version, status:payload.record.status || 'pending',
          method:payload.record.verification?.method || '',
          materials:payload.materials, candidates:cloneOverall(payload.record.candidates || []),
          subtitles:cloneOverall(payload.subtitles || []),
          screening:cloneOverall(payload.record.screening || null), sourceSelection:payload.record.sourceSelection || null, rawCandidates:cloneOverall(payload.record.rawCandidates || []),
          checkedRanges:cloneOverall(payload.record.checkedRanges || []),
          segments:(payload.record.segments || []).map(segment => ({sentences:(segment.sentences || []).map(s => overallReviewEditableSentence(s,id))}))});
      } catch (error) {
        if (request === overallReviewLoad) Object.assign(overallReviewForm.value, {message:`读取失败：${error.message}`, error:true, loadFailed:true});
      } finally { if (request === overallReviewLoad && overallReviewForm.value) overallReviewForm.value.loading = false; }
    }
    function closeOverallReview() {
      if (overallReviewForm.value?.saving) return;
      ++overallReviewLoad;
      overallReviewForm.value = null;
      if (reviewPane.value === "overall") reviewPane.value = dishReviewForm.value ? "dishes" : "";
    }
    // 从核对清单直接打开整店评价：和菜品核对共用同一个抽屉，不再回地图点店铺。
    async function openRowOverallReview(row) {
      if (!row?.id) return;
      rememberListScroll();
      activeReviewRow.value = row;
      reviewPane.value = "overall";
      await openOverallReview({ sourceVideoId: row.id, name: row.name }, true);
    }
    async function switchReviewPane(pane) {
      const row = activeReviewRow.value;
      if (!row || pane === reviewPane.value) return;
      if (pane === "dishes") {
        if (overallReviewForm.value) closeOverallReview();
        reviewPane.value = "dishes";
        if (dishReviewForm.value?.restaurant?.sourceVideoId !== row.id) await openDishReview(row);
        return;
      }
      await openRowOverallReview(row);
    }
    function closeReviewPanes() {
      void returnToReviewList();
    }
    function markOverallReviewEdited() {
      if (overallReviewForm.value) {
        overallReviewForm.value.confirmed = false;
        overallReviewForm.value.noSummaryConfirmed = false;
        overallReviewForm.value.textConfirmed = false;
      }
    }
    function addOverallReviewSegment(candidate) {
      const form = overallReviewForm.value;
      if (!form || form.saved || form.saving) return;
      const sentences = Array.isArray(candidate?.sentences) ? candidate.sentences : candidate ? [candidate] : [{}];
      form.segments.push({sentences:sentences.map(s => overallReviewEditableSentence(s,form.id))});
      // 顺手把这段的时间范围登记为已核对范围，省掉一轮手工填表；范围仍可编辑或删除。
      const times = sentences.map(s => [Number(s.startTime), Number(s.endTime)]);
      if (times.every(([a, b]) => Number.isFinite(a) && Number.isFinite(b) && b > a)) {
        const range = {startTime:Math.min(...times.map(t => t[0])), endTime:Math.max(...times.map(t => t[1])), sourceVideoId:form.id};
        if (!form.checkedRanges.some(r => Number(r.startTime) === range.startTime && Number(r.endTime) === range.endTime)) form.checkedRanges.push(range);
      }
      markOverallReviewEdited();
    }
    function overallReviewCandidateText(candidate) {
      return (candidate.sentences || [candidate]).map(s => s.text || '').join(' ');
    }
    // 逐句文字核对用：把候选片段对应时间窗内的烧录字幕取出来，供人眼直接比对。
    function overallReviewSubtitleLines(candidate = {}, pad = 2) {
      const form = overallReviewForm.value;
      const lines = form?.subtitles || [];
      const times = (candidate.sentences || [candidate]).map(s => [Number(s.startTime), Number(s.endTime)]);
      const starts = times.map(t => t[0]).filter(Number.isFinite);
      const ends = times.map(t => t[1]).filter(Number.isFinite);
      if (!starts.length || !ends.length) return [];
      const lo = Math.min(...starts) - pad, hi = Math.max(...ends) + pad;
      return lines.filter(line => Number(line.endTime) >= lo && Number(line.startTime) <= hi);
    }
    function confirmOverallReviewRanges() {
      const form = overallReviewForm.value;
      if (!form || form.saving || form.saved) return;
      const ranges = form.segments.filter(s => s.sentences.length).map(segment => ({
        startTime:Math.min(...segment.sentences.map(s => Number(s.startTime))),
        endTime:Math.max(...segment.sentences.map(s => Number(s.endTime))), sourceVideoId:form.id
      }));
      if (!ranges.length || ranges.some(r => !Number.isFinite(r.startTime) || !Number.isFinite(r.endTime) || r.endTime <= r.startTime)) {
        form.message = '请先采用评价片段并检查起止时间。'; return;
      }
      form.checkedRanges = ranges;
      form.message = '已按你的确认记录所选片段的核对范围；发布前仍需确认原话核字。';
    }
    function addOverallReviewSentence(segment) {
      segment.sentences.push(overallReviewEditableSentence({},overallReviewForm.value.id));
      markOverallReviewEdited();
    }
    function addOverallReviewRange() {
      overallReviewForm.value.checkedRanges.push({startTime:0,endTime:0,sourceVideoId:overallReviewForm.value.id});
      markOverallReviewEdited();
    }
    function applyOverallReviewRecord(form, record) {
      const status = record.status || form.status;
      const apply = store => {
        if (store?.sourceVideoId === form.id) {
          store.overallReviewStatus = status;
          store.overallReview = status === 'verified' ? cloneOverall(record) : null;
        }
      };
      restaurants.value.forEach(apply);
      apply(selected.value);
    }
    async function refreshOverallReviewAfterSave() {
      const form = overallReviewForm.value;
      if (!form?.saved || form.refreshing) return;
      form.refreshing = true;
      try {
        const payload = overallReviewContract(await getOverallReview(form.id));
        applyOverallReviewRecord(form, payload.record);
        form.refreshFailed = false;
        form.error = false;
        form.message = '已保存，整店评价展示已刷新。';
      } catch (error) {
        form.refreshFailed = true;
        form.message = `已保存，但展示刷新失败：${error.message} 请只重试刷新，无需重复保存。`;
      } finally { form.refreshing = false; }
    }
    async function saveOverallReview(status = 'needs-verification', mode = 'media') {
      const form = overallReviewForm.value;
      if (!form || form.loading || form.loadFailed || form.saving || form.saved) return;
      form.message = ''; form.fields = {}; form.error = false;
      const textOnly = mode === 'text';
      const confirmed = textOnly ? form.textConfirmed === true : form.confirmed === true;
      if (status === 'verified' && !confirmed) {
        form.error = true;
        form.fields = {verification:textOnly ? '请先逐句对照 B 站字幕，并勾选“已对照字幕”确认。' : '请先逐句对照原始音频或视频，并勾选原媒体确认。'};
        form.message = form.fields.verification;
        return;
      }
      if (status === 'no-summary' && (!form.noSummaryConfirmed || !form.checkedRanges.length)) {
        form.error = true;
        form.fields = {checkedRanges:'请填写已检查的范围（原媒体或字幕时间轴），并明确确认该范围内没有整店总结。'};
        form.message = form.fields.checkedRanges;
        return;
      }
      if (status === 'verified' && !form.checkedRanges.length) {
        form.error = true;
        form.fields = {checkedRanges:'请填写覆盖所有发布原话的已核对范围。'};
        form.message = form.fields.checkedRanges;
        return;
      }
      if (form.expectedVersion === null) { form.error = true; form.message = '缺少评价版本，请关闭后重新读取。'; return; }
      form.saving = true;
      let publishedMessage = '';
      try {
        const body = {expectedVersion:form.expectedVersion, status,
          segments:status === 'no-summary' ? [] : form.segments.map(segment => {
            const sentences = segment.sentences.map(s => ({text:s.text, rawText:s.rawText ?? s.text,
              startTime:s.startTime === '' ? null : Number(s.startTime), endTime:s.endTime === '' ? null : Number(s.endTime),
              sourceVideoId:s.sourceVideoId, evidenceSource:s.evidenceSource,
              evidence:{...cloneOverall(s.evidence || {}),sourceVideoId:s.sourceVideoId},
              reviewed:status === 'verified' && confirmed}));
            return {sourceVideoId:form.id,
              startTime:sentences.length ? Math.min(...sentences.map(s => s.startTime ?? NaN)) : null,
              endTime:sentences.length ? Math.max(...sentences.map(s => s.endTime ?? NaN)) : null, sentences};
          }),
          checkedRanges:form.checkedRanges.map(range => ({...cloneOverall(range),sourceVideoId:form.id}))};
        if (status === 'verified' || status === 'no-summary') {
          const hasMedia = Boolean(overallReviewMaterialUrl('audio') || overallReviewMaterialUrl('video'));
          body.verification = {method:textOnly || !hasMedia ? 'text-transcript' : 'original-media', confirmed:true};
        }
        const result = overallReviewContract(await readOverallReviewResponse(await fetch(overallReviewEndpoint(form.id), {
          method:'POST', headers:{'content-type':'application/json'}, body:JSON.stringify(body)})));
        form.expectedVersion = result.version;
        form.status = result.record.status || status;
        form.method = result.record.verification?.method || body.verification?.method || form.method;
        form.saved = true;
        form.confirmed = false;
        form.noSummaryConfirmed = false;
        form.textConfirmed = false;
        applyOverallReviewRecord(form, {...body, ...result.record});
        await refreshOverallReviewAfterSave();
        // 在核对页里发布/撤回后直接回清单；暂存草稿和刷新失败留下，方便继续改。
        if (!form.refreshFailed && overallReviewInline.value && status !== 'needs-verification') {
          publishedMessage = status === 'no-summary' ? '已保存：该店没有整店总结，已回到清单。'
            : status === 'verified' ? `已发布整店评价（${form.method === 'text-transcript' ? '据字幕核对' : '听辨核验'}），已回到清单。`
            : status === 'missing-media' ? '已标记缺少原媒体，已回到清单。' : '已撤回整店评价发布，已回到清单。';
        }
      } catch (error) {
        form.error = true; form.fields = error.fields || {};
        form.message = `${error.message}${error.conflict ? '；版本冲突，输入已保留。请复制修改内容后关闭并重新读取最新版本。' : '；未保存，输入已保留，可重试。'}`;
      } finally { form.saving = false; }
      if (publishedMessage) await returnToReviewList(publishedMessage);
    }
    async function cueOverallReviewAudio(sentence) {
      const form = overallReviewForm.value;
      if (!form || !overallReviewMaterialUrl('audio')) return;
      form.audioLoaded = true;
      form.mediaMessage = '';
      await nextTick();
      const audio = overallReviewAudio.value;
      const seek = () => { try { audio.currentTime = Math.max(0, Number(sentence.startTime) || 0);
        const playback = audio.play();
        if (playback?.catch) playback.catch(() => { form.mediaMessage = '已定位到片段开头，请点击音频播放器的播放键。'; });
      }
        catch { form.mediaMessage = '音频定位失败，请使用播放器或原视频时间链接。'; } };
      if (audio.readyState >= 1) seek();
      else { audio.addEventListener('loadedmetadata', seek, {once:true}); audio.load(); }
    }
    const toolbarCollapsed = ref(window.innerWidth < 720);
    const detailExpanded = ref(false);
    const draftOpen = ref(false);
    // 候选点（通常来自新视频/合集的待确认数据）默认不进入地图，正式地图
    // 只显示地址已核验的一视频一家店记录。需要人工复核时仍可手动打开。
    const showCandidates = ref(false);
    const draftForm = ref(null);
    const updating = ref(false);
    const batchAnalyzing = ref(false);
    const updateMessage = ref("");
    const updateError = ref(false);
    const copied = ref(false);
    const actionMessage = ref("");
    const analyzing = ref("");
    const saving = ref(false);
    const filters = reactive({ keyword: "", province: "", cuisine: "", rating: 0, price: "" });
    const lightbox = reactive({ open: false, src: "", scale: 1, x: 0, y: 0 });
    let map;
    let markerLayer;
    const markerIndex = new Map();
    const expansion = reactive(useStoreExpansion(() => map, filters, () => { selected.value = null; }));
    let pointerCache = new Map();
    let pinchDistance = 0;
    let hasFittedInitialView = false;
    const APP_VERSION = "food-map-analysis-20261218-62";
    const DATA_VERSION = APP_VERSION;

    const mapRestaurants = computed(() => showCandidates.value ? [...restaurants.value, ...candidateRestaurants.value] : restaurants.value);
    const provinces = computed(() => [...new Set([...mapRestaurants.value, ...expansion.mapStores].map((item) => item.province).filter(Boolean))].sort((a, b) => a.localeCompare(b, "zh-Hans-CN")));
    const cuisines = computed(() => [...new Set(mapRestaurants.value.map((item) => item.cuisine).filter(Boolean))].sort((a, b) => a.localeCompare(b, "zh-Hans-CN")));
    const canUseUpdateApi = computed(() => window.location.hostname === "localhost" || window.location.hostname === "127.0.0.1");
    const localServiceReady = computed(() => canUseUpdateApi.value && serviceStatus.value.state === "ready");
    const pendingDishCount = computed(() => {
      // The work list tracks human completion, including old drafts awaiting new
      // rules. A rule upgrade must not make those stores disappear from its count.
      return Number(dishBackfill.value?.reviewCounts?.pending ?? 0);
    });
    const selectedBackfillRow = computed(() => dishBackfill.value?.restaurants?.find((row) => row.id === selected.value?.sourceVideoId) || null);
    const selectedDishSummary = computed(() => {
      const row = selectedBackfillRow.value;
      if (selected.value?.dishes?.length) {
        const verified = selected.value.dishes.filter((dish) => dish.verificationStatus === "verified").length;
        return verified === selected.value.dishes.length ? verified + " 道已核验菜品" : selected.value.dishes.length + " 道菜待人工核对";
      }
      if (row?.candidates) return "有 " + row.candidates + " 个有效候选待核对";
      if (row?.staleCandidates) return "旧分析有 " + row.staleCandidates + " 个候选线索，需重新分析";
      if (row?.status === "no-evidence") return "已标记暂无足够证据";
      return "菜品待补全";
    });

    // 正式店铺的地图缩略图必须来自对应 B 站视频封面。旧数据里曾混入远程
    // 图片地址或菜品截图，统一在载入时规范化，避免部署/缓存后再次出现错图。
    function normalizeRestaurant(item) {
      const restaurant = { ...(item || {}) };
      restaurant.dishes = Array.isArray(restaurant.dishes) ? restaurant.dishes : [];
      if (restaurant.sourceVideoId && (!restaurant.coverImage || restaurant.coverImage.startsWith("assets/images/covers/"))) {
        // Keep a tiny version query so Netlify/手机浏览器不会继续复用旧封面缓存。
        restaurant.coverImage = `assets/images/covers/${restaurant.sourceVideoId}.jpg?v=${DATA_VERSION}`;
      }
      return restaurant;
    }

    function inferVideoFields(title) {
      const clean = String(title || "").replace(/\s+/g, " ").trim();
      const priceMatch = clean.match(/¥\s*\*?\s*([0-9]+(?:\.[0-9]+)?)(?!\s*瓶)/);
      const beforePrice = clean.split("¥")[0].trim();
      const titlePrefix = beforePrice.replace(/^(广西|中国大陆)[.·]?/, "").trim();
      const cityToken = titlePrefix.split(/[.·]/)[0].trim();
      const aliases = regions.value.aliases || {};
      const token = aliases[cityToken] ? cityToken : Object.keys(aliases).find((item) => titlePrefix.startsWith(item)) || "";
      const choices = Array.isArray(aliases[token]) ? aliases[token] : [];
      const provinceNames = [...new Set(choices.map((item) => item.province).filter(Boolean))];
      const cityNames = [...new Set(choices.map((item) => item.city).filter(Boolean))];
      const province = provinceNames.length === 1 ? provinceNames[0] : "";
      const city = cityNames.length === 1 ? cityNames[0] : "";
      const name = titlePrefix.replace(/^[^.·]+[.·]/, "").replace(/厨子探店$/, "").trim() || titlePrefix;
      return {
        name: name || clean,
        province,
        city,
        totalSpendCandidate: priceMatch ? Number(priceMatch[1]) : null,
        note: `标题地点候选：${cityToken || "未识别"}；标题金额${priceMatch ? ` ¥${priceMatch[1]} 仅供总消费核对` : "未标注"}，不会自动作为人均。`
      };
    }

    const filteredBackfillRows = computed(() => {
      const rows = dishBackfill.value?.restaurants || [];
      const needle = dishBackfillQuery.value.trim().toLocaleLowerCase();
      const priority = { analyzing: 0, "awaiting-verification": 1, "dishes-needs-review": 2, "needs-analysis": 3, failed: 4, "no-evidence": 5, verified: 6 };
      // 这里只做搜索与排序；待核对／已核对的分栏在 pendingBackfillRows／completedBackfillRows 里拆。
      return rows.filter((row) => !needle || [row.name, row.title, row.status].join(" ").toLocaleLowerCase().includes(needle))
        .sort((a, b) => (priority[a.status] ?? 9) - (priority[b.status] ?? 9) || Number(b.staleCandidates || 0) - Number(a.staleCandidates || 0) || a.name.localeCompare(b.name, "zh-Hans-CN"));
    });

    // 清单里顺带显示整店评价状态，避免为了看进度再回地图点店铺。
    function overallReviewRowLabel(row) {
      const store = restaurants.value.find((item) => item.sourceVideoId === row?.id);
      return overallReviewStatusLabel(store?.overallReviewStatus || store?.overallReview?.status || "needs-verification", store?.overallReview?.verification?.method);
    }

    // 两个列表：待核对（默认）与已核对店铺。点「完成全部核对」确认后，店铺从前者移入后者，
    // 计数实时跟着变；已核对的店可以“恢复核对”移回待核对。
    const backfillView = ref("pending");
    const completeConfirm = ref(null);
    const completeConfirmButton = ref(null);
    const backfillCounts = computed(() => {
      const rows = dishBackfill.value?.restaurants || [];
      const done = rows.filter((row) => row.reviewState === "completed").length;
      return { total: rows.length, done, pending: rows.length - done };
    });
    const pendingBackfillRows = computed(() => filteredBackfillRows.value.filter((row) => row.reviewState !== "completed"));
    const completedBackfillRows = computed(() => filteredBackfillRows.value
      .filter((row) => row.reviewState === "completed")
      .sort((a, b) => String(b.reviewProgress?.completedAt || "").localeCompare(String(a.reviewProgress?.completedAt || ""))
        || String(a.name || "").localeCompare(String(b.name || ""), "zh-Hans-CN")));
    const visibleBackfillRows = computed(() => backfillView.value === "done" ? completedBackfillRows.value : pendingBackfillRows.value);
    function askCompleteAllReviews(row) {
      if (!row || row.reviewState === "completed" || saving.value) return;
      completeConfirm.value = { row };
      nextTick(() => completeConfirmButton.value?.focus({ preventScroll: true }));
    }
    function cancelCompleteAllReviews() {
      completeConfirm.value = null;
    }
    async function confirmCompleteAllReviews() {
      const row = completeConfirm.value?.row;
      if (!row) return;
      completeConfirm.value = null;
      if (await setReviewState(row, "completed") === false) return;
      actionMessage.value = `已把「${row.name}」移入「已核对店铺」，还剩 ${backfillCounts.value.pending} 家未核对。`;
    }

    const filteredRestaurants = computed(() => mapRestaurants.value.filter((item) => {
      const keyword = filters.keyword.toLowerCase();
      const searchable = [item.name, item.address, item.city, item.province, item.cuisine, ...item.dishes.map((dish) => dish.name)].join(" ").toLowerCase();
      if (keyword && !searchable.includes(keyword)) return false;
      if (filters.province && item.province !== filters.province) return false;
      if (filters.cuisine && item.cuisine !== filters.cuisine) return false;
      if (filters.rating && item.rating < filters.rating) return false;
      if (filters.price) {
        if (item.averagePrice == null || item.averagePrice === "" || !Number.isFinite(Number(item.averagePrice))) return false;
        const [minimum, maximum] = filters.price.split("-").map(Number);
        if (item.averagePrice < minimum || item.averagePrice > maximum) return false;
      }
      return true;
    }));

    function markerSize() {
      if (!map) return { width: 68, height: 38 };
      const width = Math.round(Math.min(96, Math.max(58, 46 + map.getZoom() * 2.8)));
      return { width, height: Math.round(width * 607 / 1080) };
    }

    function markerIcon(restaurant, dimensions) {
      const candidateClass = restaurant.approximateLocation ? " candidate-marker" : "";
      const activeClass = selected.value?.id === restaurant.id ? " active" : "";
      const cover = String(restaurant.coverImage || "").replace(/"/g, "&quot;");
      const name = String(restaurant.name || "店铺").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
      const width = dimensions.width;
      const height = dimensions.height;
      return L.divIcon({
        className: "marker-wrapper",
        html: `<div class="food-marker${candidateClass}${activeClass}" style="width:${width}px;height:${height}px"><img src="${cover}" alt="${name}"><span class="cover-badge">B站封面</span></div>`,
        iconSize: [width, height],
        iconAnchor: [width / 2, height / 2]
      });
    }

    function updateMarkerIcons() {
      if (!markerLayer || !map) return;
      const dimensions = markerSize();
      for (const entry of markerIndex.values()) {
        entry.marker.setIcon(markerIcon(entry.restaurant, dimensions));
      }
    }

    function renderMarkers() {
      if (!markerLayer) return;
      const dimensions = markerSize();
      const desired = new Map();
      for (const restaurant of filteredRestaurants.value) {
        const point = restaurant?.id && restaurantMapPoint(restaurant);
        if (point) desired.set(restaurant.id, { restaurant, point });
      }

      // 增量更新图层，不再在筛选/数据响应时 clearLayers()。旧实现清空后
      // 重新建点，在快速缩放或拖动期间可能留下空图层，表现为只剩几个点。
      for (const [id, entry] of markerIndex) {
        if (!desired.has(id)) {
          markerLayer.removeLayer(entry.marker);
          markerIndex.delete(id);
        }
      }
      for (const [id, { restaurant, point }] of desired) {
        const existing = markerIndex.get(id);
        if (existing) {
          existing.restaurant = restaurant;
          existing.marker.setLatLng(point);
          existing.marker.setIcon(markerIcon(restaurant, dimensions));
          continue;
        }
        const marker = L.marker(point, {
          riseOnHover: true,
          icon: markerIcon(restaurant, dimensions)
        });
        marker.bindTooltip(restaurant.name, { direction: "top", className: "leaflet-tooltip-food", offset: [0, -dimensions.height / 2] });
        const entry = { restaurant, marker };
        marker.on("click", () => {
          const current = entry.restaurant;
          expansion.selected = null;
          selected.value = current;
          copied.value = false;
          map.panTo(marker.getLatLng(), { animate: true });
          updateMarkerIcons();
        });
        marker.addTo(markerLayer);
        markerIndex.set(id, entry);
      }
    }

    function zoomToSelected(zoomLevel = 17) {
      if (!selected.value || !map) return;
      const point = restaurantMapPoint(selected.value);
      if (point) map.flyTo(point, zoomLevel, { duration: 0.8 });
    }

    function fitRestaurants() {
      const points = filteredRestaurants.value.map(restaurantMapPoint).filter(Boolean);
      if (points.length) map.fitBounds(L.latLngBounds(points).pad(0.22), { maxZoom: 9 });
    }

    async function loadData() {
      const [restaurantResponse, candidateResponse, pendingResponse, analysisResponse, regionResponse] = await Promise.all([
        fetch(`./data/restaurants.json?v=${DATA_VERSION}`, { cache: "no-store" }),
        fetch(`./data/candidate-restaurants.json?v=${DATA_VERSION}`, { cache: "no-store" }),
        fetch(`./data/pending-videos.json?v=${DATA_VERSION}`, { cache: "no-store" }),
        fetch(`./data/analysis-index.json?v=${DATA_VERSION}`, { cache: "no-store" }),
        fetch(`./data/regions.json?v=${DATA_VERSION}`, { cache: "no-store" })
      ]);
      const restaurantData = await restaurantResponse.json();
      const candidateData = candidateResponse.ok ? await candidateResponse.json() : [];
      restaurants.value = Array.isArray(restaurantData) ? restaurantData.map(normalizeRestaurant) : [];
      candidateRestaurants.value = Array.isArray(candidateData)
        ? candidateData.map(item => normalizeRestaurant({ ...item, previewCandidate: true }))
        : [];
      const pending = await pendingResponse.json();
      pendingVideos.value = pending.videos || [];
      analysisIndex.value = analysisResponse.ok ? (await analysisResponse.json()) : {};
      regions.value = regionResponse.ok ? await regionResponse.json() : { aliases: {} };
      renderMarkers();
      if (!hasFittedInitialView) {
        fitRestaurants();
        hasFittedInitialView = true;
      }
    }

    async function refreshPendingAnalysisIndex() {
      const signature = analysisCapabilities.value;
      if (!canUseUpdateApi.value || !signature?.analysisFingerprint) return;
      const next = { ...analysisIndex.value };
      for (const video of pendingVideos.value) delete next[video.id];
      const results = await Promise.all(pendingVideos.value.map(async (video) => {
        try {
          const response = await fetch("./analysis-results/" + encodeURIComponent(video.id) + ".json", { cache: "no-store" });
          if (!response.ok) return null;
          const result = await response.json();
          if (result.analysisVersion !== signature.analysisVersion || result.analysisFingerprint !== signature.analysisFingerprint) return null;
          return [video.id, {
            title: result.video?.title || video.title,
            dishes: (result.dishCandidates || []).length,
            stores: (result.storeCandidates || []).length,
            status: result.analysisComplete ? "completed" : "partial",
            transcript: result.transcript?.status || "unknown",
            error: (result.warnings || []).join("; ")
          }];
        } catch {
          return null;
        }
      }));
      for (const entry of results) if (entry) next[entry[0]] = entry[1];
      analysisIndex.value = next;
    }

    function resetFilters() {
      filters.keyword = "";
      filters.province = "";
      filters.cuisine = "";
      filters.rating = 0;
      filters.price = "";
    }

    function directRouteUrl(restaurant) {
      if (restaurant.approximateLocation || restaurant.coordinatePrecision === "building") return null;
      if (restaurant.mapRouteUrl) return restaurant.mapRouteUrl;
      if (String(restaurant.coordinateSystem || "").toLowerCase().replace(/-/g, "") !== "gcj02") return null;
      const target = `${restaurant.longitude},${restaurant.latitude},${restaurant.name}`;
      return `https://uri.amap.com/navigation?to=${encodeURIComponent(target)}&mode=car&policy=1&src=food-map&coordinate=gaode`;
    }

    function amapSearchUrl(restaurant) {
      const keyword = [restaurant.province, restaurant.city, restaurant.name, restaurant.address].filter(Boolean).join(" ");
      return `https://www.amap.com/search?query=${encodeURIComponent(keyword)}`;
    }

    async function copyAddress(address) {
      try {
        await navigator.clipboard.writeText(address);
      } catch {
        const input = document.createElement("textarea");
        input.value = address;
        document.body.appendChild(input);
        input.select();
        document.execCommand("copy");
        input.remove();
      }
      copied.value = true;
      setTimeout(() => copied.value = false, 1600);
    }

    function openImage(source) {
      lightbox.open = true;
      lightbox.src = source;
      lightbox.scale = 1;
      lightbox.x = 0;
      lightbox.y = 0;
    }

    function closeLightbox(event) {
      if (event && (event.target.tagName === "IMG" || event.target.closest("header"))) return;
      lightbox.open = false;
    }

    function zoomImage(delta) {
      lightbox.scale = Math.min(5, Math.max(0.4, lightbox.scale + delta));
    }

    function lightboxWheel(event) {
      zoomImage(event.deltaY > 0 ? -0.1 : 0.1);
    }

    function lightboxPointerDown(event) {
      if (event.target.closest("header")) return;
      pointerCache.set(event.pointerId, { x: event.clientX, y: event.clientY });
      if (pointerCache.size === 2) {
        const values = [...pointerCache.values()];
        pinchDistance = Math.hypot(values[0].x - values[1].x, values[0].y - values[1].y);
      }
    }

    function lightboxPointerMove(event) {
      if (!pointerCache.has(event.pointerId)) return;
      const previous = pointerCache.get(event.pointerId);
      pointerCache.set(event.pointerId, { x: event.clientX, y: event.clientY });
      if (pointerCache.size === 1) {
        lightbox.x += event.clientX - previous.x;
        lightbox.y += event.clientY - previous.y;
      } else if (pointerCache.size === 2) {
        const values = [...pointerCache.values()];
        const distance = Math.hypot(values[0].x - values[1].x, values[0].y - values[1].y);
        if (pinchDistance) lightbox.scale = Math.min(5, Math.max(0.4, lightbox.scale * distance / pinchDistance));
        pinchDistance = distance;
      }
    }

    function lightboxPointerUp(event) {
      pointerCache.delete(event.pointerId);
      pinchDistance = 0;
    }

    const wait = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

    async function parseApiResponse(response, fallback) {
      let result;
      try { result = await response.json(); } catch { result = {}; }
      if (!response.ok) {
        if (response.status === 404) throw new Error("当前连接的服务缺少此接口，请关闭旧服务后重新启动美食地图。");
        throw new Error(result.error || fallback);
      }
      return result;
    }

    function requireAnalysisJob(result, label) {
      if (!result?.job || typeof result.job.id !== "string" || !/^[0-9a-f]{32}$/.test(result.job.id)) {
        throw new Error(result?.error || label + "接口没有返回有效任务编号。当前页面可能连接到旧版服务，请重新启动美食地图。");
      }
      return result.job;
    }

    async function verifyLocalService() {
      if (!canUseUpdateApi.value) {
        serviceStatus.value = { state: "remote", message: "本地视频分析和菜品核对需要启动电脑上的美食地图服务。" };
        return false;
      }
      try {
        const response = await fetch("/api/health", { cache: "no-store" });
        const result = await response.json().catch(() => ({}));
        if (response.status === 404 || !response.ok || result.appVersion !== APP_VERSION || result.analysisApi !== true) {
          serviceStatus.value = { state: "outdated", message: "当前页面连接的是旧服务，请关闭旧服务后重新启动美食地图。" };
          return false;
        }
        serviceStatus.value = { state: "ready", message: "本机分析服务已就绪（端口 " + result.port + "）。", port: result.port };
        return true;
      } catch (error) {
        serviceStatus.value = { state: "failed", message: "无法连接本机分析服务：" + error.message + "。请双击“美食地图”重新启动。" };
        return false;
      }
    }

    async function pollAnalysisJob(jobId) {
      let previousResults = -1;
      while (true) {
        const response = await fetch(`/api/analysis-jobs/${encodeURIComponent(jobId)}`, { cache: "no-store" });
        const state = await response.json();
        if (!response.ok) throw new Error(state.error || "读取分析进度失败");
        analysisJob.value = state;
        if (["pending-videos", "single-video"].includes(state.kind) && Array.isArray(state.results)) {
          const next = { ...analysisIndex.value };
          for (const item of state.results) {
            next[item.id] = { ...(next[item.id] || {}), dishes: item.dishes || 0, stores: item.stores || 0, status: item.status, error: item.error || "" };
          }
          analysisIndex.value = next;
        }
        if (state.kind === "dish-backfill" && state.results?.length !== previousResults) {
          previousResults = state.results?.length || 0;
          void refreshDishBackfill().catch(() => {});
        }
        if (["completed", "partial", "failed", "cancelled", "interrupted"].includes(state.status)) return state;
        await wait(1200);
      }
    }

    async function cancelAnalysisJob() {
      if (!analysisJob.value?.id) return;
      await fetch(`/api/analysis-jobs/${encodeURIComponent(analysisJob.value.id)}/cancel`, jsonPost());
      analysisJob.value = await pollAnalysisJob(analysisJob.value.id);
    }

    async function refreshAnalysisCapabilities() {
      if (!canUseUpdateApi.value) return;
      try {
        if (!localServiceReady.value && !(await verifyLocalService())) return;
        const response = await fetch("/api/analysis-capabilities", { cache: "no-store" });
        const result = await parseApiResponse(response, "读取本机分析环境失败");
        analysisCapabilities.value = result;
        if (!whisperModelPath.value) whisperModelPath.value = result.speech.modelPath || "";
        void refreshBilibiliAuth();
      } catch (error) {
        serviceStatus.value = { state: "failed", message: error.message };
      }
    }

    async function refreshBilibiliAuth(force = false) {
      try {
        const response = await fetch(`/api/bilibili/auth-status${force ? "?refresh=1" : ""}`, { cache: "no-store" });
        bilibiliAuth.value = await parseApiResponse(response, "检测 B 站登录状态失败");
      } catch (error) {
        bilibiliAuth.value = { status: "unknown", message: error.message };
      }
    }

    function markDraftField(field) {
      if (draftForm.value && !draftForm.value.editedFields.includes(field)) draftForm.value.editedFields.push(field);
    }

    async function saveWhisperModelPath() {
      try {
        const response = await fetch("/api/analysis-model", {
          method: "POST", headers: { "content-type": "application/json" },
          body: JSON.stringify({ whisperModelPath: whisperModelPath.value })
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "无法保存模型位置");
        analysisCapabilities.value = result;
        actionMessage.value = result.speech.ready ? "Whisper 本地模型已就绪。" : "模型位置已保存，但尚未发现完整模型文件。";
      } catch (error) {
        actionMessage.value = error.message;
      }
    }

    async function downloadWhisperBase() {
      try {
        const response = await fetch("/api/analysis-model/download", jsonPost());
        const result = await parseApiResponse(response, "无法准备 Whisper 模型");
        if (result.ready) {
          await refreshAnalysisCapabilities();
          actionMessage.value = result.message;
          return;
        }
        const job = requireAnalysisJob(result, "Whisper 模型准备");
        analysisJob.value = job;
        actionMessage.value = "Whisper base 将下载并在 SHA-256 校验通过后启用；音频仍只在本机处理。";
        void pollAnalysisJob(job.id).then(async (state) => {
          await refreshAnalysisCapabilities();
          await refreshDishBackfill();
          actionMessage.value = state.status === "completed" ? "Whisper base 已准备好，可重新分析此前失败的视频。" : state.message;
        }).catch((error) => actionMessage.value = error.message);
      } catch (error) {
        actionMessage.value = error.message;
      }
    }

    async function refreshDishBackfill() {
      if (!canUseUpdateApi.value) return;
      dishBackfillLoading.value = true;
      try {
        if (!localServiceReady.value && !(await verifyLocalService())) throw new Error(serviceStatus.value.message);
        const response = await fetch("/api/dishes/backfill", { cache: "no-store" });
        const result = await parseApiResponse(response, "读取菜品核对列表失败");
        if (result.appVersion !== APP_VERSION) {
          serviceStatus.value = { state: "outdated", message: "当前页面连接的是旧服务，请关闭旧服务后重新启动美食地图。" };
          throw new Error(serviceStatus.value.message);
        }
        dishBackfill.value = result;
        dishBackfillError.value = "";
        return result;
      } finally {
        dishBackfillLoading.value = false;
      }
    }

    async function openDishBackfill(videoId = "", mode = "list") {
      draftOpen.value = false;
      dishBackfillOpen.value = true;
      backfillView.value = "pending";
      dishBackfillError.value = "";
      actionMessage.value = "";
      try {
        await Promise.all([refreshDishBackfill(), refreshAnalysisCapabilities()]);
        const response = await fetch("/api/analysis-jobs", { cache: "no-store" });
        const active = await parseApiResponse(response, "读取分析任务失败");
        analysisJob.value = (active.jobs || []).find((job) => ["queued", "running", "cancelling"].includes(job.status)) || analysisJob.value;
        if (analysisJob.value?.id && ["queued", "running", "cancelling"].includes(analysisJob.value.status)) {
          void pollAnalysisJob(analysisJob.value.id).then(refreshDishBackfill).catch((error) => actionMessage.value = error.message);
        }
        if (videoId) {
          const row = dishBackfill.value?.restaurants?.find((item) => item.id === videoId);
          if (!row) throw new Error("核对列表中找不到这家店，请刷新页面重试。");
          if (mode !== "overall") dishBackfillQuery.value = row.name;
          if (mode === "fill" && ["needs-analysis", "failed"].includes(row.status)) await analyzeBackfillStore(row, true);
          else if (mode === "overall") await openRowOverallReview(row);
          else await openDishReview(row);
        }
      } catch (error) {
        dishBackfillError.value = error.message;
        actionMessage.value = error.message;
      }
    }

    async function openDishBackfillForSelected(mode) {
      if (selected.value?.sourceVideoId) await openDishBackfill(selected.value.sourceVideoId, mode);
    }

    async function startDishBackfill() {
      if (!canUseUpdateApi.value) return;
      try {
        const response = await fetch("/api/dishes/backfill", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ limit: 3 }) });
        const result = await parseApiResponse(response, "无法开始菜品分析");
        const job = requireAnalysisJob(result, "菜品补全");
        analysisJob.value = job;
        actionMessage.value = "已将 " + result.target + " 家待补全店铺加入本机队列；识别完成后仍需逐道人工确认。";
        void pollAnalysisJob(job.id).then(refreshDishBackfill).catch((error) => actionMessage.value = error.message);
      } catch (error) {
        actionMessage.value = error.message;
      }
    }

    async function resumeAnalysisJob() {
      if (!analysisJob.value?.id) return;
      const response = await fetch(`/api/analysis-jobs/${encodeURIComponent(analysisJob.value.id)}/resume`, jsonPost());
      const state = await parseApiResponse(response, "任务无法继续");
      if (!state.id) throw new Error("服务没有返回有效任务编号，请重新启动美食地图。");
      analysisJob.value = state;
      const tracksPendingVideos = ["pending-videos", "single-video"].includes(state.kind);
      if (tracksPendingVideos) batchAnalyzing.value = true;
      void pollAnalysisJob(state.id).then(refreshDishBackfill).catch((error) => actionMessage.value = error.message).finally(() => {
        if (tracksPendingVideos) batchAnalyzing.value = false;
      });
    }

    function dishStatusLabel(status) {
      return ({
        "needs-analysis": "待分析",
        "needs-rule-review": "已扫描，规则待复核",
        "awaiting-verification": "待人工核对",
      "dishes-needs-review": "已有菜品待复核",
      analyzing: "分析中",
        "no-evidence": "暂无足够证据",
        "analyzed-no-candidates": "已扫全片，无可靠候选",
        failed: "处理失败",
        verified: "已核验"
      })[status] || "待整理";
    }

    async function analyzeBackfillStore(row, openReviewAfter = false) {
      if (!row?.id || analyzing.value) return;
      analyzing.value = row.id;
      actionMessage.value = "正在排队分析这家店的视频。";
      try {
        const response = await fetch("/api/analyze", {
          method: "POST", headers: { "content-type": "application/json" },
          body: JSON.stringify({ force: true, video: { id: row.id, title: row.title, url: row.videoUrl, cover: row.cover } })
        });
        const created = await parseApiResponse(response, "无法开始分析");
        const job = requireAnalysisJob(created, "单店分析");
        analysisJob.value = job;
        const state = await pollAnalysisJob(job.id);
        const resultResponse = await fetch(`./analysis-results/${encodeURIComponent(row.id)}.json`, { cache: "no-store" });
        if (resultResponse.ok) {
          const result = await resultResponse.json();
          const assetReport = await loadAnalysisAssets(row.id);
          const availableImages = new Set(assetReport.availableImages || []);
          const frameImages = (result.screenshots || []).map(normalizeAnalysisImagePath).filter((image) => availableImages.has(image));
          if (dishReviewForm.value?.restaurant?.sourceVideoId === row.id) {
            dishReviewForm.value.candidates = mergeReviewRows((result.dishCandidates || []).filter((item) => item.evidenceSource !== "comment" && item.confidence !== "comment").map((item) => candidateToReviewRow(item, frameImages, availableImages, result.frameTimes || {}, FoodMapPrices.context(result, restaurant))));
            dishReviewForm.value.frameImages = frameImages;
            dishReviewForm.value.analysisAssetsWarning = analysisAssetsWarning(assetReport);
          }
        }
        await refreshDishBackfill();
        if (openReviewAfter) {
          const updatedRow = dishBackfill.value?.restaurants?.find((item) => item.id === row.id) || row;
          await openDishReview(updatedRow);
        }
        actionMessage.value = state.message || "分析处理完成；候选内容仍需逐道核对。";
      } catch (error) {
        actionMessage.value = error.message;
      } finally {
        analyzing.value = "";
      }
    }

    async function loadAnalysisAssets(videoId) {
      try {
        const response = await fetch(`/api/analysis-assets/${encodeURIComponent(videoId)}`, { cache: "no-store" });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || `HTTP ${response.status}`);
        return result;
      } catch (error) {
        return { availableImages: [], error: error.message };
      }
    }

    function analysisAssetsWarning(report) {
      if (report.error) return `无法校验本机分析图片，已隐藏自动候选图片（${report.error}）。请重启最新版地图服务后重试。`;
      const missing = Number(report.missingScreenshots || 0) + Number(report.missingCandidateImages || 0) + Number(report.missingContextImages || 0);
      return missing ? `这条视频有 ${missing} 个旧分析图片文件已缺失，相关预览已隐藏。候选文字仅作线索；没有可读菜品画面时不能确认入图。` : "";
    }

    function normalizeAnalysisImagePath(image) {
      return String(image || "").replace(/%5C/gi, "/").replace(/\\/g, "/");
    }

    function dishVariantParts(name) {
      const normalized = String(name || "").normalize("NFKC").trim();
      const patterns = [
        /[（(]\s*(小份|大份|半份|整份|单人|双人|一人|两人|半只|整只|一斤半|半斤|一斤|每斤|每份)\s*[）)]$/i,
        /(小份|大份|半份|整份|单人|双人|一人|两人|半只|整只|一斤半|半斤|一斤|每斤|每份)$/i,
        /([一二两三四五六七八九十百0-9]+(?:斤|克|只|个|份))$/i
      ];
      for (const pattern of patterns) {
        const match = normalized.match(pattern);
        if (match) return { base: normalized.slice(0, match.index).trim(), variant: match[0].replace(/[（）()]/g, "").trim() };
      }
      return { base: normalized, variant: "" };
    }

    function reviewDishKey(item) {
      const parts = dishVariantParts(item?.name || "");
      const normalize = (value) => String(value || "").toLocaleLowerCase().replace(/[\s，。！？：:、（）()【】[\]{}·•/\\_\-]+/g, "");
      return `${normalize(parts.base)}|${normalize(item?.variant || parts.variant)}`;
    }

    function mergeReviewRows(rows) {
      const grouped = new Map();
      for (const row of rows || []) {
        if (!row || !String(row.name || "").trim()) continue;
        const key = `${reviewDishKey(row)}|${row.priceCurrency || ""}`;
        if (!grouped.has(key)) {
          grouped.set(key, {
            ...row,
            dedupKey: key,
            evidence: row.evidence || "",
            evidenceList: row.evidence ? [row.evidence] : [],
            images: [...new Set(row.images || [])],
            observations: [...(row.observations || [])],
            priceObservations: [...(row.priceObservations || [])],
            ocrNameAlternatives: [...(row.ocrNameAlternatives || [])],
            sourceLabels: row.evidenceSource ? [row.evidenceSource] : [],
            selected: Boolean(row.selected),
            priceConflict: Boolean(row.priceConflict),
          });
          continue;
        }
        const merged = grouped.get(key);
        merged.contextUncertain = Boolean(merged.contextUncertain && row.contextUncertain);
        merged.selected = merged.selected || Boolean(row.selected);
        merged.autoSelectable = merged.reviewTier !== "clue" && row.reviewTier !== "clue" && Boolean(merged.autoSelectable || row.autoSelectable);
        merged.ocrNameConflict = Boolean(merged.ocrNameConflict || row.ocrNameConflict);
        if (merged.ocrNameConflict) merged.autoSelectable = false;
        merged.images = [...new Set([...merged.images, ...(row.images || [])])];
        merged.allImages = [...new Set([...(merged.allImages || merged.images), ...(row.allImages || row.images || [])])].slice(0, 12);
        merged.hasMoreImageChoices = merged.allImages.length > merged.images.length;
        merged.imageCandidates = [...new Map([...(merged.imageCandidates || []), ...(row.imageCandidates || [])].map((entry) => [entry.image, entry])).values()];
        merged.imageTimes = { ...(merged.imageTimes || {}), ...(row.imageTimes || {}) };
        merged.observations = [...merged.observations, ...(row.observations || [])];
        merged.priceObservations = [...new Map([...(merged.priceObservations || []), ...(row.priceObservations || [])].map((entry) => [`${entry.currency}|${entry.price}|${entry.evidence}|${entry.source}|${entry.time}`, entry])).values()];
        merged.ocrNameAlternatives = [...new Map([...(merged.ocrNameAlternatives || []), ...(row.ocrNameAlternatives || [])].map((entry) => [entry.name, entry])).values()];
        if (row.evidence && !merged.evidenceList.includes(row.evidence)) merged.evidenceList.push(row.evidence);
        if (row.evidenceSource && !merged.sourceLabels.includes(row.evidenceSource)) merged.sourceLabels.push(row.evidenceSource);
        if (row.priceConflict || row.priceStatus === "conflict") {
          merged.price = "";
          merged.priceConflict = true;
          merged.priceStatus = "conflict";
        }
        if ((merged.price === "" || merged.price === null || merged.price === undefined) && row.price !== "" && row.price !== null && row.price !== undefined) {
          merged.price = row.price;
          merged.priceEvidence = row.priceEvidence || merged.priceEvidence;
        } else if (merged.price !== "" && merged.price !== null && row.price !== "" && row.price !== null && Number(merged.price) !== Number(row.price)) {
          merged.price = "";
          merged.priceConflict = true;
          merged.priceStatus = "conflict";
          merged.priceEvidence = [merged.priceEvidence, row.priceEvidence].filter(Boolean).join("；");
        }
        if (!merged.priceConflict && row.priceStatus === "known" && row.price !== "" && row.price !== null && row.price !== undefined) merged.priceStatus = "known";
        if (row.priceStatus === "not_mentioned" && row.priceReviewConfirmed && !["known", "conflict"].includes(merged.priceStatus)) {
          merged.priceStatus = "not_mentioned";
          merged.priceReviewConfirmed = true;
        }
        if (!merged.image && row.image) merged.image = row.image;
        if (!merged.sourceTime && row.sourceTime !== "") merged.sourceTime = row.sourceTime;
        if (!merged.description && row.description) merged.description = row.description;
      }
      return [...grouped.values()].map((row) => ({
        ...row,
        evidence: row.evidenceList.slice(0, 6).join("；"),
        evidenceSource: row.sourceLabels.join("+") || row.evidenceSource || "speech",
        observationCount: row.observations.length || row.evidenceList.length,
      }));
    }

    function mergeAnalysisCandidates(items) {
      const rows = (items || []).map((item) => ({
        ...item,
        evidence: Array.isArray(item.evidence) ? item.evidence.join("；") : (item.evidence || ""),
        images: [item.image].filter(Boolean),
        selected: item.selected !== false,
        autoSelectable: item.autoSelectable !== false && !item.ocrNameConflict && !String(item.evidenceSource || "speech").split("+").every((source) => source === "speech")
      }));
      return mergeReviewRows(rows).map((row) => ({
        ...row,
        evidence: row.evidence ? [row.evidence] : [],
        imageUnavailable: Boolean(row.imageUnavailable && !row.images.length),
        selected: row.autoSelectable === false ? false : row.selected
      }));
    }

    function dishEvidenceLabel(source) {
      const labels = String(source || "speech").split("+").map((item) => ({
        "bilibili-subtitle": "B站字幕",
        "audit-frame-transcription": "原图文字复读（待核对）",
        ocr: "烧录字幕 OCR",
        speech: "Whisper语音",
        existing: "已有记录",
        manual: "人工补充"
      }[item] || item));
      return [...new Set(labels)].join("、");
    }

    function candidateToReviewRow(item, frameImages = [], availableImages = null, frameTimes = {}, priceContext = null) {
      const priceSuggestion = priceContext ? FoodMapPrices.suggest(item, priceContext) : null;
      if (priceSuggestion) item = { ...item, ...priceSuggestion };
      const evidence = Array.isArray(item.evidence) ? item.evidence : [item.evidence || ""];
      const sourceTime = item.sourceTime !== null && item.sourceTime !== undefined && item.sourceTime !== "" && Number.isFinite(Number(item.sourceTime)) ? Number(item.sourceTime) : "";
      const normalize = normalizeAnalysisImagePath;
      const isAvailable = (image) => Boolean(image) && (!availableImages || availableImages.has(normalize(image)));
      const needsPresentation = item.imageSelection?.status === "needs-presentation";
      const candidateImage = needsPresentation ? "" : normalize(item.image);
      const nearbyFrames = item.imageSelection || sourceTime === "" ? [] : frameImages.map(normalize).filter(isAvailable).map((image) => {
        if (Number.isFinite(frameTimes[image])) return { image, time: frameTimes[image] };
        const match = String(image).match(/frame-(\d{6})\./i);
        return match ? { image, time: (Number(match[1]) - 1) * 3 } : null;
      }).filter((item) => item && Math.abs(item.time - sourceTime) <= 12).sort((a, b) => Math.abs(a.time - sourceTime) - Math.abs(b.time - sourceTime)).slice(0, 5).map((item) => item.image);
      const contextImages = needsPresentation ? [] : (Array.isArray(item.contextImages) ? item.contextImages : []).map(normalize).filter(isAvailable);
      const structuredImages = needsPresentation ? [] : (Array.isArray(item.imageCandidates) ? item.imageCandidates : []).map((entry) => typeof entry === "string" ? { image: normalize(entry), time: sourceTime, relation: "candidate" } : { ...entry, image: normalize(entry.image) }).filter((entry) => isAvailable(entry.image));
      const allImages = [...new Set([candidateImage, ...structuredImages.map((entry) => entry.image), ...contextImages, ...nearbyFrames].filter(isAvailable))].slice(0, 12);
      const images = allImages.slice(0, 6);
      const priceObservations = Array.isArray(item.priceObservations)
        ? [...new Map(item.priceObservations.map((entry) => [`${entry.currency}|${entry.price}|${entry.evidence}|${entry.source}|${entry.time}`, entry])).values()]
        : [];
      return {
        selected: false,
        name: item.name || "",
        baseName: item.baseName || item.name || "",
        variant: item.variant || "",
        dedupKey: item.dedupKey || "",
        candidateId: item.candidateId || "",
        priceCurrency: item.priceCurrency || "", priceBasis: item.priceBasis || "",
        priceCurrencyEvidence: item.priceCurrencyEvidence || [], priceHint: item.priceHint || "",
        priceSuggestion, uiErrors: {},
        price: item.price ?? "",
        priceStatus: item.priceStatus || (item.price !== null && item.price !== undefined && item.price !== "" ? "known" : "unknown"),
        priceReviewConfirmed: Boolean(item.priceReviewConfirmed),
        priceUnit: item.priceUnit || "",
        quantity: item.quantity ?? null,
        quantityUnit: item.quantityUnit || "",
        priceConflict: Boolean(item.priceConflict),
        priceObservations,
        priceEvidence: item.priceEvidence || "",
        evidence: evidence[0] || "",
        observations: Array.isArray(item.observations) ? item.observations : [],
        sourceTime,
        manualStart: sourceTime === "" ? "" : Math.max(0, sourceTime - 5),
        manualEnd: sourceTime === "" ? "" : sourceTime + 15,
        imageTime: item.imageTime ?? null,
        priceTime: item.priceTime ?? null,
        imageSelection: item.imageSelection || null,
        orderTimes: item.orderTimes || [],
        image: isAvailable(candidateImage) ? candidateImage : "",
        imageUnavailable: Boolean(candidateImage && !isAvailable(candidateImage)),
        images,
        allImages,
        hasMoreImageChoices: allImages.length > images.length,
        imageCandidates: structuredImages,
        imageTimes: frameTimes,
        evidenceSource: item.evidenceSource || "speech",
        autoSelectable: item.autoSelectable !== false && item.evidenceSource !== "speech" && !item.ocrNameConflict,
        nameEvidence: item.nameEvidence || "",
        reviewTier: item.reviewTier || "candidate",
        recommended: Boolean(item.recommended),
        qualityChecks: item.qualityChecks || {},
        contextUncertain: Boolean(item.contextUncertain),
        contextEvidence: item.contextEvidence || [],
        reviewReasons: item.reviewReasons || [],
        ocrNameAlternatives: Array.isArray(item.ocrNameAlternatives) ? item.ocrNameAlternatives : [],
        ocrNameConflict: Boolean(item.ocrNameConflict),
        subtitleNameNormalizedFromOcr: Boolean(item.subtitleNameNormalizedFromOcr),
        subtitleOcrUnconfirmed: Boolean(item.subtitleOcrUnconfirmed),
        ocrNameConflictNames: [...new Set([item.baseName || item.name, ...(Array.isArray(item.ocrNameAlternatives) ? item.ocrNameAlternatives.map((row) => row.name) : [])].filter(Boolean))].join(" / "),
        evidenceCheck: item.evidenceCheck || null,
        existingEvidenceWarning: item.evidenceSource === "existing" && item.name && !evidence.join("；").includes(dishVariantParts(item.name).base) ? "这条已存菜名与证据原文不一致，请重新核对名称、价格和图片。" : "",
        description: item.description || ""
      };
    }

    function chooseReviewImage(dish, image) {
      dish.image = image;
      const entry = dish.imageCandidates?.find((item) => item.image === image);
      dish.imageTime = entry?.time ?? dish.imageTimes?.[image] ?? null;
    }

    function showMoreReviewImages(dish) {
      const shown = new Set(dish.images || []);
      dish.images = [...dish.images, ...dish.allImages.filter((image) => !shown.has(image))].slice(0, 12);
      dish.hasMoreImageChoices = dish.allImages.length > dish.images.length;
    }

    function onPriceStatusChange(dish) {
      if (dish.priceStatus !== "conflict") dish.priceConflict = false;
      if (!dish.initial && dish.priceStatus === "known" && dish.priceSuggestion?.priceStatus === "known" && (dish.price === null || dish.price === "")) {
        for (const field of ["price", "priceCurrency", "priceEvidence", "priceTime", "priceBasis"]) dish[field] = dish.priceSuggestion[field];
      }
      if (!dish.initial && dish.priceStatus === "known" && (dish.price === null || dish.price === "")) {
        const quotes = (dish.priceObservations || []).filter(q => Number.isFinite(Number(q.price)) && q.evidence && Number.isFinite(Number(q.time)) && !q.verification);
        if (new Set(quotes.map(q=>Number(q.price))).size === 1 && quotes.length) {
          dish.price=Number(quotes[0].price);dish.priceEvidence=quotes[0].evidence;dish.priceTime=Number(quotes[0].time);
          dish.priceCurrency=PRICE_CURRENCIES.includes(quotes[0].currency)?quotes[0].currency:'';
        }
      }
      if (dish.priceStatus !== "known") {
        dish.price = null;
        dish.priceEvidence = "";
        dish.priceTime = null;
      }
      if (dish.priceStatus !== "not_mentioned") dish.priceReviewConfirmed = false;
    }

    async function generateReviewFrames(dish, mode = "manual") {
      const form = dishReviewForm.value;
      if (!form?.analysisRevision || !form.restaurant?.sourceVideoId) {
        actionMessage.value = "请先重新分析此视频，再生成人工截图。";
        return;
      }
      try {
        const response = await fetch(`/api/analysis/${encodeURIComponent(form.restaurant.sourceVideoId)}/frames`, {
          method: "POST", headers: { "content-type": "application/json" },
          body: JSON.stringify({ mode, candidateId: dish.candidateId || "", startTime: dish.manualStart, endTime: dish.manualEnd, expectedAnalysisRevision: form.analysisRevision })
        });
        const created = await parseApiResponse(response, "无法生成人工截图");
        const job = requireAnalysisJob(created, "人工截图");
        const state = await pollAnalysisJob(job.id);
        const frames = state.results?.find((item) => item.status === "completed")?.result?.frames || [];
        if (!frames.length) throw new Error(state.message || "所选区间没有生成有效截图。请检查视频时间范围。");
        if (dishReviewForm.value !== form) return;
        dish.imageCandidates = [...(dish.imageCandidates || []), ...frames];
        dish.allImages = [...new Set([...(dish.allImages || dish.images || []), ...frames.map((item) => item.image)])].slice(0, 12);
        dish.images = (dish.images || []).slice(0, 6);
        dish.hasMoreImageChoices = dish.allImages.length > dish.images.length;
        dish.imageTimes = { ...(dish.imageTimes || {}), ...Object.fromEntries(frames.map((item) => [item.image, item.time])) };
        actionMessage.value = `已从所选视频区间生成 ${frames.length} 张去重截图；菜名、报价时间和当前主图均未更改。`;
      } catch (error) {
        actionMessage.value = error.message;
      }
    }

    function reviewImageLabel(dish, image) {
      const entry = dish.imageCandidates?.find((item) => item.image === image);
      const stamp = entry?.time ?? dish.imageTimes?.[image];
      const phase = entry?.kind === "caption-card" ? "字幕点名" : entry?.kind === "eat-window" ? "吃播时段·待确认" : entry?.phase === "order" ? "点单证据" : entry?.kind === "detail-candidate" ? "展示画面候选" : entry?.kind === "person-shot" ? "人物镜头" : "对应画面";
      return stamp !== null && stamp !== undefined ? Number(stamp).toFixed(3).replace(/\.?0+$/, "") + " 秒 · " + phase : image.split("/").pop();
    }

    async function analysisAssetsForResult(videoId, result) {
      if (canUseUpdateApi.value) return loadAnalysisAssets(videoId);
      const screenshots = (result.screenshots || []).slice(0, 48).map(normalizeAnalysisImagePath);
      const candidates = (result.dishCandidates || []).filter((item) => item && item.confidence !== "comment" && !item.evidenceOnly);
      const paths = [...new Set([
        ...screenshots,
        ...candidates.flatMap((item) => [
          item.image,
          ...(Array.isArray(item.contextImages) ? item.contextImages : []),
          ...(Array.isArray(item.imageCandidates) ? item.imageCandidates.map((entry) => typeof entry === "string" ? entry : entry.image) : [])
        ].map(normalizeAnalysisImagePath).filter(Boolean))
      ])];
      const availableImages = [];
      await Promise.all(paths.map((path) => new Promise((resolve) => {
        const image = new window.Image();
        let settled = false;
        const finish = (available) => {
          if (settled) return;
          settled = true;
          window.clearTimeout(timer);
          image.onload = null;
          image.onerror = null;
          if (available) availableImages.push(path);
          resolve();
        };
        const timer = window.setTimeout(() => finish(false), 8000);
        image.onload = () => finish(true);
        image.onerror = () => finish(false);
        image.src = path;
      })));
      const available = new Set(availableImages);
      return {
        availableImages,
        missingScreenshots: screenshots.filter((path) => !available.has(path)).length,
        missingCandidateImages: candidates.filter((item) => item.image && !available.has(normalizeAnalysisImagePath(item.image))).length,
        missingContextImages: candidates.reduce((sum, item) => sum + (Array.isArray(item.contextImages) ? item.contextImages.filter((path) => !available.has(normalizeAnalysisImagePath(path))).length : 0), 0)
      };
    }

    async function openDishReview(row) {
      let restaurant = restaurants.value.find((item) => item.sourceVideoId === row.id);
      if (!restaurant && !restaurants.value.length) {
        // 核对清单（/api/dishes/backfill）常比地图数据先到，这时点“菜品”会找不到店。
        // 等一次数据再找，别让用户看到“刷新地图后再打开”这种莫名的提示。
        try { await loadData(); } catch { }
        restaurant = restaurants.value.find((item) => item.sourceVideoId === row.id);
      }
      if (!restaurant) {
        actionMessage.value = "刷新地图后再打开这家店的核对表。";
        return;
      }
      let result = {};
      let assetReport = null;
      let diagnostics = {};
      activeReviewRow.value = row;
      reviewPane.value = "dishes";
      rememberListScroll();
      try {
        const response = await fetch(`./analysis-results/${encodeURIComponent(row.id)}.json`, { cache: "no-store" });
        if (response.ok) {
          result = await response.json();
          assetReport = await loadAnalysisAssets(row.id);
        }
        const diagnosticResponse = await fetch(`/api/analysis/${encodeURIComponent(row.id)}/diagnostics`, { cache: "no-store" });
        if (diagnosticResponse.ok) diagnostics = await diagnosticResponse.json();
      } catch { }
      const availableImages = new Set(assetReport?.availableImages || []);
      const frameImages = (result.screenshots || []).map(normalizeAnalysisImagePath).filter((image) => availableImages.has(image));
      const legacyRows = (restaurant.dishes || []).map((dish) => ({
        ...candidateToReviewRow({ ...dish, priceCurrency: dish.priceCurrency || (/香港/.test(restaurant.province || "") ? "" : "CNY"), evidenceSource: "existing" }), selected: dish.verificationStatus === "verified",
        evidenceSource: "existing"
      }));
      const stale = row.analysisValid === false;
      // 机器判定的「博主实际吃的菜」（dish_pick.harvest）。它取代旧的 recommended：
      // 旧标记只看画面结构，会把菜单行也标成建议；这里的每一条都有吃过证据。
      const pickedIndex = new Map((result.pickedDishes || []).map((item) => [
        reviewDishKey({ name: item.baseName || item.name, variant: item.variant || "" }), item
      ]));
      const candidateRows = mergeReviewRows((result.dishCandidates || []).filter((item) => item.evidenceSource !== "comment" && item.confidence !== "comment").map((item) => {
        const reviewRow = candidateToReviewRow(item, frameImages, availableImages, result.frameTimes || {}, FoodMapPrices.context(result, restaurant));
        const picked = pickedIndex.get(reviewDishKey(reviewRow));
        const row = {
          ...reviewRow,
          picked: Boolean(picked),
          pickNote: picked?.note || "",
          pickImageNeedsReview: Boolean(picked?.publishNeedsReview)
        };
        // 吃播时段自动配的图（dish_shot）以前只进 pickedDishes，核对页看不到，
        // 人得自己在视频里翻。现在把它放进可选的画面里，并标明它是怎么挑出来的：
        // 「字幕点名」= 这一帧画面上写着菜名（多数还带价），是剪辑自己给这道菜打的标；
        // 「吃播时段」= 只按人脸比例挑的，最可能截到人物或店招。
        const shot = picked?.image ? normalizeAnalysisImagePath(picked.image) : "";
        if (shot && !row.image && availableImages.has(shot)) {
          const caption = picked.imageSelection?.caption || picked.shot?.caption || "";
          const anchored = picked.imageSelection?.status === "caption-anchored";
          const entry = {
            image: shot,
            time: picked.imageTime ?? null,
            kind: anchored ? "caption-card" : "eat-window",
            relation: "picked",
            caption
          };
          const known = row.imageCandidates || [];
          row.imageCandidates = [entry, ...known.filter((item) => item.image !== shot)];
          row.imageTimes = { ...(row.imageTimes || {}), [shot]: entry.time };
          const all = [shot, ...(row.allImages || [])].slice(0, 12);
          row.allImages = all;
          row.images = all.slice(0, 6);
          row.hasMoreImageChoices = row.allImages.length > row.images.length;
          row.image = shot;
          row.imageTime = entry.time;
          row.pickImageCaption = caption;
          row.pickImageAnchored = anchored;
        }
        if (stale) return {...row, staleAnalysis: true, selected: false, autoSelectable: false, recommended: false, reviewTier: "clue"};
        // 自动截图的画面还没人确认过（可能截到店招），不预选，只提示。
        return {...row, recommended: Boolean(picked?.publishable) && !picked?.publishNeedsReview};
      }));
      // Suggestions are separate from the stored row, including when the name matches.
      const mergedDishes = legacyRows.map((dish, index) => {
        const source = restaurant.dishes[index];
        const attached = [...(source.images || [])];
        const suggestions = candidateRows.filter(c => reviewDishKey(c) === reviewDishKey(dish) &&
          (!dish.priceCurrency || !c.priceCurrency || dish.priceCurrency === c.priceCurrency));
        const options = [...new Set([source.image, ...attached, ...dish.images, ...suggestions.flatMap(c=>c.images)].filter(Boolean))];
        const saved = {...dish, index, digest:row.dishHashes?.[index], attached, suggestions,
          image:source.image || "", images:options.slice(0,6), allImages:options,
          hasMoreImageChoices:options.length>6, removed:false, priceCurrency:source.priceCurrency || "",
          imageCandidates:suggestions.flatMap(c=>c.imageCandidates || []),
          imageTimes:result.frameTimes || {}};
        saved.initial = JSON.stringify(dishValues(saved));
        return saved;
      });
      const candidates = candidateRows.filter(c=>!mergedDishes.some(d=>d.suggestions.includes(c)));
      dishReviewForm.value = {
        restaurant, expectedVersion: row.restaurantVersion, expectedReviewRevision: row.reviewProgress?.revision ?? null, candidates, dishes: mergedDishes,
        analysisRevision: result.analysisRevision || "", videoDuration: result.media?.duration || null,
        diagnostics,
        frameImages,
        frameTimes: result.frameTimes || {},
        analysisAssetsWarning: assetReport ? analysisAssetsWarning(assetReport) : "",
        noEvidence: restaurant.dishVerificationStatus === "no-evidence",
        analysisValid: row.analysisValid === true,
        analysisWarning: row.analysisValid === false && row.staleCandidates ? (result.blindspotAudit ? "本店已补充漏菜审计草稿，原分析版本仍旧；请先对照原图核对并保存，重新分析前保留手工修改。" : (row.analysisStaleReason || "这是旧分析候选，只能作为线索；保存前请重新对照原视频核实。")) : "",
        analysisWarnings: result.warnings || [],
        analysisLevel: result.analysisLevel || "",
        audit: result.candidateAudit ? {...result.candidateAudit, originalAccepted: result.candidateAudit.accepted, accepted: candidateRows.length} : null,
        excludedContext: (result.filteredMentions || []).filter(item => /menu|signage|comparison|audit-reviewed-exclusion/.test(item.reason || "")),
        speechClues: result.speechClues || [],
        videoUrl: row.videoUrl
      };
      actionMessage.value = "勾选确认要展示的菜品；每道菜都要有原视频证据、时间和真实菜品特写。";
      await nextTick();
      // 表单是独立滚动面板，从顶部开始读；不再 scrollIntoView，避免顺带把抽屉里的清单滚走。
      if (dishReviewElement.value) dishReviewElement.value.scrollTop = 0;
      dishReviewElement.value?.focus({ preventScroll: true });
    }

    function addManualDish() {
      if (!dishReviewForm.value) return;
      dishReviewForm.value.dishes.push({
        selected: true, name: "", price: null, priceStatus: "unknown", priceCurrency: /香港/.test(dishReviewForm.value.restaurant.province || "") ? "" : "CNY", priceObservations: [], uiErrors: {}, priceReviewConfirmed: false, priceEvidence: "", priceUnit: "", quantity: null, quantityUnit: "", evidence: "",
        sourceTime: "", imageTime: null, image: "", allImages: dishReviewForm.value.frameImages.slice(0, 12), images: dishReviewForm.value.frameImages.slice(0, 6), hasMoreImageChoices: dishReviewForm.value.frameImages.length > 6, imageTimes: dishReviewForm.value.frameTimes, evidenceSource: "manual", description: ""
      });
    }

    function focusReviewError(form) {
      nextTick(() => {
        const element = dishReviewElement.value;
        if (!element) return;
        const error = element.querySelector('[data-review-error]');
        if (!error) return;
        for (let p=error.parentElement; p&&p!==element; p=p.parentElement) if(p.tagName==='DETAILS')p.open=true;
        // 只在表单自己的滚动区里定位，不让外层清单跟着跳。
        const box = element.getBoundingClientRect();
        const target = error.getBoundingClientRect();
        element.scrollTop = Math.max(0, element.scrollTop + target.top - box.top - box.height / 2);
        error.focus({ preventScroll: true });
      });
    }
    const priceKeys = ["price","priceStatus","priceReviewConfirmed","priceCurrency","priceBasis","priceObservations",
      "priceCurrencyEvidence","priceUnit","quantity","quantityUnit","priceTime","priceEvidence"];
    function dishValues(row) {
      const value = {};
      for(const k of ["name","evidence","sourceTime","imageTime","image","description","variant",...priceKeys]) value[k]=row[k]??null;
      if(row.attached) value.images=row.attached;
      if(value.priceStatus!=="known") value.price=null;
      if(!value.priceBasis) value.priceBasis="manual";
      return value;
    }
    function diffDish(d) {
      const values=dishValues(d);
      if(!d.initial) return values;
      const old=JSON.parse(d.initial);
      const changed=Object.keys(values).filter(k=>JSON.stringify(old[k])!==JSON.stringify(values[k]));
      if(changed.some(k=>priceKeys.includes(k))) changed.push(...priceKeys);
      return Object.fromEntries(changed.map(k=>[k,values[k]]));
    }
    function reviewChanges(form) {
      const edits=[], rows=[], dishes=[];
      let removed=0,modified=0,retained=0;
      for(const d of form.dishes) {
        if(!d.initial) continue;
        const ref={index:d.index,digest:d.digest};
        if(d.removed) { edits.push({...ref,remove:true}); removed++; continue; }
        const patch=diffDish(d);
        if(!Object.keys(patch).length){retained++;continue;}
        edits.push({...ref,item:dishes.length});
        modified++; rows.push(d);dishes.push(patch);
      }
      for(const d of [...form.dishes,...form.candidates]){
        if(!d.initial && d.selected){rows.push(d);dishes.push(dishValues(d));}
      }
      return {edits,rows,dishes,modified,retained,removed,added:rows.length-modified};
    }
    function changeLabel(form){
      const c=reviewChanges(form);
      return '新增 '+c.added+' · 修改 '+c.modified+' · 移除 '+c.removed+' · 保留 '+c.retained;
    }
    function toggleRemoval(d) {
      if(d.removed || window.confirm('移除「'+d.name+'」？保存后将从本店记录中移除，保存前可撤销。')) d.removed=!d.removed;
    }
    function adoptPrice(d,c) {
      if(c.staleAnalysis || c.priceStatus!=="known" || !c.priceCurrency || !c.priceEvidence) return;
      for(const k of priceKeys) d[k]=JSON.parse(JSON.stringify(c[k]??null));
      d.priceReviewConfirmed=false;
    }
    async function saveReviewedDishes(completeAfter = false) {
      const form = dishReviewForm.value;
      if (!form || saving.value) return;
      const all = [...form.dishes, ...form.candidates];
      all.forEach(d => d.uiErrors = {});
      const {edits,rows:selectedDishes,dishes,retained}=reviewChanges(form);
      form.saveMessage = ''; form.saveError = false;
      if(form.noEvidence && (retained || selectedDishes.length)) {
        form.saveError=true;form.saveMessage='请先逐项移除旧记录并取消新增选择，或取消“暂无足够证据”。';return;
      }
      if (!form.noEvidence && !selectedDishes.length && !retained) {
        form.saveError=true;form.saveMessage='没有勾选菜品。请勾选要加入的菜，或确认暂无足够证据。';return;
      }
      for (const d of selectedDishes) {
        if (!d.name?.trim()) d.uiErrors.name='请填写完整菜名';
        if (!d.evidence?.trim()) d.uiErrors.evidence='请填写视频证据原文';
        if (!d.image) d.uiErrors.image='请选择同视频的菜品特写';
        if (d.priceStatus === 'known') {
          if ((!d.initial || Object.keys(diffDish(d)).some(k=>priceKeys.includes(k))) && !PRICE_CURRENCIES.includes(d.priceCurrency)) d.uiErrors.priceCurrency='请选择人民币、港币、泰铢、澳门币、韩元或其他';
          if (d.price === '' || d.price === null || !Number.isFinite(Number(d.price)) || Number(d.price)<0) d.uiErrors.price='请填写非负金额';
          if (!d.priceEvidence?.trim()) d.uiErrors.priceEvidence='请填写或采用原视频报价证据';
        }
      }
      if (selectedDishes.some(d=>Object.keys(d.uiErrors).length)) {form.saveError=true;form.saveMessage='有字段需要补充，已定位到第一道菜。';focusReviewError(form);return;}
      saving.value = true; form.saveMessage = '正在保存核验结果…';
      let savedMessage = '';
      try {
        await requireCurrentWriter();
        const response = await fetch(`/api/restaurants/${encodeURIComponent(form.restaurant.sourceVideoId)}/dishes`, {method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({expectedVersion:form.expectedVersion,expectedReviewRevision:form.expectedReviewRevision,edits,dishes,noEvidence:form.noEvidence,completeReview:completeAfter===true,priceContractVersion:1})});
        let result;
        try { result=await response.json(); } catch { throw new Error(`保存未获有效响应（HTTP ${response.status}），请检查服务；表单修改已保留。`); }
        if (!response.ok) {
          for(const [key,message] of Object.entries(result.fields||{})) { const m=key.match(/^dishes\[(\d+)\]\.(.+)$/);if(m&&selectedDishes[Number(m[1])])selectedDishes[Number(m[1])].uiErrors[m[2]]=message; }
          focusReviewError(form);throw new Error([result.error||`保存失败（HTTP ${response.status}）`,...Object.entries(result.fields||{}).map(([key,v])=>{const m=key.match(/^dishes\[(\d+)\]/);return (m?selectedDishes[Number(m[1])]?.name+'：':'')+v;})].join('；'));
        }
        form.expectedVersion = result.version; form.saveError=false;
        form.saved=true;
        const saved=result.unchanged && completeAfter!==true ? "未改动菜品，已保留原记录。" : `已保存 ${result.dishes} 道菜品${completeAfter===true?'，已完成整店核对':''}。`;
        form.saveMessage=saved; actionMessage.value=saved;
        let refreshFailed=false;
        try { await Promise.all([loadData(),refreshDishBackfill()]); } catch {refreshFailed=true;}
        if(refreshFailed) {form.saveMessage=saved+' 列表刷新失败，请重新载入列表；请勿重复提交。';actionMessage.value=form.saveMessage;form.saved=true;return;}
        savedMessage = saved;
      } catch(error) { form.saveError=true;form.saveMessage=/Failed to fetch|NetworkError|Load failed/i.test(error.message)?'连接中断，未能确认保存结果。表单修改已保留，请检查本机地图服务。':error.message;actionMessage.value=form.saveMessage; }
      finally {saving.value=false;}
      // 保存成功后自动回清单，并停在原来那一行；失败时留在表单里改。
      if (savedMessage) await returnToReviewList(savedMessage);
    }

    async function updateVideos() {
      if (!canUseUpdateApi.value) {
        updateError.value = true;
        updateMessage.value = "在线版只展示已整理数据。请先在本机运行 start-food-map.bat 更新并确认新店，再重新部署网页。";
        return;
      }
      updating.value = true;
      updateError.value = false;
      updateMessage.value = "";
      try {
        const response = await fetch("/api/update", jsonPost());
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "更新失败");
        updateError.value = result.source !== "live";
        updateMessage.value = result.source === "live"
          ? `已检查最近 ${result.scanned} 条投稿，新增 ${result.added} 条待确认；共 ${result.total} 条。`
          : `未取得最新视频，仅使用旧缓存。${result.warning || "请稍后重试。"}`;
        const pendingResponse = await fetch("./data/pending-videos.json", { cache: "no-store" });
        const pending = await pendingResponse.json();
        pendingVideos.value = pending.videos || [];
        draftOpen.value = true;
        await refreshPendingAnalysisIndex();
      } catch (error) {
        updateError.value = true;
        updateMessage.value = error.message;
      } finally {
        updating.value = false;
      }
    }

    async function startDraft(video, expansionRow = null) {
      const inferred = inferVideoFields(video.title);
      const point = expansionRow?.coordinates;
      draftForm.value = {
        video,
        title: video.title,
        name: expansionRow?.name ?? inferred.name,
        province: expansionRow?.province ?? inferred.province,
        city: expansionRow?.city ?? inferred.city,
        address: expansionRow?.address ?? "",
        longitude: point?.longitude ?? "",
        latitude: point?.latitude ?? "",
        coordinateSystem: point?.system ?? "",
        coordinatePrecision: point?.precision ?? "shop",
        coordinateSourceUrl: point?.url ?? "",
        fromExpansionId: expansionRow?.id,
        expansionVersion: expansionRow?.version,
        cuisine: "",
        averagePrice: null,
        totalSpend: null,
        people: null,
        rating: null,
        editedFields: expansionRow ? ["name", "province", "city"] : [],
        singleStoreVerified: false,
        review: "",
        dishesJson: "[]",
        analysisCandidates: [],
        analysisAllCandidates: [],
        analysisTranscript: "",
        analysisTranscriptSegments: [],
        analysisScreenshots: [],
        analysisAssetsWarning: "",
        analysisStoreCandidates: [],
        analysisLocationCandidates: [],
        reviewCandidates: [],
        storeChoice: "",
        // 地图缩略图默认使用 B 站封面；菜品候选截图只用于菜品卡片，不替换店铺封面。
        coverImage: video.cover || "",
        note: inferred.note
      };
      actionMessage.value = "";
      nextTick(() => document.querySelector(".draft-form")?.scrollIntoView({ behavior: "smooth", block: "start" }));
      try {
        const response = await fetch("./analysis-results/" + encodeURIComponent(video.id) + ".json", { cache: "no-store" });
        if (response.ok && draftForm.value?.video.id === video.id) {
          const saved = await response.json();
          let signature = analysisCapabilities.value;
          if (canUseUpdateApi.value && !signature?.analysisFingerprint) {
            const capabilityResponse = await fetch("/api/analysis-capabilities", { cache: "no-store" });
            signature = await parseApiResponse(capabilityResponse, "校验分析结果版本失败");
            analysisCapabilities.value = signature;
          }
          const currentResult = !canUseUpdateApi.value || (
            signature && saved.analysisVersion === signature.analysisVersion && saved.analysisFingerprint === signature.analysisFingerprint
          );
          if (currentResult) await applyAnalysisResult(saved, video);
          else draftForm.value.note += " 已有分析结果与当前规则或本地模型不匹配，只能作为旧线索；请重新分析后再使用。";
        }
      } catch (error) {
        if (draftForm.value?.video.id === video.id) actionMessage.value = "读取已保存分析结果失败：" + error.message;
      }
    }

    function startExpansionDraft(row) {
      if (saving.value || row.status !== "located" || row.videos?.length !== 1) return;
      const link = row.videos[0];
      const video = expansion.data?.videos?.find(item => item.id === link.id) || {};
      expansion.open = false;
      expansion.selected = null;
      draftOpen.value = true;
      startDraft({
        ...video,
        id: link.id,
        title: video.title || link.title || row.name,
        url: `https://www.bilibili.com/video/${encodeURIComponent(link.id)}/`
      }, row);
    }

    async function analyzePending() {
      if (!canUseUpdateApi.value) {
        updateError.value = true;
        updateMessage.value = "在线版不能运行本地视频分析，请打开本地版。";
        return;
      }
      batchAnalyzing.value = true;
      updateError.value = false;
      updateMessage.value = "正在分析前 3 条待确认视频，可能需要几分钟……";
      try {
        const response = await fetch("/api/analyze-all", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ limit: 3 }) });
        const result = await parseApiResponse(response, "批量分析失败");
        const job = requireAnalysisJob(result, "批量分析");
        analysisJob.value = job;
        const state = await pollAnalysisJob(job.id);
        const incomplete = (state.results || []).filter((item) => item.status !== "completed").length;
        updateError.value = incomplete > 0;
        updateMessage.value = `${state.message} ${incomplete ? `${incomplete} 条未完整识别；页面会显示已完成阶段和可重试项。` : "候选结果仍需人工核对。"}`;
      } catch (error) {
        updateError.value = true;
        updateMessage.value = error.message;
      } finally {
        batchAnalyzing.value = false;
      }
    }

    async function applyAnalysisResult(result, video) {
      if (!draftForm.value || draftForm.value.video.id !== video.id) return;
      const assetReport = await analysisAssetsForResult(video.id, result);
      if (!draftForm.value || draftForm.value.video.id !== video.id) return;
      const availableImages = Array.isArray(assetReport.availableImages) ? new Set(assetReport.availableImages) : null;
      const isAvailable = (path) => Boolean(path) && (!availableImages || availableImages.has(normalizeAnalysisImagePath(path)));
      const fields = result.fields || {};
      const edited = draftForm.value.editedFields || [];
      if (fields.name && fields.name !== fields.city && !edited.includes("name")) draftForm.value.name = fields.name;
      if (fields.province && !edited.includes("province")) draftForm.value.province = fields.province;
      if (fields.city && !edited.includes("city")) draftForm.value.city = fields.city;
      const priceContext = FoodMapPrices.context(result, draftForm.value);
      draftForm.value.analysisAllCandidates = mergeAnalysisCandidates((result.dishCandidates || []).filter((item) => item.confidence !== "comment" && !item.evidenceOnly)).map((item) => {
        const sourceImage = normalizeAnalysisImagePath(item.image);
        return {
          ...item,
          ...FoodMapPrices.suggest(item, priceContext),
          image: isAvailable(sourceImage) ? sourceImage : "",
          imageUnavailable: Boolean(sourceImage && !isAvailable(sourceImage))
        };
      });
      draftForm.value.analysisCandidates = draftForm.value.analysisAllCandidates.filter((item) => item.selected !== false && item.autoSelectable !== false && item.image && !item.imageUnavailable);
      draftForm.value.analysisTranscript = result.transcript?.text || "";
      draftForm.value.analysisTranscriptSegments = result.transcript?.segments || [];
      draftForm.value.analysisScreenshots = (result.screenshots || []).map(normalizeAnalysisImagePath).filter(isAvailable).slice(0, 48);
      draftForm.value.analysisAssetsWarning = analysisAssetsWarning(assetReport);
      draftForm.value.analysisStoreCandidates = (result.storeCandidates || []).filter((item) => item.source !== "comment" && item.confidence !== "comment");
      draftForm.value.analysisLocationCandidates = (result.locationCandidates || []).filter((item) => item.source !== "comment" && item.confidence !== "comment");
      draftForm.value.reviewCandidates = result.reviewCandidates || [];
      if (!draftForm.value.coverImage) draftForm.value.coverImage = result.video?.cover || video.cover || "";
      const warning = result.warnings?.length ? `（${result.warnings[0]}）` : "";
      const stage = result.stageStatus || {};
      const stageNote = `语音：${stage.speech || result.transcript?.status || "待处理"}；字幕 OCR：${stage.ocr || "待处理"}；关键帧：${stage.frames || "待处理"}。`;
      draftForm.value.note = `${stageNote} 候选信息和图片仍需人工核验。${warning}`;
    }

    async function analyzeDraft(video) {
      if (analyzing.value) return;
      analyzing.value = video.id;
      try {
        let response;
        if (canUseUpdateApi.value) {
          response = await fetch("/api/analyze", {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify({ video })
          });
        } else {
          // Netlify 等静态部署不能运行 Whisper，但可以展示本地预分析后随站点发布的结果。
          response = await fetch(`./analysis-results/${encodeURIComponent(video.id)}.json`, { cache: "no-store" });
        }
        const created = await parseApiResponse(response, "自动分析失败");
        let result;
        if (canUseUpdateApi.value) {
          const job = requireAnalysisJob(created, "视频分析");
          analysisJob.value = job;
          const state = await pollAnalysisJob(job.id);
          const saved = await fetch(`./analysis-results/${encodeURIComponent(video.id)}.json`, { cache: "no-store" });
          result = saved.ok ? await saved.json() : null;
          if (!result) throw new Error(state.message || "分析任务结束，但没有可读取的候选结果");
          if (state.status !== "completed") actionMessage.value = state.message;
        } else {
          result = created;
        }
        await applyAnalysisResult(result, video);
        if (!result.analysisComplete) {
          actionMessage.value = result.warnings?.[0] || result.transcript?.reason || "分析仅部分完成；可查看已识别画面，或准备语音模型后重试。";
        }
      } catch (error) {
        actionMessage.value = canUseUpdateApi.value ? `自动分析未完成：${error.message}` : "这条视频还没有随静态网页发布预分析结果；请在本地版点击补充信息运行分析。";
      } finally {
        analyzing.value = "";
      }
    }

    function useAnalysisDishes() {
      if (!draftForm.value?.analysisCandidates?.length) return;
      draftForm.value.dishesJson = JSON.stringify(draftForm.value.analysisCandidates.map(dishCandidateDraft), null, 2);
    }

    function dishCandidateDraft(item) {
      const price = item.priceConflict ? null : (item.price ?? null);
      return {
        name: item.name, variant: item.variant || "", price,
        priceStatus: price === null ? "unknown" : "known",
        priceCurrency: price !== null && PRICE_CURRENCIES.includes(item.priceCurrency) ? item.priceCurrency : null,
        priceEvidence: price === null ? "" : (item.priceEvidence || ""),
        priceTime: price === null ? null : (item.priceTime ?? null),
        priceBasis: price === null ? null : (item.priceBasis || "manual"),
        priceObservations: item.priceObservations || [],
        priceCurrencyEvidence: item.priceCurrencyEvidence || [],
        description: item.description || "",
        image: item.image || "",
        imageTime: item.imageTime ?? null,
        evidence: Array.isArray(item.evidence) ? item.evidence.join("；") : (item.evidence || ""),
        sourceTime: item.sourceTime,
        context: item.context || "mentioned",
        evidenceOnly: Boolean(item.evidenceOnly)
      };
    }

    function chooseStoreCandidate(candidate) {
      if (!draftForm.value || draftForm.value.fromExpansionId || !candidate) return;
      draftForm.value.storeChoice = candidate.name;
      draftForm.value.name = candidate.name;
      const firstEvidence = candidate.evidence?.[0] || "";
      if (firstEvidence && !draftForm.value.review) draftForm.value.review = firstEvidence;
      // 合集视频按店铺出现时间切分菜品候选，避免把整条视频的菜都写进一家店。
      const all = draftForm.value.analysisAllCandidates || [];
      if (candidate.sourceTime !== null && candidate.sourceTime !== undefined && all.length) {
        const stamp = Number(candidate.sourceTime);
        const nearby = all.filter((dish) => dish.selected !== false && dish.image && !dish.imageUnavailable && (dish.sourceTime === null || dish.sourceTime === undefined || Math.abs(Number(dish.sourceTime) - stamp) <= 100));
        if (nearby.length) {
          draftForm.value.analysisCandidates = nearby;
          draftForm.value.dishesJson = JSON.stringify(nearby.map(dishCandidateDraft), null, 2);
        }
      }
    }

    function chooseLocationCandidate(candidate) {
      if (!draftForm.value || draftForm.value.fromExpansionId || !candidate) return;
      draftForm.value.address = `${draftForm.value.province || ""}${draftForm.value.city || ""}${candidate.name}`;
    }

    async function previewDraftMerge(form, proposedDishes, changedFields) {
      const url = `/api/restaurants/${encodeURIComponent(form.video.id)}/dishes`;
      const snapshot = await parseApiResponse(await fetch(url, { cache: "no-store" }), "读取正式菜品失败");
      if (draftForm.value !== form) return;
      const current = snapshot.restaurant;
      if (!current || current.sourceVideoId !== form.video.id || current.name !== form.name.trim() ||
          !Array.isArray(current.dishes) || !snapshot.restaurantVersion) {
        throw new Error("正式门店已变化，请核对视频与分店后重试");
      }
      const currentKeys = new Set(current.dishes.map(draftDishKey));
      form.mergePreview = {
        restaurant: current,
        version: snapshot.restaurantVersion,
        changedFields: Array.isArray(changedFields)
          ? changedFields.map(field => String(field).replace(/^restaurant\./, "")).filter(field => field !== "dishes")
          : [],
        additions: proposedDishes.filter(dish => !currentKeys.has(draftDishKey(dish))),
        matching: proposedDishes.filter(dish => currentKeys.has(draftDishKey(dish))),
        stale: false
      };
      actionMessage.value = "";
    }

    async function finishDraft(videoId, message) {
      draftForm.value = null;
      draftOpen.value = false;
      updateMessage.value = message;
      updateError.value = false;
      try {
        await Promise.all([loadData(), expansion.refresh()]);
        selected.value = restaurants.value.find(item => item.sourceVideoId === videoId ||
          item.repeatVisits?.some(visit => visit.id === videoId)) || null;
      } catch {
        updateMessage.value += " 地图刷新失败，请重新载入页面。";
      }
    }

    async function saveDraftMerge() {
      const form = draftForm.value;
      const preview = form?.mergePreview;
      if (saving.value || !preview || !preview.additions.length || preview.stale) return;
      saving.value = true;
      actionMessage.value = "";
      try {
        const response = await fetch(`/api/restaurants/${encodeURIComponent(form.video.id)}/dishes`,
          jsonPost({
            expectedVersion: preview.version,
            dishes: [...preview.restaurant.dishes, ...preview.additions],
            preserveExisting: true,
            priceContractVersion: 1
          }));
        const result = await response.json();
        if (response.status === 409) {
          preview.stale = true;
          throw new Error((result.error || "正式菜品已有更新") + "。请返回草稿重新打开合并预览。");
        }
        if (!response.ok) throw new Error([result.error || "补菜失败", ...Object.values(result.fields || {})].join("；"));
        await finishDraft(form.video.id, `已保存 ${result.dishes} 道菜。`);
      } catch (error) {
        actionMessage.value = error.message;
      } finally {
        saving.value = false;
      }
    }

    async function confirmDraft() {
      if (saving.value || draftForm.value?.mergePreview) return;
      saving.value = true;
      actionMessage.value = "";
      try {
        if (!canUseUpdateApi.value) {
          actionMessage.value = "在线版不能直接写入数据文件。请双击桌面入口启动本地版，在本地确认后再重新部署。";
          return;
        }
        const form = draftForm.value;
        if (!form.singleStoreVerified) throw new Error("请先确认单店及店址已经核对");
        if (form.longitude === "" || form.latitude === "" || !Number.isFinite(Number(form.longitude)) || !Number.isFinite(Number(form.latitude))) throw new Error("请填写有效的店铺经度和纬度");
        const dishes = JSON.parse(form.dishesJson);
        if (!Array.isArray(dishes)) throw new Error("菜品必须是数组，没有可靠菜品时保留 []");
        const safeName = String(form.name || "store").replace(/[^\u4e00-\u9fffA-Za-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "store";
        const restaurant = {
          id: `video-${form.video.id}-${safeName}`,
          name: form.name,
          province: form.province,
          city: form.city,
          address: form.address,
          longitude: form.longitude,
          latitude: form.latitude,
          ...(form.coordinateSystem ? {
            coordinateSystem: form.coordinateSystem,
            coordinatePrecision: form.coordinatePrecision,
            coordinateSourceUrl: form.coordinateSourceUrl
          } : {}),
          coverImage: form.coverImage || form.video.cover,
          cuisine: form.cuisine,
          averagePrice: form.averagePrice,
          totalSpend: form.totalSpend,
          people: form.people,
          rating: form.rating,
          review: form.review,
          videoUrl: form.video.url,
          sourceVideoId: form.video.id,
          dishes
        };
        const payload = {video: form.video, restaurant, singleStoreVerified: form.singleStoreVerified,
          fromExpansionId: form.fromExpansionId, expansionVersion: form.expansionVersion};
        await requireCurrentWriter();
        let response = await fetch("/api/confirm", jsonPost(payload));
        let result = await response.json();
        if (response.status === 409 && result.code === "repeat-visit") {
          const message = `已有门店：${result.name}（${result.address}）。仅将本视频关联为复访，当前表单的菜品、价格和店铺资料将不会提交。继续吗？`;
          if (!window.confirm(message)) return;
          response = await fetch("/api/confirm", jsonPost({...payload, linkVisitTo: result.storeId}));
          result = await response.json();
        }
        if (response.status === 409 && result.code === "restaurant-exists") {
          await previewDraftMerge(form, dishes, result.changedFields);
          return;
        }
        if (!response.ok) throw new Error([result.error || "确认失败", ...Object.values(result.fields || {})].join("；"));
        await finishDraft(form.video.id, result.repeatVisit ? `已关联到 ${result.confirmed} 的复访视频。` : `已确认 ${result.confirmed || form.name} 入图。`);
      } catch (error) {
        actionMessage.value = error.message;
      } finally {
        saving.value = false;
      }
    }

    function closeDetail() {
      selected.value = null;
      renderMarkers();
    }

    watch(filteredRestaurants, () => {
      renderMarkers();
    });

    onMounted(async () => {
      map = L.map(mapElement.value, {
        center: [35.2, 105.5],
        zoom: 4,
        minZoom: 3,
        maxZoom: 18,
        zoomControl: true,
        // 开启 worldCopyJump 时，跨越日期变更线拖动会把图层复制到另一份世界
        // 副本，旧版在 zoomend 清空重建 marker 时会因此丢点。关闭后只维护一份图层。
        worldCopyJump: false,
        zoomSnap: 0.25,
        zoomDelta: 0.5,
        wheelPxPerZoomLevel: 100
      });
      L.tileLayer("https://webrd04.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}", {
        attribution: "高德地图",
        maxZoom: 18
      }).addTo(map);
      L.control.scale({ imperial: false, position: "bottomright" }).addTo(map);
      markerLayer = L.layerGroup().addTo(map);
      // 缩放只调整图标尺寸；拖动不重建图层，避免快速拖动/缩放时 marker 被清空。
      map.on("zoomend", updateMarkerIcons);
      await loadData();
      if (canUseUpdateApi.value) {
        if (new URLSearchParams(location.search).get("queue") === "addresses") void expansion.toggleQueue();
        else void expansion.refresh();
      }
      const serviceReady = await verifyLocalService();
      if (serviceReady) {
        void refreshAnalysisCapabilities();
        void refreshBilibiliAuth();
        void refreshPendingAnalysisIndex();
        void refreshDishBackfill().catch(error => {
          dishBackfillError.value = error.message;
          actionMessage.value = error.message;
        });
      } else if (canUseUpdateApi.value) {
        dishBackfillError.value = serviceStatus.value.message;
      }
    });

    return {
      expansion,
      overallReviewCandidateText, confirmOverallReviewRanges, overallReviewForm, overallReviewAudio, overallReviewVideo, selectedOverallReview, overallReviewLong,
      reviewParagraph, selectedReviewParagraph, selectedReviewSentenceCount, selectedReviewDraft,
      overallReviewSubtitleLines,
      getOverallReview, overallReviewContract, getPublishedOverallReview, overallReviewStatusLabel,
      overallReviewTimeLink, overallReviewMaterialUrl, openOverallReview, closeOverallReview,
      reviewPane, activeReviewRow, overallReviewInline, openRowOverallReview, switchReviewPane, closeReviewPanes,
      addOverallReviewSegment, addOverallReviewSentence, addOverallReviewRange, markOverallReviewEdited,
      saveOverallReview, refreshOverallReviewAfterSave, cueOverallReviewAudio,
      formatDishPrice: (dish) => FoodMapPrices.format(dish, /香港|澳门|澳門|海外|台湾|臺灣/.test(selected.value?.province || "")),
      reviewUndo, setReviewState, useRecommendations,
      mapElement, restaurants, candidateRestaurants, pendingVideos, analysisIndex, selected, toolbarCollapsed, detailExpanded, showCandidates,
      draftOpen, draftForm, updating, batchAnalyzing, updateMessage, updateError, copied, filters, lightbox, actionMessage, analyzing, saving, analyzeDraft,
      analysisCapabilities, bilibiliAuth, refreshBilibiliAuth, serviceStatus, localServiceReady, pendingDishCount, selectedBackfillRow, selectedDishSummary,
      analysisJob, dishBackfillOpen, dishBackfill, dishBackfillLoading, dishBackfillError, dishBackfillQuery, dishReviewForm, dishReviewElement, filteredBackfillRows, closeDishBackfill,
      backfillView, completeConfirm, completeConfirmButton, backfillCounts,
      pendingBackfillRows, completedBackfillRows, visibleBackfillRows,
      askCompleteAllReviews, cancelCompleteAllReviews, confirmCompleteAllReviews,
      whisperModelPath, saveWhisperModelPath, downloadWhisperBase, openDishBackfill, openDishBackfillForSelected, startDishBackfill, cancelAnalysisJob, resumeAnalysisJob,
      analyzeBackfillStore, openDishReview, addManualDish, saveReviewedDishes, changeLabel, toggleRemoval, adoptPrice, generateReviewFrames, dishStatusLabel, overallReviewRowLabel, markDraftField,
      provinces, cuisines, canUseUpdateApi, filteredRestaurants, resetFilters, directRouteUrl, amapSearchUrl, zoomToSelected, copyAddress,
      openImage, closeLightbox, zoomImage, lightboxWheel, lightboxPointerDown, useAnalysisDishes, chooseStoreCandidate, chooseLocationCandidate,
      dishEvidenceLabel, chooseReviewImage, showMoreReviewImages, onPriceStatusChange, reviewImageLabel,
      lightboxPointerMove, lightboxPointerUp, updateVideos, analyzePending, startDraft, startExpansionDraft, confirmDraft, closeDetail,
      saveDraftMerge, dishNameWithVariant, draftFieldLabel: (field) => DRAFT_FIELD_LABELS[field] || field,
      // 币种下拉（2026-11-20 新增泰铢 / 澳门币 / 其他）
      currencyLabel, currencyShort, PRICE_CURRENCIES
    };
  }
}).mount("#app");
