const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const db = require('./app/lib/catalog')
const cfg = require('./app/config')
const directory = path.join(__dirname, 'app')
function page(name) {
  let definition
  global.Page = obj => { definition = obj }
  const script = './app/pages/'+name+'/index'
  delete require.cache[require.resolve(script)]
  require(script)
  return {...definition, data:{...definition.data}, setData(obj,done){Object.assign(this.data,obj); if(done)done()}}
}
test('体验包每个门店可搜索并按原 ID 分享，详情能单独冷启动', async()=>{
  const rows = await db.index()
  assert.equal(rows.length,435)
  assert.equal(new Set(rows.map(r=>r.id)).size,435)
  global.wx={showShareMenu(){},setNavigationBarTitle(){}}
  for(const r of rows){
    const p=page('store')
    p.id=r.id
    await p.load()
    assert.equal(p.data.store.name,r.name)
    assert.equal(p.data.store.address,r.address)
    assert.equal(p.onShareAppMessage().path,db.storePath(r.id))
    assert(db.matches(r,r.city,r.name))
    if(r.dishNames.length) assert(db.matches(r,r.city,r.dishNames[0]))
  }
  assert.equal(await db.detail('invalid'),null)
})
test('地图分组完整，复合点可选店，未知点位不标记', async()=>{
  const p=page('map')
  await p.load()
  assert.equal(p.locations.length,(await db.index()).filter(r=>Number.isFinite(r.latitude)&&Number.isFinite(r.longitude)).length)
  assert(p.locations.length>0); assert(p.data.markers.some(m=>m.iconPath.startsWith("/map-covers/")))
  assert.equal(p.groups.flat().length,p.locations.length)
  const overview = p.groups.length
  p.draw(15)
  assert(p.groups.length > overview)
  assert.equal(new Set(p.groups.flat().map(row => row.id)).size, p.locations.length)
  for (const marker of p.data.markers) {
    assert(fs.existsSync(path.join(directory, marker.iconPath)))
  }
  p.locations=[p.locations[0],{...p.locations[0],id:'other'}]
  p.draw(12)
  p.select({detail:{markerId:p.data.markers[0].id}})
  assert.equal(p.data.members.length,2)
  assert.equal(p.data.scale,18)
  p.locations[1] = {...p.locations[1], latitude:p.locations[0].latitude+0.001}
  let fitted
  global.wx.createMapContext = () => ({includePoints(options){fitted=options.points}})
  p.draw(10)
  assert(p.data.markers[0].label.content.includes('2家'))
  p.select({detail:{markerId:p.data.markers[0].id}})
  assert.equal(fitted.length,2)
  p.draw(18)
  assert.equal(p.data.members.length,2)
  assert(fs.existsSync(path.join(directory,p.data.markers[0].iconPath)))
})
test('地图与找店清单一致，惠德坊四道菜使用独立的公开照片', async()=>{
  const rows = await db.index()
  const map = page('map')
  await map.load()
  assert.deepEqual(new Set(map.locations.map(r=>r.id)),new Set(rows.map(r=>r.id)))
  const store = await db.detail('video-BV1o64y1A7mN')
  assert.equal(store.dishes.length,4)
  const photos = store.dishes.map(d=>d.image)
  assert.equal(new Set(photos).size,4)
  assert(photos.every(s=>s.startsWith((cfg.imageRoot || 'https://4mig0o.github.io/food-map/') + 'assets/images/analysis/BV1o64y1A7mN/')))
})
test('从地图进入详情可回到原页面，分享直达也可进入地图',()=>{
  const p = page('store')
  let result
  global.wx={navigateBack:o=>{result=o.delta},switchTab:o=>{result=o.url}}
  global.getCurrentPages=()=>[{route:'pages/map/index'},{route:'pages/store/index'}]
  p.back()
  assert.equal(result,1)
  global.getCurrentPages=()=>[{route:'pages/store/index'}]
  p.back()
  assert.equal(result,'/pages/map/index')
})
test('视口边缘优先显示可见门店，缩放后代表门店的标记 ID 稳定',async()=>{
  const p=page('map')
  p.locations=[{id:'outside',name:'西店',latitude:30,longitude:99.99},
               {id:'inside',name:'东店',latitude:30,longitude:100.01}]
  p.draw(18)
  const east=p.data.markers[1].id
  await p.region({type:'end',detail:{scale:9,region:{
    southwest:{latitude:29,longitude:100},northeast:{latitude:31,longitude:101}
  }}})
  assert.equal(p.data.markers.length,2)
  assert.equal(p.data.markers.find(m=>m.label).id,east)
  assert.deepEqual(p.byMarker.get(east).map(s=>s.id),['inside','outside'])
  p.draw(18)
  assert.equal(p.data.markers[1].id,east)
})
test('屏幕中央已显示的门店在连续放大时保留封面和点击对象',()=>{
  // C was a representative. At the next zoom, B separates from A and can absorb C.
  const p=page('map'), at=(id,x)=>({id,name:id,latitude:30,longitude:100+x*360/(256*2**10)})
  p.locations=[at('A',-100),at('B',-35),at('C',0)]
  const bounds={southwest:{latitude:29,longitude:99.7},northeast:{latitude:31,longitude:100.3}}
  p.draw(10,bounds)
  const center=p.data.markers.find(m=>m.longitude===100)
  assert.ok(center)
  for(const level of [10.25,10.75,11,12,16]){
    p.draw(level,bounds)
    assert.ok(p.data.markers.some(m=>m.id===center.id && m.longitude===100))
    assert.equal(p.byMarker.get(center.id)[0].id,'C')
    assert.deepEqual(p.groups.flat().map(r=>r.id).sort(),['A','B','C'])
  }
  let url
  global.wx={navigateTo:o=>{url=o.url}}
  p.select({detail:{markerId:center.id}})
  assert.equal(url,db.storePath('C'))
})
test('晚到的原生视口回调不会覆盖新缩放，远处的封面不占用当前地图',async()=>{
  let oldScale,oldRegion
  global.wx={createMapContext:()=>({getScale:o=>{oldScale=o.success},getRegion:o=>{oldRegion=o.success}})}
  const p=page('map')
  p.locations=[{id:'local',name:'本地',latitude:31,longitude:120},{id:'far',name:'远处',latitude:40,longitude:90}]
  const bounds={southwest:{latitude:30,longitude:119},northeast:{latitude:32,longitude:121}}
  const late=p.region({type:'end',detail:{}})
  await p.region({type:'end',detail:{scale:11.5,region:bounds}})
  oldScale({scale:4});oldRegion({southwest:{latitude:35,longitude:80},northeast:{latitude:45,longitude:95}})
  await late
  assert.equal(p.lastScale,11.5)
  assert.equal(p.data.markers.length,2)
  assert.equal(p.data.markers.find(m=>m.label).longitude,120)
  await p.region({type:'end',detail:{scale:11.5,region:{southwest:{latitude:39,longitude:89},northeast:{latitude:41,longitude:91}}}})
  assert.equal(p.data.markers.find(m=>m.label).longitude,90)
})
test('两个底栏入口分别有本地普通图标和选中图标',()=>{
  const manifest=JSON.parse(fs.readFileSync(path.join(directory,'app.json')))
  const paths=manifest.tabBar.list.flatMap(tab=>[tab.iconPath,tab.selectedIconPath])
  assert.equal(new Set(paths).size,4)
  for(const file of paths){
    const png=fs.readFileSync(path.join(directory,file))
    assert.equal(png.toString('ascii',1,4),'PNG')
    assert.equal(png.readUInt32BE(16),png.readUInt32BE(20))
    assert.ok(png.length<40000)
  }
})
test('每个原始坐标在连续缩放和过期边界下始终有可点击的原生点位',async()=>{
  const p=page('map')
  await p.load()
  assert.equal(p.locations.length,435)
  const position = r => r.latitude + ',' + r.longitude
  const sites = new Map(p.locations.map(row=>[position(row), row]))
  const initialIds = new Map(p.data.markers.map(m=>[position(m),m.id]))
  const center = p.locations[0]
  const around = (r,span) => ({
    southwest:{latitude:r.latitude-span, longitude:r.longitude-span},
    northeast:{latitude:r.latitude+span, longitude:r.longitude+span}
  })
  for (const [scale, region] of [[8,around(center,1)], [10.5,around(center,0.5)],
                                 [12,around({latitude:0,longitude:0},0.01)], [15,around(center,0.02)], [7,null]]) {
    await p.region({type:'end',detail:{scale,region:region || around(center,3)}})
    assert.equal(p.data.markers.length,sites.size)
    for(const m of p.data.markers){
      const key=position(m)
      assert.equal(m.id,initialIds.get(key))
      assert.ok(p.byMarker.get(m.id).some(row=>position(row)===key))
      assert.ok(m.width>0 && m.height>0 && fs.existsSync(path.join(directory,m.iconPath)))
    }
  }
  const pin=p.data.markers.find(m=>!m.label && p.byMarker.get(m.id).length===1)
  let url
  global.wx={navigateTo:o=>{url=o.url}}
  p.select({detail:{markerId:pin.id}})
  assert.equal(url,db.storePath(sites.get(position(pin)).id))
})

test('云端索引失败可重试；币种与图片地址保留；失效链接只读索引',async()=>{
  cfg.root='cloud://test.bucket/release';cfg.env='test'
  delete require.cache[require.resolve('./app/lib/catalog')]
  const client=require('./app/lib/catalog')
  const calls=[]
  let fail=true
  global.wx={cloud:{init(){},async downloadFile({fileID}){
    calls.push(fileID)
    if(fail){fail=false;throw Error('offline')}
    return {tempFilePath:fileID}
  }},getFileSystemManager(){return {unlink(){},readFileSync(f){
    if(f.endsWith('/index.json'))return '[{"id":"hongkong"}]'
    return JSON.stringify({id:'hongkong',dishes:[{price:32,priceCurrency:'HKD',image:'media/test.jpg'}]})
  }}}}
  await assert.rejects(client.index())
  assert.equal(await client.detail('missing'),null)
  const d=await client.detail('hongkong')
  assert.equal(d.dishes[0].priceText,'HK$32')
  assert.equal(d.dishes[0].image,cfg.root+'/media/test.jpg')
  assert.equal(calls.length,3)
})
test('应用声明中的每个页面和交互事件均存在',()=>{
  const manifest=JSON.parse(fs.readFileSync(path.join(directory,'app.json')))
  for(const route of manifest.pages){
    const config = JSON.parse(fs.readFileSync(path.join(directory, route + '.json'), 'utf8'))
    assert(config && typeof config === 'object' && !Array.isArray(config), route + ' 页面配置无效')
    const p=page(route.split('/')[1])
    const xml=fs.readFileSync(path.join(directory,route+'.wxml'),'utf8')
    for(const match of xml.matchAll(/bind\w+="(\w+)"/g))assert.equal(typeof p[match[1]],'function',route+' '+match[1])
  }
})
