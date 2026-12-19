const db = require('../../lib/catalog')
Page({
  data:{city:'',query:'',cities:[],rows:[],count:0,loading:true,trial:db.trial},
  onLoad(){ this.load() },
  async load(){
    this.setData({loading:true,error:''})
    try{
      this.all = await db.index()
      this.setData({cities:['全部城市',...Array.from(new Set(this.all.map(r=>db.cityKey(r.city)).filter(Boolean))).sort()]})
      this.filter()
    } catch {this.setData({error:'门店清单加载失败，请重试'})}
    finally {this.setData({loading:false})}
  },
  selectCity(e){this.setData({city:this.data.cities[e.detail.value] === '全部城市' ? '' : this.data.cities[e.detail.value]}); this.filter()},
  search(e){this.setData({query:e.detail.value}); this.filter()},
  filter(){this.results=(this.all || []).filter(r=>db.matches(r,this.data.city,this.data.query));this.setData({count:this.results.length,rows:this.results.slice(0,40)})},
  onReachBottom(){if(this.results)this.setData({rows:this.results.slice(0,this.data.rows.length+40)})},
  open(e){wx.navigateTo({url:db.storePath(e.currentTarget.dataset.id)})}
})
