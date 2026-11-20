/* Address expansion shares the map, with its own markers and review queue. */
function useStoreExpansion(getMap, filters, closeOtherDetail) {
  const { ref, computed, watch } = Vue;
  const data = ref(null);
  const open = ref(false);
  const visible = ref(true);
  const selected = ref(null);
  const selectedVideo = ref(null);
  const query = ref("");
  const city = ref("");
  const tab = ref("located");
  const limit = ref(40);
  const error = ref("");
  const busy = ref(false);
  const form = ref(null);
  const tabs = [
    ["located", "已入图"], ["pending", "待查地址"], ["conflict", "存在冲突"],
    ["excluded", "已排除"], ["existing", "已关联原店"], ["withdrawn", "已撤回"]
  ];
  const active = computed(() => ["queued", "running", "cancelling"].includes(data.value?.job?.status));
  const knownCities = computed(() => [...new Set([
    ...(data.value?.restaurants || []).map(row => row.city),
    ...(data.value?.videos || []).map(row => row.city)
  ].filter(Boolean))].sort((a, b) => a.localeCompare(b, "zh")));
  const located = computed(() => (data.value?.restaurants || []).filter(row => row.status === "located"));
  const group = computed(() => {
    if (["located", "withdrawn"].includes(tab.value)) return (data.value?.restaurants || []).filter(row => row.status === tab.value);
    if (tab.value === "pending") return (data.value?.videos || []).filter(row => ["pending", "multi", "unavailable", "failed"].includes(row.status));
    return (data.value?.videos || []).filter(row => row.status === tab.value);
  });
  const rows = computed(() => {
    const key = query.value.toLowerCase();
    return group.value.filter(row => (!city.value || row.city === city.value) &&
      [row.name, row.title, row.address, row.id, ...(row.videos || []).map(v => v.title)]
        .some(value => String(value || "").toLowerCase().includes(key)));
  });
  let layer;
  const markers = new Map();
  let timer;
  let sequence = 0;
  const passFilter = row => {
    if (!visible.value || filters.cuisine || filters.rating || filters.price) return false;
    const keyword = filters.keyword.toLowerCase();
    return (!filters.province || row.province === filters.province) &&
      [row.name, row.city, row.address].some(value => value.toLowerCase().includes(keyword));
  };

  function syncMarkers() {
    const map = getMap();
    if (!map) return;
    if (!layer) layer = L.layerGroup().addTo(map);
    const next = new Map(located.value.filter(passFilter).map(row => [row.id, row]));
    for (const [id, marker] of markers) {
      if (!next.has(id)) {
        layer.removeLayer(marker);
        markers.delete(id);
      }
    }
    for (const [id, row] of next) {
      const label = document.createElement("span");
      label.textContent = row.name;
      const existing = markers.get(id);
      if (existing) {
        existing.setLatLng([row.latitude, row.longitude]).setTooltipContent(label);
        continue;
      }
      const marker = L.marker([row.latitude, row.longitude], {
        title: row.name,
        icon: L.divIcon({className: "expansion-map-marker", iconSize: [23, 23], iconAnchor: [12, 12]})
      }).bindTooltip(label, {direction: "top"});
      marker.on("click", () => show(id));
      marker.addTo(layer);
      markers.set(id, marker);
    }
  }

  async function request(path = "", body) {
    const response = await fetch("/api/store-expansion" + path, body === undefined ? {cache: "no-store"} :
      {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
    const result = await response.json().catch(() => null);
    if (!response.ok || !result) throw new Error(result?.error || "地址扩充服务不可用（" + response.status + "）");
    return result;
  }

  async function refresh() {
    clearTimeout(timer);
    try {
      data.value = await request();
      if (selected.value) selected.value = located.value.find(row => row.id === selected.value.id) || null;
    } catch (err) {
      error.value = err.message;
    }
    if (active.value || open.value) timer = setTimeout(refresh, 3500);
  }

  function show(id) {
    selected.value = located.value.find(row => row.id === id) || null;
    if (selected.value) closeOtherDetail();
  }

  function zoom(row) {
    visible.value = true;
    open.value = false;
    selectedVideo.value = null;
    show(row.id);
    getMap()?.flyTo([row.latitude, row.longitude], 17, {duration: 0.55});
  }

  async function toggleQueue() {
    open.value = !open.value;
    if (open.value) {
      selected.value = null;
      error.value = "";
      await refresh();
    }
  }

  async function operate(action) {
    error.value = "";
    busy.value = true;
    try {
      await request("/jobs", {action, jobId: data.value?.job?.id});
      await refresh();
    } catch (err) {
      error.value = err.message;
    } finally {
      busy.value = false;
    }
  }

  async function inspect(row) {
    selectedVideo.value = null;
    const current = ++sequence;
    error.value = "";
    try {
      const record = await request("/videos/" + row.id);
      if (current === sequence) selectedVideo.value = {...record, label: row.label};
    } catch (err) {
      if (current === sequence) error.value = err.message;
    }
  }

  function edit(row, video) {
    const editable = row ? JSON.parse(JSON.stringify(row)) : {
      name: video?.titleName || "", city: video?.city || "", province: "", address: "",
      addressEvidence: {url: "", excerpt: ""}, coordinates: {url: "", system: "GCJ-02", precision: "shop", longitude: "", latitude: ""},
      videos: [{id: video?.id || "", identity: {url: video?.url || "", excerpt: ""}}]
    };
    form.value = {id: row?.id || "new", version: row?.version || null, restaurant: editable};
  }

  async function save(action, item = form.value) {
    if (!item) return;
    error.value = "";
    busy.value = true;
    try {
      await request("/restaurants/" + item.id, {action, version: item.version, restaurant: action === "save" ? item.restaurant : undefined});
      form.value = null;
      selectedVideo.value = null;
      tab.value = action === "withdraw" ? "withdrawn" : "located";
      await refresh();
    } catch (err) {
      error.value = err.message;
    } finally {
      busy.value = false;
    }
  }

  watch([located, visible, () => filters.keyword, () => filters.province, () => filters.cuisine, () => filters.rating, () => filters.price], syncMarkers);
  watch([tab, query, city], () => {
    limit.value = 40;
    selectedVideo.value = null;
    sequence++;
  });
  return {data, open, visible, selected, selectedVideo, query, city, tab, limit, error, busy, form,
    tabs, active, knownCities, located, rows, refresh, zoom, toggleQueue, operate, inspect, edit, save};
}

