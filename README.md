# 探店地图

将 B 站探店视频整理成一张本地运行的地图。按店名、地区和菜系浏览，查看门店地址、原视频、已核验菜品及店铺评价。单独的「新增店铺」图层展示只核实了地址的门店。

## 数据快照

2026 年 12 月 19 日发布快照有 435 家店铺，其中 425 家在主图层、10 家仅有地址。主表保存 1,943 条菜品，访客可见 1,931 条。417 段评价来自文字转录。线上版本以已发布的快照为准。

投稿按 BV 号去重，门店按实际分店和地址区分。查证时交叉使用视频画面、公开评论和地图商户资料。已核实的地址保留来源链接，门店或分店仍有疑点的记录留在待核队列。

## 公网用户版

[打开探店地图](https://4mig0o.github.io/food-map/) · [手机地图视图](https://4mig0o.github.io/food-map/?view=map)

推送到 main 后，GitHub Actions 在发布前先核对阅读稿、图片、门店数据与小程序导出结果。缺图、未跟踪图片、阅读稿尚未纳入 Git 或与暂存版本不一致 等情况会阻止发布。可在 Actions 的 Publish visitor map 查看部署状态。在本地运行 `python build_visitor_site.py _visitor_site` 可以生成本地静态预览。用 `python release_snapshot.py pages ../pages-check` 演练严格发布检查，输出目录需尚未创建。失败时查看输出目录中的 preflight.json。只纳入确认有权公开的文件。

网页与小程序配套预览请见 [微信说明](wechat/README.md)。维护版按菜品提交变化。已有记录默认保留，取消选择候选不删除已保存菜。旧客户端遇到版本提示时先保留手头编辑，再重新打开页面。维护操作仍使用本机 Python 服务。

## 快速启动

需要 Git 和 Python 3.10 或更新版本。Windows 可运行以下命令，然后双击 `start-food-map.bat`。

```powershell
git clone https://github.com/4mig0o/food-map.git
cd food-map
py -3 -m pip install -r requirements.txt
```

也可在项目目录运行 `python server.py`，再打开 [本机地图](http://127.0.0.1:4174/)。Windows 启动器在端口被占用时会提示实际地址。用 `stop-food-map.bat` 停止 Windows 启动器运行的服务，或在前台进程按 Ctrl+C。服务监听本机回环地址，在线底图和外部链接需要联网。

## 用户版与维护版

启动后，默认首页 [用户版](http://127.0.0.1:4174/) 提供店铺搜索、地区与菜系筛选、地图、地址、导航、已收录菜品及已核实的总体评价。[维护版](http://127.0.0.1:4174/maintenance.html) 保留原有视频更新、分析、核对和发布功能。若启动器提示另一端口，两页用同一端口。

手机默认打开列表，点“看地图”切换。支持按菜名搜索及按地区、城市、菜系筛选。桌面地图用视频封面展示门店，相邻门店叠成一摞，点击即可在左栏查看组内店名和地址。手机地图使用紧凑封面叠卡，点击后可在地图下方的选店卡中选择分店。点店铺详情中的菜品缩略图可查看大图，点“关闭”或按 Esc 返回。查看一家店后点“返回结果”，或用浏览器后退，可回到原卡片。复制地址栏链接可以在同一个地图服务中重新打开当前筛选或店铺。

用户版的页面、样式与交互分别在 `index.html`、`css/visitor.css`、`js/visitor.js` 和 `js/visitor-map.js`。页面通过 `GET /api/visitor/stores` 读取已发布的数据。维护版使用 `maintenance.html` 和原有脚本。两页共用本地服务，页面分离不提供公网写接口访问控制。

## 更新与分析

浏览已收录数据无需 B 站 Cookie，也无需安装语音模型。需要获取新视频时，在 Windows 双击 `设置B站更新.bat`，按本机工具提示设置 Cookie；需要分析时，在启动服务的同一个 Python 解释器中安装 `requirements-media.txt`，在地图的分析环境区配置本地 Whisper 模型。

首次运行时，旧分析面板可能显示素材待补。本机完整的缓存需要从原设备单独迁移。涉及地址、菜品和总体评价的写入流程见 [本机使用说明](本机使用说明.md)，其中按日期记录的数据与历史进度以相应时间为准。

## 接手开发

- `server.py` 提供本地服务，`index.html`、`js/`、`css/` 管理页面。
- `data/restaurants.json` 包含正式地图数据，`data/store-expansion-restaurants.json` 保存独立的地址补录。
- [项目交接](CODEX_HANDOFF.md) 记录数据口径与当前工作，[历史记录](PIPELINE_HISTORY.md) 保留早期分析和核对工作。原电脑的查证目录与分析日志在文档中用作定位材料。
- 正式地图引用的本地图片随 Git 提交。新发布菜品或封面时，检查正式数据中的新增图片路径，并用 `git add -f -- 图片路径` 精确提交该图片。Cookie、模型、视频缓存、原始截图、任务状态和备份保存在本机。
- 可运行 `python -X utf8 -m unittest test_store_expansion test_map_migration test_hk_price_save` 检查地址、迁移与保存流程。UI 回归依赖 Node.js 和 Playwright。

本仓库包含本地运行所需的代码及地图数据。地图底图、视频画面等第三方素材的权利归各自权利人。

## 建立和验证业务数据恢复点

在项目目录运行以下 PowerShell 命令。先关闭本目录的地图服务和离线维护脚本，再创建恢复点。把示例目录改成项目外的备份目录。

```powershell
$points = Join-Path $env:USERPROFILE 'Documents\FoodMapRecovery'
$point = python recovery_points.py create $points --mode full
python recovery_points.py verify $point
python recovery_points.py restore $point (Join-Path $env:TEMP ('food-map-restore-' + [guid]::NewGuid())) --project
python recovery_points.py plan $points
```

创建成功后即可重新启动地图。ZIP 内的清单记录格式版本、UTC 时间、可用的 Git 提交号，以及每份业务 JSON 的 SHA-256 或缺失状态。范围包括正式门店、确认镜像、菜品核对、总体评价、地址核验及扩充来源。第二版同时保护评价阅读稿、人工确认快照及图片清单。full 包含受保护且可读取的图片。light 为默认模式，仅记录图片摘要。请单独备份项目代码、视频、模型、分析缓存及轻量包所需图片。核对清单中的历史缺图记录。

恢复命令把校验后的内容写到一个新目录，--project 保留项目目录结构，供比对、演练或人工迁移。保留计划列出最近三个恢复点，加上最近十四个有记录的 UTC 日期每天最后一个恢复点；只列出可清理项。历史 data/backups 独立保留。
