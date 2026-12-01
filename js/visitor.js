const {ref, computed, watch, onMounted} = Vue;
Vue.createApp({setup() {
  const stores=ref([]), query=ref(''), region=ref(''), cuisine=ref(''), selected=ref(null);
  const limit=ref(40), message=ref('正在加载店铺…'), failed=ref(false), tileError=ref(false);
  let map, pins;
  const options = field => computed(() => [...new Set(stores.value.map(r=>r[field]).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'zh-CN')));
  const matches=computed(()=>stores.value.filter(r=>
    (!region.value || r.province===region.value) && (!cuisine.value || r.cuisine===cuisine.value) &&
    (!query.value || [r.name,r.province,r.city,r.address,...r.dishes.map(d=>d.name)].join(' ').toLowerCase().includes(query.value.toLowerCase()))
  ));
  function point(r) {
    const {latitude,longitude}=r;
    return Number.isFinite(latitude) && Number.isFinite(longitude) && Math.abs(latitude)<=90 && Math.abs(longitude)<=180 ? [latitude,longitude] : null;
  }
  function select(r) {
    selected.value=r;
    if(point(r)) map.setView(point(r), r.approximateLocation?11:15);
    document.querySelector('#visitor aside').scrollTop=0;
  }
  function reset() {query.value=''; region.value=''; cuisine.value='';}
  function route(r) {
    if(r.routeUrl && r.coordinatePrecision!=='building' && !r.approximateLocation) return r.routeUrl;
    return 'https://www.google.com/maps/search/?api=1&query='+encodeURIComponent([r.name,r.city,r.address].join(' '));
  }
  async function load() {
    failed.value=false; message.value='正在加载店铺…';
    try {
      const res=await fetch('./api/visitor/stores');
      if(!res.ok) throw Error(String(res.status));
      stores.value=(await res.json()).stores;
      message.value='';
    } catch {failed.value=true;message.value='店铺加载失败，请检查地图服务。';}
  }
  watch(matches, rows=>{
    limit.value=40;
    pins.clearLayers();
    const bounds=[];
    for(const row of rows) {
      const location=point(row);
      if(!location) continue;
      const name=document.createElement('span'); name.textContent=row.name;
      L.circleMarker(location,{radius:7,color:'#fff',weight:2,fillColor:row.addressOnly?'#32736a':'#bb4c28',fillOpacity:1})
        .bindTooltip(name).on('click',()=>select(row)).addTo(pins);
      bounds.push(location);
    }
    if(bounds.length && (query.value || region.value || cuisine.value)) map.fitBounds(bounds,{padding:[24,24],maxZoom:14});
    else map.setView([34.5,105],4);
  });
  onMounted(()=>{
    map=L.map('visitor-map',{zoomControl:false}).setView([34.5,105],4);
    L.control.zoom({position:'topright'}).addTo(map);
    L.tileLayer('https://webrd04.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}',{maxZoom:18,attribution:'高德地图'})
      .on('tileerror',()=>tileError.value=true).on('tileload',()=>tileError.value=false).addTo(map);
    pins=L.layerGroup().addTo(map);
    load();
  });
  return {query,region,cuisine,selected,limit,message,failed,tileError,matches,regions:options('province'),cuisines:options('cuisine'),load,select,reset,route,
    price:(dish,row)=>FoodMapPrices.format(dish,/香港|澳门|澳門|海外|台湾|臺灣/.test(row.province||''))};
}}).mount('#visitor');
