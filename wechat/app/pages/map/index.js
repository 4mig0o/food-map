const db = require('../../lib/catalog')
const covers = require('../../map-covers/index')

const WIDTH = 76
const HEIGHT = 42
const GAP_X = WIDTH + 12
const GAP_Y = HEIGHT + 32

function project(row, scale) {
  const world = 256 * Math.pow(2, scale)
  const sin = Math.sin(Math.max(-85, Math.min(85, row.latitude)) * Math.PI / 180)
  return {
    x: world * (row.longitude + 180) / 360,
    y: world * (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI))
  }
}

function group(rows, scale) {
  const groups = []
  for (const row of rows) {
    const point = project(row, scale)
    const near = groups.find(g => Math.abs(g.x - point.x) < GAP_X && Math.abs(g.y - point.y) < GAP_Y)
    if (near) near.rows.push(row)
    else groups.push({ ...point, rows: [row] })
  }
  return groups.map(g => g.rows)
}

function inView(row, bounds, padding = 0) {
  if (!bounds || !bounds.southwest || !bounds.northeast) return true
  const sw = bounds.southwest, ne = bounds.northeast
  if (![sw.latitude, ne.latitude, sw.longitude, ne.longitude].every(Number.isFinite)) return true
  const height = ne.latitude - sw.latitude
  if (row.latitude < sw.latitude - height * padding || row.latitude > ne.latitude + height * padding) return false
  const width = ne.longitude >= sw.longitude ? ne.longitude - sw.longitude : ne.longitude + 360 - sw.longitude
  const offset = ((row.longitude - sw.longitude) % 360 + 360) % 360
  return offset <= width * (1 + padding) || offset >= 360 - width * padding
}

function marker(rows, id) {
  const first = rows[0]
  const cover = covers[first.id]
  const multiple = rows.length > 1
  const name = Array.from(first.name)
  const limit = multiple ? 4 : 6
  const shortName = name.slice(0, limit).join('') + (name.length > limit ? '…' : '')
  const caption = multiple ? shortName + ' ' + rows.length + '家' : shortName
  return {
    id, latitude: first.latitude, longitude: first.longitude, zIndex: 2,
    iconPath: cover || '/pin.png', width: cover ? WIDTH : 20, height: cover ? HEIGHT : 25,
    anchor: { x: 0.5, y: 1 },
    label: { content: caption, anchorX: -WIDTH / 2,
      anchorY: 1, color: multiple ? '#86381d' : '#402e25', bgColor: '#fff9ef',
      borderRadius: 4, fontSize: 10, padding: 2 }
  }
}

Page({
  data: { latitude: 34, longitude: 110, scale: 4, markers: [], members: [], loading: true },
  onLoad() { this.load() },
  async load() {
    this.setData({ loading: true, error: '' })
    try {
      const all = await db.index()
      this.locations = all.filter(r => Number.isFinite(r.latitude) && Number.isFinite(r.longitude))
        .sort((a, b) => Number(Boolean(covers[b.id])) - Number(Boolean(covers[a.id])))
      this.draw(this.data.scale)
    } catch (error) { this.setData({ error: '地图数据加载失败，请重试' }) }
    finally { this.setData({ loading: false }) }
  },
  draw(scale, bounds) {
    const rows = this.locations || []
    if (!this.markerIds) this.markerIds = new Map()
    for (const row of rows) {
      if (!this.markerIds.has(row.id)) this.markerIds.set(row.id, this.markerIds.size + 1)
    }
    // A newly separated neighbour must not take over a cover the user is zooming into.
    const keep = new Set()
    if (scale >= this.lastScale && this.groups) {
      for (const members of this.groups) keep.add(members[0].id)
    }
    const visible = [], newlyVisible = [], outside = [], newlyOutside = []
    for (const row of rows) {
      const retained = keep.has(row.id)
      if (inView(row, bounds)) (retained ? visible : newlyVisible).push(row)
      else (retained ? outside : newlyOutside).push(row)
    }
    this.groups = group(visible.concat(newlyVisible, outside, newlyOutside), scale)
    this.lastScale = scale
    // Clustering chooses which coordinates get photographs. Every distinct
    // location keeps a tappable native marker even during camera transitions.
    const sites = new Map()
    for (const row of rows) {
      const key = row.latitude + ',' + row.longitude
      if (!sites.has(key)) sites.set(key, [])
      sites.get(key).push(row)
    }
    const coversBySite = new Map()
    for (const members of this.groups) {
      const first = members[0]
      if (inView(first, bounds, 0.5)) coversBySite.set(first.latitude + ',' + first.longitude, members)
    }
    const markers = []
    this.byMarker = new Map()
    for (const [key, site] of sites) {
      const first = site[0]
      const id = this.markerIds.get(first.id)
      const members = coversBySite.get(key)
      this.byMarker.set(id, members || site)
      markers.push(members ? marker(members, id) : {
        id, latitude: first.latitude, longitude: first.longitude,
        iconPath: '/pin.png', width: 12, height: 15, anchor: {x: 0.5, y: 1}, zIndex: 1
      })
    }
    markers.sort((a, b) => a.id - b.id)
    const signature = JSON.stringify(markers)
    if (signature !== this.markerSignature) {
      this.markerSignature = signature
      this.setData({ markers })
    }
  },
  region(e) {
    if (!this.locations) return
    const phase = (e.detail && e.detail.type) || e.type
    if (phase !== 'begin' && phase !== 'end') return
    const request = this.scaleRequest = (this.scaleRequest || 0) + 1
    if (phase === 'begin') return
    let ctx
    const read = method => new Promise(resolve => {
      if (!ctx) ctx = wx.createMapContext('shops', this)
      ctx[method]({success:resolve, fail:()=>resolve(null)})
    })
    const detail = e.detail || {}
    return Promise.all([
      Number.isFinite(detail.scale) ? {scale:detail.scale} : read('getScale'),
      detail.region || read('getRegion')
    ]).then(([zoom, bounds]) => {
      if (request === this.scaleRequest) this.draw(zoom && Number.isFinite(zoom.scale) ? zoom.scale : this.lastScale, bounds)
    })
  },
  select(e) {
    const members = this.byMarker && this.byMarker.get(Number(e.detail.markerId))
    if (!members) return
    if (members.length === 1) {
      wx.navigateTo({ url: db.storePath(members[0].id) })
      return
    }
    const points = members.map(({ latitude, longitude }) => ({ latitude, longitude }))
    const items = members.map(({ id, name, city }) => ({ id, name, city, cover: covers[id] || '' }))
    this.setData({ members: items }, () => {
      const first = points[0]
      if (points.every(p => p.latitude === first.latitude && p.longitude === first.longitude)) {
        this.setData({ ...first, scale: 18 })
      } else {
        wx.createMapContext('shops', this).includePoints({ points, padding: [64, 48, 40, 48] })
      }
    })
  },
  close() { this.setData({ members: [] }) },
  open(e) { wx.navigateTo({ url: db.storePath(e.currentTarget.dataset.id) }) }
})
