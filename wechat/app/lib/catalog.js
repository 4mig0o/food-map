const config = require('../config')
const sample = require('../sample/data')
const publicRoot = 'https://4mig0o.github.io/food-map/'
function cityKey(city) {
  return (city || '').replace(/^(.{2,})市$/, '$1')
}
function quoteSource(meta) {
  if (!meta || !Number.isFinite(meta.startTime) || !Number.isFinite(meta.endTime) ||
      meta.startTime < 0 || meta.endTime <= meta.startTime) return ''
  const time = t => Math.floor(t / 60) + ':' + String(Math.floor(t % 60)).padStart(2,'0')
  const source = {'original-media':'原片核对','text-transcript':'文字转录'}[meta.method]
  return (source || '视频片段') + ' · ' + time(meta.startTime) + '–' + time(meta.endTime)
}
let indexPromise
let initialized = false
function fileId(path) {
  return config.root.replace(/\/$/, '') + '/' + path
}
async function readCloud(path) {
  if (!initialized) {
    wx.cloud.init({env: config.env})
    initialized = true
  }
  const file = await wx.cloud.downloadFile({fileID: fileId(path)})
  try {
    const fs = wx.getFileSystemManager()
    return JSON.parse(fs.readFileSync(file.tempFilePath, 'utf8'))
  } finally {
    wx.getFileSystemManager().unlink({filePath:file.tempFilePath,fail:()=>{}})
  }
}
function index() {
  if (!indexPromise) {
    indexPromise = (config.root ? readCloud('index.json') : Promise.resolve(sample.index))
      .catch(error => { indexPromise = null; throw error })
  }
  return indexPromise
}
async function detail(id) {
  if (!(await index()).some(row => row.id === id)) return null
  const row = config.root ? await readCloud('stores/' + id + '.json') : sample.stores[id]
  if (!row || row.id !== id) throw Error('门店资料不一致')
  function media(path) {
    if (!path) return ''
    if (config.root) return fileId(path)
    return path.startsWith('assets/images/') ? (config.imageRoot || publicRoot) + path.split('/').map(encodeURIComponent).join('/') : path
  }
  return {...row, quoteSources:(row.quotes || []).map((_, i)=>quoteSource((row.quoteMeta || [])[i])), cover:media(row.cover), dishes:row.dishes.map(d => {
    const symbol = {HKD:'HK$',CNY:'¥',THB:'฿',MOP:'MOP$',KRW:'₩'}[d.priceCurrency]
    const unit = (d.priceUnit || '').match(/[/／].+$/)
    const priceText = typeof d.price === 'number' ? (symbol || '') + d.price + (symbol ? '' : '（币种待核对）') + (unit ? unit[0] : '') : ''
    return {...d, image:media(d.image), priceText}
  })}
}
function matches(row, city, query) {
  return (!city || cityKey(row.city) === cityKey(city)) && (!query || [row.name,row.city,row.address,row.cuisine,...row.dishNames].some(t => (t || '').toLowerCase().includes(query.trim().toLowerCase())))
}
function storePath(id) { return '/pages/store/index?id='+encodeURIComponent(id) }
module.exports = { cityKey, index, detail, matches, storePath, trial: !config.root }
