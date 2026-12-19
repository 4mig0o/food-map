const db=require('../../lib/catalog')
Page({
  data:{loading:true,store:null,failedImages:[]},
  onLoad(options){
    const stack = getCurrentPages()
    const previous = stack.length > 1 && stack[stack.length - 2].route
    this.setData({backLabel: previous === 'pages/find/index' ? '返回找店' : previous ? '返回地图' : '查看地图'})
    this.id = options.id
    this.load()
  },
  back(){
    const map = () => wx.switchTab({url:'/pages/map/index'})
    if (getCurrentPages().length > 1) wx.navigateBack({delta:1,fail:map})
    else map()
  },
  imageFailed(e){
    this.setData({['failedImages[' + Number(e.currentTarget.dataset.index) + ']']:true})
  },
  retryImage(e){
    this.setData({['failedImages[' + Number(e.currentTarget.dataset.index) + ']']:false})
  },
  async load(){
    this.setData({loading:true,error:''})
    try{
      const store=await db.detail(this.id)
      this.setData({store,missing:!store})
      if(store){wx.setNavigationBarTitle({title:store.name});wx.showShareMenu({menus:['shareAppMessage']})}
    }catch{this.setData({error:'门店详情加载失败，请重试'})}
    finally{this.setData({loading:false})}
  },
  find(){wx.switchTab({url:'/pages/find/index'})},
  copy(){wx.setClipboardData({data:this.data.store.address,fail:()=>wx.showToast({title:'复制失败，请长按地址',icon:'none'})})},
  navigate(){const s=this.data.store;if(!s || s.precision!=='shop')return;wx.openLocation({latitude:s.latitude,longitude:s.longitude,name:s.name,address:s.address,scale:17,fail:()=>wx.showToast({title:'无法打开地图，可复制地址',icon:'none'})})},
  preview(e){
    const s=this.data.store,urls=[s.cover,...s.dishes.map(d=>d.image)].filter(Boolean)
    wx.previewImage({current:e.currentTarget.dataset.image,urls,fail:()=>wx.showToast({title:'图片加载失败',icon:'none'})})
  },
  onShareAppMessage(){const s=this.data.store;return s?{title:s.name,path:db.storePath(s.id)}:{title:'探店地图',path:'/pages/find/index'}}
})
