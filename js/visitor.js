const {ref,computed,nextTick,onMounted,watch} = Vue;
// Native lazy loading may fetch several screens of full-size video covers.
const coverObserver=new IntersectionObserver(entries=>{
  for(const {target,isIntersecting} of entries) {
    if(!isIntersecting) continue;
    target.src=target.dataset.cover;
    coverObserver.unobserve(target);
  }
},{rootMargin:'100px'});
const listCover={
  mounted(el,{value}) {el.dataset.cover=value;coverObserver.observe(el);},
  updated(el,{value,oldValue}) {
    if(value===oldValue) return;
    el.hidden=false;el.removeAttribute('src');el.dataset.cover=value;coverObserver.observe(el);
  },
  unmounted(el) {coverObserver.unobserve(el);}
};
Vue.createApp({directives:{listCover},setup() {
  const initial=new URLSearchParams(location.search);
  const stores=Vue.shallowRef([]);
  const query=ref(initial.get('q')||''), region=ref(initial.get('province')||'');
  const city=ref(initial.get('city')||''), cuisine=ref(initial.get('cuisine')||'');
  const limit=ref(40), selected=ref(null), preview=ref(null), choices=ref([]), view=ref(initial.get('view')==='map'?'map':'list');
  const message=ref('正在加载店铺…'), failed=ref(false), tileError=ref(false), filtersOpen=ref(false);
  const draft=ref({}), panel=ref(null);
  const media=matchMedia('(max-width:767px)'), mobile=ref(media.matches);
  let map, restoring=false, ready=false;
  const sorted = values => [...new Set(values.filter(Boolean))].sort((a,b)=>a.localeCompare(b,'zh-CN'));
  const regionKey = value => (value || '').replace(/^(北京|上海|天津|重庆)市$/, '$1').replace(/^(.{2,})省$/, '$1');
  const regions=computed(()=>sorted(stores.value.map(r=>regionKey(r.province))));
  const cityKey = value => (value || '').replace(/^(.{2,})市$/, '$1');
  const citiesFor = province => sorted(stores.value.filter(r=>!province || regionKey(r.province)===regionKey(province)).map(r=>cityKey(r.city)));
  const cities=computed(()=>citiesFor(region.value));
  const draftCities=computed(()=>citiesFor(draft.value.province));
  const cuisines=computed(()=>sorted(stores.value.map(r=>r.cuisine)));
  const needle=computed(()=>query.value.trim().toLowerCase());
  const hitDish = r => needle.value && r.dishes.find(d=>d.name?.toLowerCase().includes(needle.value))?.name;
  const matches=computed(()=>stores.value.filter(r=>
    (!region.value || regionKey(r.province)===region.value) && (!city.value || cityKey(r.city)===cityKey(city.value)) &&
    (!cuisine.value || r.cuisine===cuisine.value) && (!needle.value ||
      [r.name,r.city,r.address,r.province].some(v=>v?.toLowerCase().includes(needle.value)) || hitDish(r))));
  const filtered=computed(()=>Boolean(needle.value || region.value || city.value || cuisine.value));
  const overview=()=>({lat:33,lng:110,zoom:innerWidth>=1200?5:4});
  const publicMap='https://4mig0o.github.io/food-map/';
  const shareNote=ref(''), manualText=ref(''), sharing=ref(false), missingStore=ref('');
  let publishedRequest, generation=0;
  watch(selected,()=>{
    generation++;shareNote.value='';manualText.value='';sharing.value=false;
  },{flush:'sync'});
  function publishedIds() {
    if(!publishedRequest) publishedRequest=fetch(new URL('stores.json',publicMap),{signal:AbortSignal.timeout(10000)})
      .then(async response=>{
        if(!response.ok) throw Error('Public snapshot unavailable');
        return new Set((await response.json()).stores.map(row=>row.id));
      }).catch(error=>{publishedRequest=null;throw error;});
    return publishedRequest;
  }
  async function copyShare(text, token=generation, prefix='') {
    try {
      await navigator.clipboard.writeText(text);
      if(token===generation) shareNote.value=prefix+(text.includes(publicMap)?'已复制店名、地址和链接':'已复制店铺信息');
    } catch {
      if(token===generation) {manualText.value=text;shareNote.value=prefix+'请手动复制下方文字';}
    }
  }
  async function shareStore() {
    if(sharing.value || !selected.value) return;
    const row=selected.value, token=generation;
    const text=[row.name,row.address].filter(Boolean).join('\n');
    sharing.value=true;shareNote.value='';manualText.value='';
    try {
      if(location.origin!==new URL(publicMap).origin) {
        let reason='';
        try {if(!(await publishedIds()).has(row.id)) reason='这家店尚未发布到公网';}
        catch {reason='暂时无法确认公网链接';}
        if(token!==generation) return;
        if(reason) {shareNote.value=reason;manualText.value=text;return;}
      }
      const link=new URL(publicMap);link.searchParams.set('store',row.id);
      const full=text+'\n'+link.href;
      if(typeof navigator.share==='function') {
        try {await navigator.share({title:row.name,text,url:link.href});}
        catch(error) {
          if(token===generation && error.name!=='AbortError') {manualText.value=full;shareNote.value='可复制下方内容分享';}
        }
      } else await copyShare(full,token);
    } finally {if(token===generation) sharing.value=false;}
  }
  function url() {
    const u=new URL(location.href);
    for(const [key,val] of Object.entries({q:query.value,province:region.value,city:city.value,
      cuisine:cuisine.value,view:view.value==='map'?'map':'',store:selected.value?.id})) {
      if(val) u.searchParams.set(key,val); else u.searchParams.delete(key);
    }
    return u;
  }
  function context(focus) {
    return {limit:limit.value,scroll:panel.value.scrollTop,focus,position:map.snapshot()};
  }
  function setView(value) {
    view.value=value; preview.value=null; choices.value=[];
    history.replaceState(history.state,'',url());
    nextTick(()=>map.resize());
  }
  function open(row) {
    const switching=Boolean(selected.value);
    const previous=switching ? history.state?.browse : context(row.id);
    if(!switching) history.replaceState({browse:previous},'',url());
    selected.value=row; preview.value=null; choices.value=[]; filtersOpen.value=false;
    if(switching) history.replaceState({...history.state,browse:previous},'',url());
    else history.pushState({fromList:true,browse:previous},'',url());
    nextTick(()=>{panel.value.scrollTop=0;document.querySelector('.back').focus({preventScroll:true});map.resize();map.focus(row);map.update(matches.value,row.id);});
  }
  function close() {
    if(history.state?.fromList) return history.back();
    selected.value=null;
    history.replaceState({},'',url());
    restore();
  }
  async function restore() {
    restoring=true;
    const p=new URL(location.href).searchParams, ctx=history.state?.browse;
    query.value=p.get('q')||'';region.value=regionKey(p.get('province'));city.value=cityKey(p.get('city'));
    cuisine.value=p.get('cuisine')||'';view.value=p.get('view')==='map'?'map':'list';
    limit.value=ctx?.limit||40;
    selected.value=stores.value.find(r=>r.id===p.get('store'))||null;
    missingStore.value=p.has('store') && !selected.value?'这家店的分享链接已失效，可以搜索其他店铺':'';
    if(missingStore.value) history.replaceState({},'',url());
    preview.value=null;choices.value=[];filtersOpen.value=false;
    await nextTick();
    map.resize();
    map.update(matches.value,selected.value?.id,()=>{
      if(selected.value) map.focus(selected.value);
      else if(ctx?.position) map.restore(ctx.position);
      else if(filtered.value) map.fit(matches.value);
      else map.restore(overview());
    });
    if(selected.value) panel.value.scrollTop=0;
    else {
      panel.value.scrollTop=ctx?.scroll||0;
      if(ctx?.focus) {
        const target=mobile.value && view.value==='map' ? document.querySelector('.view-toggle') :
          document.getElementById('result-'+ctx.focus);
        target?.focus({preventScroll:true});
      }
    }
    restoring=false;
  }
  function reset() {query.value='';region.value='';city.value='';cuisine.value='';filtersOpen.value=false;}
  function editFilters() {
    draft.value={province:region.value,city:city.value,cuisine:cuisine.value};filtersOpen.value=!filtersOpen.value;
  }
  function applyFilters() {
    region.value=draft.value.province;city.value=draft.value.city;cuisine.value=draft.value.cuisine;filtersOpen.value=false;
  }
  function quoteLabel(meta) {
    const stamp=t=>Math.floor(t/60)+':'+String(Math.floor(t%60)).padStart(2,'0');
    return (meta.method==='original-media'?'原片核对':'文字转录')+' · '+stamp(meta.startTime)+'–'+stamp(meta.endTime);
  }
  function precise(r) {return Boolean(r.routeUrl && !r.approximateLocation && r.coordinatePrecision==='shop');}
  function route(r) {return precise(r)?r.routeUrl:'https://www.google.com/maps/search/?api=1&query='+encodeURIComponent([r.name,r.city,r.address].filter(Boolean).join(' '));}
  const foreign=r=>/香港|澳门|澳門|海外|台湾|臺灣/.test(r.province||'');
  const photoDialog=ref(null), photo=ref(null), photoFailed=ref(false);
  async function showDishPhoto(dish) {
    photo.value=dish;
    photoFailed.value=false;
    await nextTick();
    photoDialog.value?.showModal();
  }
  function price(dish,row) {
    const amount=FoodMapPrices.format(dish,foreign(row));
    const unit=(dish.priceUnit||'').match(/[/／].+$/)?.[0] || '';
    return amount ? amount+unit : '';
  }
  async function load() {
    failed.value=false; message.value='正在加载店铺…';
    try {
      const response=await fetch(document.documentElement.dataset.storesUrl || './api/visitor/stores');
      if(!response.ok) throw Error(String(response.status));
      const data=await response.json();
      if(!Array.isArray(data.stores)) throw Error('invalid stores');
      stores.value=data.stores;message.value='';await restore();ready=true;
    } catch {failed.value=true;message.value='店铺加载失败，请检查地图服务。';}
  }
  watch([query,region,city,cuisine],async ()=>{
    if(restoring) return;
    limit.value=40;preview.value=null;choices.value=[];
    history.replaceState({},'',url());
    if(!ready) return;
    await nextTick();
    map.update(matches.value,'',()=>{
      if(filtered.value) map.fit(matches.value); else map.restore(overview());
    });
  });
  onMounted(()=>{
    map=createVisitorMap(r=>{
      choices.value=[];
      if(mobile.value) preview.value=r; else open(r);
    },rows=>{choices.value=rows;preview.value=null;nextTick(()=>{panel.value.scrollTop=0;});},value=>tileError.value=value,()=>query.value);
    media.addEventListener('change',()=>{mobile.value=media.matches;filtersOpen.value=false;nextTick(()=>map.resize());});
    window.addEventListener('popstate',()=>{if(ready) restore();});
    load();
  });
  return {shareNote,manualText,shareStore,copyShare,sharing,missingStore,photoDialog,photo,photoFailed,showDishPhoto,query,region,city,cuisine,selected,preview,choices,view,mobile,limit,message,failed,tileError,filtered,
    filtersOpen,draft,panel,matches,regions,cities,draftCities,cuisines,load,open,close,reset,route,precise,quoteLabel,hitDish,
    setView,editFilters,applyFilters,foreign,price};
}}).mount('#visitor');
