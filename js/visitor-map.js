/* Cluster nearby store locations at the current Leaflet zoom. */
function visitorPoint(store) {
  const { latitude, longitude } = store;
  return Number.isFinite(latitude) && Math.abs(latitude) <= 90 &&
    Number.isFinite(longitude) && Math.abs(longitude) <= 180 ? [latitude, longitude] : null;
}

function createVisitorMap(onStore, onGroup, onTileError) {
  const map = L.map('visitor-map', {zoomControl:false, maxZoom:18}).setView([34.5,105],4);
  L.control.zoom({position:'topright'}).addTo(map);
  L.tileLayer('https://webrd04.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}', {
    attribution:'高德地图', maxZoom:18
  }).on('tileerror',()=>onTileError(true)).on('tileload',()=>onTileError(false)).addTo(map);
  const pins = L.layerGroup().addTo(map);
  let rows = [], selectedId = '';
  let renderedRows, renderedId, renderedZoom;
  function render() {
    if (renderedRows===rows && renderedId===selectedId && renderedZoom===map.getZoom()) return;
    renderedRows=rows; renderedId=selectedId; renderedZoom=map.getZoom();
    pins.clearLayers();
    const groups = [], buckets = new Map(), spacing = 46;
    for (const row of rows) {
      const coords = visitorPoint(row);
      if (!coords) continue;
      const p = map.project(coords), x = Math.floor(p.x/spacing), y = Math.floor(p.y/spacing);
      let group;
      for (let dx=-1; dx<=1 && !group; dx++) {
        for (let dy=-1; dy<=1 && !group; dy++) {
          group = buckets.get([x+dx,y+dy].join(','))?.find(g => g.anchor.distanceTo(p)<spacing);
        }
      }
      if (!group) {
        group = {anchor:p, rows:[], coords:[]};
        groups.push(group);
        const key = [x,y].join(',');
        if (!buckets.has(key)) buckets.set(key,[]);
        buckets.get(key).push(group);
      }
      group.rows.push(row);
      group.coords.push(coords);
    }
    for (const group of groups) {
      const first = group.rows[0], n = group.rows.length, multiple = n>1;
      const active = group.rows.some(r=>r.id===selectedId);
      const bounds = L.latLngBounds(group.coords);
      const label = multiple ? n+' 家店铺' : first.name;
      const icon = L.divIcon({className:'store-pin '+(multiple?'cluster':first.addressOnly?'address-pin':'single-pin')+(active?' current':''),
        html:multiple?String(n):'',iconSize:[44,44],iconAnchor:[22,22]});
      const marker = L.marker(bounds.getCenter(),{icon,title:label,alt:label}).addTo(pins);
      marker.getElement().dataset.count = String(n);
      marker.on('click',()=>{
        if (!multiple) onStore(first);
        else if (map.getZoom()>=map.getMaxZoom()) onGroup(group.rows);
        else map.setView(bounds.getCenter(),Math.min(map.getMaxZoom(), Math.max(map.getZoom()+1,map.getBoundsZoom(bounds,false,[60,60]))));
      });
    }
  }
  map.on('zoomend',render);
  return {
    update(list,id,move) {rows=list;selectedId=id;move?.();render();},
    fit(list) {
      const positions=list.map(visitorPoint).filter(Boolean);
      if(positions.length) map.fitBounds(positions,{padding:[32,32],maxZoom:14,animate:false});
    },
    focus(row) {const p=visitorPoint(row);if(p) map.setView(p,row.approximateLocation?12:16,{animate:false});},
    snapshot() {const {lat,lng}=map.getCenter();return {lat,lng,zoom:map.getZoom()};},
    restore(pos) {if(pos) map.setView([pos.lat,pos.lng],pos.zoom,{animate:false});},
    resize() {map.invalidateSize({pan:false});}
  };
}
