/* Cluster nearby store locations at the current Leaflet zoom. */
function visitorPoint(store) {
  const { latitude, longitude } = store;
  return Number.isFinite(latitude) && Math.abs(latitude) <= 90 &&
    Number.isFinite(longitude) && Math.abs(longitude) <= 180 ? [latitude, longitude] : null;
}

function createVisitorMap(onStore, onGroup, onTileError, searchTerm) {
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
    const desktop=matchMedia('(min-width:768px)').matches;
    const groups = [], buckets = new Map(), spacing = desktop ? 120 : 46;
    for (const row of rows) {
      const coords = visitorPoint(row);
      if (!coords) continue;
      const p = map.project(coords), x = Math.floor(p.x/spacing), y = Math.floor(p.y/spacing);
      let group;
      for (let dx=-1; dx<=1 && !group; dx++) {
        for (let dy=-1; dy<=1 && !group; dy++) {
          group = buckets.get([x+dx,y+dy].join(','))?.find(g => desktop ? Math.abs(g.anchor.x-p.x)<120 && Math.abs(g.anchor.y-p.y)<94 : g.anchor.distanceTo(p)<spacing);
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
    const term=searchTerm().trim().toLowerCase();
    for (const group of groups) {
      const first=group.rows[0], n=group.rows.length, multiple=n>1;
      const bounds=L.latLngBounds(group.coords);
      const active=group.rows.some(r=>r.id===selectedId);
      const preferred=group.rows.find(r=>r.coverImage && r.id===selectedId) ||
        (term && group.rows.find(r=>r.coverImage && r.name.toLowerCase().includes(term))) ||
        group.rows.find(r=>r.coverImage) || first;
      const label=multiple ? '附近 '+n+' 家店铺' : first.name;
      const title=multiple ? preferred.name+' · '+label : label;
      let html=multiple?String(n):'';
      if(desktop) {
        html=document.createElement('span');html.className='cover-front';
        if(preferred.coverImage) {
          const img=document.createElement('img');img.alt='';img.decoding='async';img.loading='lazy';
          img.onerror=()=>img.remove();img.src=preferred.coverImage;html.append(img);
        }
        const caption=document.createElement('span');caption.className='pin-caption';
        const name=document.createElement('b');name.textContent=preferred.name;caption.append(name);
        if(multiple) {const count=document.createElement('em');count.textContent=n+'家';caption.append(count);}
        html.append(caption);
      }
      const icon=L.divIcon({className:'store-pin '+(multiple?'cluster':first.addressOnly?'address-pin':'single-pin')+(active?' current':'')+(desktop?' cover-stack':''),
        html,iconSize:desktop?[104,80]:[44,44],iconAnchor:desktop?[52,40]:[22,22]});
      const marker=L.marker(desktop?group.coords[0]:bounds.getCenter(),{icon,title,alt:title,zIndexOffset:active?1000:0}).addTo(pins);
      marker.getElement().dataset.count = String(n);
      marker.on('click',()=>{
        if (!multiple) onStore(first);
        else if (desktop) {
          onGroup(group.rows);
          map.fitBounds(bounds,{padding:[65,55],maxZoom:18,animate:false});
        } else if (map.getZoom()>=map.getMaxZoom()) onGroup(group.rows);
        else map.setView(bounds.getCenter(),Math.min(map.getMaxZoom(), Math.max(map.getZoom()+1,map.getBoundsZoom(bounds,false,[60,60]))));
      });
    }
  }
  map.on('zoomend',render);
  map.on('dragend resize',()=>{renderedZoom=null;render();});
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
