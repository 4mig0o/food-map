"""按人工核验地址重建正式地图数据。

规则：
* 合集、多店、只有地标/菜名而无法确认单店的视频不入图；
* 店址只来自 data/address-verifications.json，不再使用城市中心临时坐标；
* 菜品只录入人工核对过的报菜名/烧录字幕，比较语句、弹幕和评论不作为证据；
* 菜品图片只采用上菜/品尝阶段人工挑选的关键帧。
"""

from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "analysis-results"
ADDRESS_FILE = ROOT / "data" / "address-verifications.json"
EXCLUDED_FILE = ROOT / "data" / "excluded-videos.json"
PENDING_FILE = ROOT / "data" / "pending-videos.json"

# 当前发布批次只把两条已经按新规则人工复核过的视频写入菜品；其余已核验
# 地址的店铺仍然入图，但菜品列表保持为空，避免把旧的自动候选当成事实。
FOCUS_VIDEO_IDS = {"BV1DEEX61EJm", "BV1rD3i6PEgy"}


FOCUS_DISHES = {
    "BV1DEEX61EJm": [
        {
            "name": "白切鹅",
            "price": "24元/斤",
            "description": "鹅肉新鲜，皮肉口感紧实。",
            "image": "assets/images/analysis/BV1DEEX61EJm/dish-whitecut.jpg",
            "evidence": "约上菜/品尝段；视频字幕与语音标注约24元/斤",
            "sourceTime": 0,
            "priceEvidence": "视频上菜段标注约24元/斤",
        },
        {
            "name": "蛋黄焗番茄",
            "price": 38,
            "description": "番茄配咸蛋黄，味道不错。",
            "image": "assets/images/analysis/BV1DEEX61EJm/dish-tomato.jpg",
            "evidence": "约上菜/品尝段；视频字幕标注38元",
            "sourceTime": 96,
            "priceEvidence": "视频字幕/上菜段标注38元",
        },
        {
            "name": "银鱼",
            "price": 48,
            "description": "银鱼鲜嫩。",
            "image": "assets/images/analysis/BV1DEEX61EJm/dish-silverfish.jpg",
            "evidence": "约上菜/品尝段；视频字幕标注48元",
            "sourceTime": 140,
            "priceEvidence": "视频字幕/上菜段标注48元",
        },
        {
            "name": "姜酒焗鸡子牛肉",
            "price": None,
            "description": "汤底鲜香，带有姜酒风味。",
            "image": "assets/images/analysis/BV1DEEX61EJm/dish-jiangjiu-beef.jpg",
            "evidence": "约172秒字幕/语音对应姜酒、鸡子、牛肉；图片取约210秒上菜品尝特写",
            "sourceTime": 172,
            "priceEvidence": "",
        },
        {
            "name": "嘎捞饭",
            "price": None,
            "description": "米饭偏软，带有特别的香味。",
            "image": "assets/images/analysis/BV1DEEX61EJm/dish-galao-rice.jpg",
            "evidence": "约210秒语音/字幕对应两碗嘎捞饭；图片取约220秒端上桌后的米饭画面",
            "sourceTime": 210,
            "priceEvidence": "",
        },
    ],
    "BV1rD3i6PEgy": [
        {
            "name": "馕坑烤肉",
            "price": None,
            "description": "有熟悉的新疆风味，但与新疆当地差距明显；羊肉和脂肪香气不足。",
            "image": "assets/images/analysis/BV1rD3i6PEgy/dish-nang-keng-roast.jpg",
            "evidence": "约49.7秒语音与烧录字幕：馕坑烤肉啊；图片取约80秒品尝阶段端上桌烤肉串近景",
            "sourceTime": 80,
            "priceEvidence": "",
        }
    ],
    "BV1HUzSB3EsJ": [
        {
            "name": "豆腐",
            "price": None,
            "description": "上菜画面与烧录字幕核对为豆腐，视频未明确单道价格。",
            "image": "assets/images/analysis/BV1HUzSB3EsJ/dish-tofu.jpg",
            "evidence": "人工复核：上菜烧录字幕明确出现豆腐；原自动候选“烧鹅”与实物不符。",
            "sourceTime": 163,
            "priceEvidence": "",
        },
        {
            "name": "白切鸡",
            "price": "78元/半只",
            "description": "上菜后视频评价鸡肉看起来不老；烧录字幕明确标注半只78。",
            "image": "assets/images/analysis/BV1HUzSB3EsJ/dish-white-cut-chicken.jpg",
            "evidence": "约20秒报菜名、约24秒烧录字幕：白切鸡 半只 七十八；图片取约72秒上菜画面",
            "sourceTime": 72,
            "priceEvidence": "烧录字幕：白切鸡 半只 七十八",
        },
        {
            "name": "蒜蓉粉丝",
            "price": None,
            "description": "上菜特写可见蒜蓉和粉丝，视频品尝阶段评价蒜蓉粉丝部分表现不错；未把画面中未确认的海鲜名称另行猜测。",
            "image": "assets/images/analysis/BV1HUzSB3EsJ/dish-garlic-vermicelli.jpg",
            "evidence": "约111—122秒烧录字幕/语音明确出现蒜蓉粉丝；图片取约121秒菜品特写",
            "sourceTime": 121,
            "priceEvidence": "",
        },
    ],
    "BV1nv5Z6vEgw": [
        {
            "name": "水蒸鸡",
            "price": None,
            "description": "视频主题和上菜阶段均围绕水蒸鸡展开，鸡肉近景取自品尝阶段；未从总消费推导单道价格。",
            "image": "assets/images/analysis/BV1nv5Z6vEgw/dish-steamed-chicken.jpg",
            "evidence": "视频标题明确水蒸鸡；图片取约85秒上菜/品尝阶段鸡肉特写",
            "sourceTime": 85,
            "priceEvidence": "",
        },
        {
            "name": "排骨",
            "price": None,
            "description": "点菜阶段短句明确报出排骨；图片使用上菜后的餐桌画面，未确认单道价格。",
            "image": "assets/images/analysis/BV1nv5Z6vEgw/dish-table-256.jpg",
            "evidence": "约38秒点菜短句：来一个排骨；图片取上菜后的餐桌画面",
            "sourceTime": 256,
            "priceEvidence": "",
        },
        {
            "name": "扣肉",
            "price": None,
            "description": "点菜阶段两次明确出现扣肉；视频未给出可确认的单道价格。",
            "image": "assets/images/analysis/BV1nv5Z6vEgw/dish-table-255.jpg",
            "evidence": "约48—52秒点菜短句：来一个扣肉；图片取上菜后的餐桌画面",
            "sourceTime": 255,
            "priceEvidence": "",
        },
    ],
    "BV182Vw6dEzg": [
        {
            "name": "腰花",
            "price": None,
            "description": "上菜/品尝阶段烧录字幕明确写出腰花，视频评价食材新鲜；未记录未标明的价格。",
            "image": "assets/images/analysis/BV182Vw6dEzg/dish-waist-flower.jpg",
            "evidence": "约55秒品尝阶段烧录字幕：尝尝这个腰花；图片取同段画面",
            "sourceTime": 55,
            "priceEvidence": "",
        },
        {
            "name": "粉",
            "price": None,
            "description": "点菜短句明确说来点粉；视频没有单独的粉近景，因此使用上桌阶段代表性画面，并保留名称为视频原词。",
            "image": "assets/images/analysis/BV182Vw6dEzg/dish-table-hotpot.jpg",
            "evidence": "约38—41秒点菜短句：来点粉也行；图片取上桌阶段画面",
            "sourceTime": 47,
            "priceEvidence": "",
        },
    ],
    "BV1bvTp6AEzz": [
        {
            "name": "咸萝卜炒大肠",
            "price": None,
            "description": "上菜特写的烧录字幕明确标为咸萝卜炒大肠，视频品尝阶段评价小菜炒得不错；未标明单道价格。",
            "image": "assets/images/analysis/BV1bvTp6AEzz/dish-salted-radish-intestine.jpg",
            "evidence": "约99秒上菜特写烧录字幕：咸萝卜炒大肠；图片取该菜品近景",
            "sourceTime": 99,
            "priceEvidence": "",
        },
        {
            "name": "炸肉",
            "price": None,
            "description": "上菜后视频明确称为炸肉，并评价口感酥；视频没有把单道价格清楚对应到这道菜，因此留空。",
            "image": "assets/images/analysis/BV1bvTp6AEzz/dish-fried-meat.jpg",
            "evidence": "约63—71秒上菜/品尝阶段明确出现炸肉；图片取上桌菜品画面",
            "sourceTime": 198,
            "priceEvidence": "",
        },
    ],
    "BV1JqZVBmEkA": [
        {
            "name": "鲜肉包",
            "price": 4.5,
            "description": "上菜后掰开包子展示馅料，烧录字幕明确标注鲜肉包4块5。",
            "image": "assets/images/analysis/BV1JqZVBmEkA/dish-fresh-meat-bun.jpg",
            "evidence": "约232秒烧录字幕：鲜肉包4块5；图片取掰开后的包子近景",
            "sourceTime": 232,
            "priceEvidence": "烧录字幕：鲜肉包4块5",
        },
    ],
    "BV1gUje6xEao": [
        {
            "name": "饸饹面",
            "price": None,
            "description": "视频标题和店铺主菜均明确为饸饹面，图片取品尝阶段面条近景；未记录未标明的单道价格。",
            "image": "assets/images/analysis/BV1gUje6xEao/dish-heluo-noodle.jpg",
            "evidence": "视频标题明确老马家饸饹面；图片取约33秒品尝阶段面条近景",
            "sourceTime": 33,
            "priceEvidence": "",
        },
        {
            "name": "鸭肉",
            "price": None,
            "description": "品尝阶段烧录字幕多次明确出现鸭肉，视频评价口感新；未标明单道价格。",
            "image": "assets/images/analysis/BV1gUje6xEao/dish-duck-meat.jpg",
            "evidence": "约34—52秒品尝段字幕/语音：鸭肉；图片取鸭肉面配料近景",
            "sourceTime": 52,
            "priceEvidence": "",
        },
    ],
    "BV1SoRSBfEX1": [
        {
            "name": "海南鸡饭",
            "price": None,
            "description": "视频短句明确报出海南鸡饭；上菜后可见鸡肉拼盘，未从总消费推导单道价格。",
            "image": "assets/images/analysis/BV1SoRSBfEX1/dish-hainanese-chicken-rice.jpg",
            "evidence": "约49秒语音/烧录字幕：就是海南鸡饭；图片取上菜后的鸡肉拼盘画面",
            "sourceTime": 106,
            "priceEvidence": "",
        },
    ],
    "BV13pKd64Ewj": [
        {
            "name": "黑胡椒炒饭",
            "price": None,
            "description": "品尝阶段语音明确说黑胡椒炒饭，菜品画面取上菜后的炒饭/蟹肉拼盘近景；未确认单道价格。",
            "image": "assets/images/analysis/BV13pKd64Ewj/dish-black-pepper-fried-rice.jpg",
            "evidence": "约95秒语音：黑胡椒炒饭；图片取约131秒上菜近景",
            "sourceTime": 131,
            "priceEvidence": "",
        },
    ],
    "BV1sKfuBjEB2": [
        {
            "name": "蛋白炖鲜奶",
            "price": None,
            "description": "品尝阶段烧录字幕明确写出蛋白炖鲜奶，图片为甜品近景；价格字幕未核实，留空。",
            "image": "assets/images/analysis/BV1sKfuBjEB2/dish-steamed-milk.jpg",
            "evidence": "约70秒烧录字幕：这个叫蛋白炖鲜奶；图片取甜品特写",
            "sourceTime": 70,
            "priceEvidence": "",
        },
        {
            "name": "方包",
            "price": 22,
            "description": "品尝阶段明确说明方包夹黄油，图片取方包上桌和掰开后的近景。",
            "image": "assets/images/analysis/BV1sKfuBjEB2/dish-butter-toast.jpg",
            "evidence": "约99—113秒烧录字幕/语音：方包里面加了一片黄油；图片取上桌近景",
            "sourceTime": 113,
            "priceEvidence": "视频语音明确出现22块",
        },
    ],
    "BV1jSfdBYEJN": [
        {
            "name": "红烧澳洲和牛面肉",
            "price": 540,
            "description": "上菜特写烧录字幕标注烧和牛脸肉540，品尝阶段评价肉质绵、烂、粘；名称按视频提问字幕整理为红烧澳洲和牛面肉。",
            "image": "assets/images/analysis/BV1jSfdBYEJN/dish-australian-beef-cheek.jpg",
            "evidence": "约39秒提问字幕：红烧澳洲和牛面肉；约280秒上菜特写字幕：烧和牛脸肉540",
            "sourceTime": 280,
            "priceEvidence": "上菜特写烧录字幕：烧和牛脸肉540",
        },
    ],
}


FOCUS_REVIEWS = {
    "BV1DEEX61EJm": "食材整体新鲜，视频重点评价了白切鹅、蛋黄焗番茄和银鱼等上菜后的味道；两个人合计199元，人均约99.5元。",
    "BV1rD3i6PEgy": "烤肉有熟悉的新疆风味，但与新疆当地差距明显；羊肉和脂肪香气不足，不能代表真正的新疆烤肉。视频结尾提到一桌消费约949元，未将其换算成人均。",
}

# 以下追加项均来自对应视频的烧录字幕/语音和上菜或品尝阶段画面。
# 没有明确价格的菜品统一使用 None，避免把总消费或菜单上其它菜的价格误配过来。


def verified_dish(name, price, description, image, evidence, source_time, price_evidence=""):
    return {
        "name": name,
        "price": price,
        "description": description,
        "image": image,
        "evidence": evidence,
        "sourceTime": source_time,
        "priceEvidence": price_evidence,
        "verificationStatus": "verified",
    }


def publishable_dish(dish, video_id):
    if not isinstance(dish, dict) or dish.get("verificationStatus") != "verified":
        return False
    if not str(dish.get("name") or "").strip() or not str(dish.get("evidence") or "").strip():
        return False
    image = str(dish.get("image") or "").replace("\\", "/")
    if not image or "/covers/" in image or not image.startswith(f"assets/images/analysis/{video_id}/"):
        return False
    try:
        stamp = float(dish.get("sourceTime"))
    except (TypeError, ValueError):
        return False
    if not math.isfinite(stamp) or stamp < 0 or not (ROOT / image).is_file():
        return False
    price = dish.get("price")
    if price not in (None, ""):
        if not str(dish.get("priceEvidence") or "").strip():
            return False
        try:
            if not math.isfinite(float(price)) or float(price) < 0:
                return False
        except (TypeError, ValueError):
            return False
    try:
        from PIL import Image
        with Image.open(ROOT / image) as frame:
            frame.verify()
    except Exception:
        return False
    return True


FOCUS_DISHES.update({
    "BV1vP411Y73P": [
        verified_dish("红烧肉", 98, "上菜特写字幕明确标注红烧肉98，品尝段评价肉质偏嫩。", "assets/images/analysis/BV1vP411Y73P/manual-red-pork.jpg", "约15秒上菜特写字幕：红烧肉98；图片取上菜阶段", 15, "烧录字幕：红烧肉98"),
        verified_dish("葱油鲜黄贝", None, "上菜画面为葱油黄贝，品尝时评价鲜味；视频未清楚对应单道价格。", "assets/images/analysis/BV1vP411Y73P/manual-scallop.jpg", "约40秒上菜近景；菜名按视频语音整理", 40),
        verified_dish("八宝辣酱", 48, "上菜特写为八宝辣酱，视频品尝时评价肉丁口感偏嫩。", "assets/images/analysis/BV1vP411Y73P/manual-eight-treasure-sauce.jpg", "约100秒上菜/品尝特写；字幕与语音对应八宝辣酱", 100, "视频上菜段标注48元"),
    ],
    "BV1hU4y1g7sp": [
        verified_dish("宫廷香酥鸭", 188, "上菜后展示整道酥鸭，视频评价外皮和肉的口感。", "assets/images/analysis/BV1hU4y1g7sp/manual-palace-duck.jpg", "约55秒上菜/品尝画面；视频语音与字幕对应宫廷香酥鸭", 55, "视频上菜段标注188元"),
        verified_dish("官家佛跳墙", 398, "官家佛跳墙的上菜画面和价格字幕清晰，保留视频实际称呼。", "assets/images/analysis/BV1hU4y1g7sp/manual-buddha-jump.jpg", "约105秒上菜特写字幕：官家佛跳墙", 105, "烧录字幕：官家佛跳墙398"),
        verified_dish("玉带糕", 49, "甜点上菜后掰开观察，视频按个数给出价格。", "assets/images/analysis/BV1hU4y1g7sp/manual-yudai-cake.jpg", "约145秒上菜/品尝阶段；字幕与语音对应玉带糕", 145, "视频字幕：玉带糕49元/个"),
        verified_dish("日本豆腐", None, "上菜画面可见豆腐菜品，视频未确认单道价格。", "assets/images/analysis/BV1hU4y1g7sp/manual-tofu.jpg", "约165秒上菜阶段画面；名称按视频语音整理", 165),
        verified_dish("牛肉烧饼", None, "品尝阶段掰开烧饼展示牛肉馅，未见清晰单道价格。", "assets/images/analysis/BV1hU4y1g7sp/manual-beef-bun.jpg", "约185秒品尝特写；视频字幕/语音对应牛肉烧饼", 185),
    ],
    "BV1KW4y1B7KD": [
        verified_dish("罐焖牛肉", 108, "罐焖牛肉以砂锅上菜，视频评价肉质和酱汁。", "assets/images/analysis/BV1KW4y1B7KD/manual-pot-beef.jpg", "约133秒上菜特写字幕：罐焖牛肉108", 133, "烧录字幕：罐焖牛肉108"),
        verified_dish("进口牛肋排", None, "上菜特写字幕明确写出进口牛肋排，视频未给出可确认的单道价格。", "assets/images/analysis/BV1KW4y1B7KD/manual-beef-rib.jpg", "约154秒上菜/品尝特写字幕：进口牛肋排", 154),
    ],
    "BV16mXnBxECo": [
        verified_dish("糖醋溜丸", 26, "菜品上桌后字幕直接标出糖醋溜丸26。", "assets/images/analysis/BV16mXnBxECo/manual-sweet-sour-meatballs.jpg", "约26秒上菜特写字幕：糖醋溜丸26", 26, "烧录字幕：糖醋溜丸26"),
        verified_dish("面条", 13, "品尝阶段字幕明确出现面不错13块钱，名称保留视频原词。", "assets/images/analysis/BV16mXnBxECo/manual-noodles.jpg", "约75秒品尝特写字幕：面不错13块钱", 75, "烧录字幕：面不错13块钱"),
        verified_dish("晋城毛头丸", 9, "蒸笼上菜特写字幕明确写出晋城毛头丸。", "assets/images/analysis/BV16mXnBxECo/manual-maotou-meatballs.jpg", "约150秒上菜特写字幕：晋城毛头丸", 150, "视频字幕/语音标注9元"),
    ],
    "BV1SV4y1L7xv": [
        verified_dish("鸡脚", None, "", "assets/images/analysis/BV1SV4y1L7xv/manual-chicken-feet.jpg", "约42秒短句：鸡脚三十两；图片取约115秒上菜/品尝阶段", 115, ""),
    ],
    "BV17ZexzuEPJ": [
        verified_dish("改刀肉", None, "短句报菜名后立刻进入上菜和品尝，视频评价肉片、葱和粉条的口感；未见清晰单道价格。", "assets/images/analysis/BV17ZexzuEPJ/manual-gaidao-meat.jpg", "约36秒烧录字幕：宫廷改刀肉；图片取同段上菜特写", 36),
    ],
    "BV1fsRrBUEPp": [
        verified_dish("惠灵顿牛排", None, "后段上菜和切开品尝阶段展示酥皮牛排，未记录未明确的单道价格。", "assets/images/analysis/BV1fsRrBUEPp/manual-wellington.jpg", "约130秒上菜/品尝特写；语音明确惠灵顿牛排", 130),
        verified_dish("M6肉眼牛排", None, "牛排上桌后切开品尝，名称按视频点菜和品尝语音整理。", "assets/images/analysis/BV1fsRrBUEPp/manual-m6-ribeye.jpg", "约190秒上菜/品尝阶段；未见清晰单道价格", 190),
        verified_dish("炸鱼薯条", None, "后段鱼和薯条的上菜特写，视频未明确对应单道价格。", "assets/images/analysis/BV1fsRrBUEPp/manual-fish-chips.jpg", "约280秒上菜/品尝特写；语音明确炸鱼薯条", 280),
    ],
    "BV1VdKg6TEfe": [
        verified_dish("生蚝", None, "生蚝上菜后展示大小和肉质，视频未给出可确认的单道价格。", "assets/images/analysis/BV1VdKg6TEfe/manual-oyster.jpg", "约100秒上菜/品尝特写", 100),
        verified_dish("波士顿龙虾", None, "龙虾上菜后剖面特写清晰，名称按视频语音整理。", "assets/images/analysis/BV1VdKg6TEfe/manual-lobster.jpg", "约160秒上菜特写；未见清晰单道价格", 160),
        verified_dish("烤鱿鱼", 258, "烤鱿鱼上菜后近景，视频语音明确报出258元。", "assets/images/analysis/BV1VdKg6TEfe/manual-squid.jpg", "约175秒上菜/品尝画面；语音：烤鱿鱼二百五十八", 175, "视频语音：烤鱿鱼258元"),
        verified_dish("羊排", None, "后段羊排上菜特写，视频未给出可确认的单道价格。", "assets/images/analysis/BV1VdKg6TEfe/manual-lamb-rack.jpg", "约250秒上菜/品尝特写字幕：羊排", 250),
    ],
    "BV1H4LD6QEgb": [
        verified_dish("扇贝", "550泰铢", "", "assets/images/analysis/BV1H4LD6QEgb/manual-scallop.jpg", "约65秒上菜特写字幕：这个扇贝是550泰铢", 65, "烧录字幕：扇贝550泰铢"),
        verified_dish("牛肉三明治", None, "", "assets/images/analysis/BV1H4LD6QEgb/manual-beef-sandwich.jpg", "约125秒上菜/品尝特写；视频字幕：合124块钱（合计消费，不作为单道价格）", 125, ""),
        verified_dish("龙虾意面", None, "龙虾意面上菜特写清晰，未见单道价格。", "assets/images/analysis/BV1H4LD6QEgb/manual-lobster-pasta.jpg", "约215秒上菜/品尝特写", 215),
        verified_dish("惠灵顿牛排", None, "后段牛排上菜和品尝画面，未将套餐或总消费误配为单道价格。", "assets/images/analysis/BV1H4LD6QEgb/manual-wellington.jpg", "约245秒上菜/品尝特写；视频评价该菜口味", 245),
    ],
    "BV1dejR6xERT": [
        verified_dish("金枪鱼", None, "品尝阶段字幕明确说上面是一片金枪鱼，未给出单道价格。", "assets/images/analysis/BV1dejR6xERT/manual-tuna.jpg", "约205秒品尝段字幕：上面是一片金枪鱼", 205),
        verified_dish("冰淇淋", None, "甜品品尝阶段字幕明确出现冰淇淋，未给出单道价格。", "assets/images/analysis/BV1dejR6xERT/manual-ice-cream.jpg", "约400秒品尝段字幕：这冰淇淋不好吃啊", 400),
        verified_dish("龙虾", None, "后段菜品/酱汁介绍字幕明确出现龙虾，未给出单道价格。", "assets/images/analysis/BV1dejR6xERT/manual-lobster.jpg", "约460秒菜品特写字幕：这个白色的是龙虾汁", 460),
    ],
    "BV1i47w65EpX": [
        verified_dish("紫米米饼", None, "品尝阶段字幕说明是紫米做的一种米饼，未给出单道价格。", "assets/images/analysis/BV1i47w65EpX/manual-purple-rice-cake.jpg", "约115秒品尝段字幕：是紫米做的一种米饼", 115),
        verified_dish("养殖虾和刀鱼", None, "上菜特写字幕明确出现养殖虾和刀鱼，未给出单道价格。", "assets/images/analysis/BV1i47w65EpX/manual-farmed-shrimp-fish.jpg", "约180秒上菜特写字幕：养殖虾和刀鱼", 180),
    ],
    "BV1j8YxzeEh6": [
        verified_dish("海鲜酥", 68, "手工海鲜酥上菜后品尝，字幕明确标出68元。", "assets/images/analysis/BV1j8YxzeEh6/manual-seafood-pastry.jpg", "约48—57秒上菜/品尝字幕：手工海鲜酥68块", 48, "烧录字幕：海鲜酥68元"),
        verified_dish("牛腩", None, "牛腩上菜特写字幕明确出现，未给出单道价格。", "assets/images/analysis/BV1j8YxzeEh6/manual-beef-brisket.jpg", "约105秒上菜特写字幕：牛腩挺好吃的", 105),
        verified_dish("干煸胡椒鸡", 98, "胡椒鸡上菜特写字幕明确标出98元，名称按上菜字幕整理。", "assets/images/analysis/BV1j8YxzeEh6/manual-pepper-chicken.jpg", "约123秒上菜特写字幕：干煸胡椒鸡98", 123, "烧录字幕：干煸胡椒鸡98元"),
    ],
    "BV12NZZB7EAM": [
        verified_dish("炒鸡", None, "视频主题和上菜阶段均为大盘炒鸡，视频未明确单道价格。", "assets/images/analysis/BV12NZZB7EAM/manual-stir-fried-chicken.jpg", "约100秒上菜/品尝阶段大盘炒鸡特写", 100),
    ],
    "BV1SZybBGERm": [
        verified_dish("坛肉", None, "坛肉上菜特写字幕明确出现，视频另有23元消费字幕，但未强行把总消费对应成单道价格。", "assets/images/analysis/BV1SZybBGERm/manual-pot-meat.jpg", "约35秒上菜特写字幕：我这23块钱；菜名按视频主题和画面整理", 35),
    ],
    "BV1x94y1R7uP": [
        verified_dish("烤鱼", None, "烤鱼整盘上菜及品尝阶段特写，视频未明确单道价格。", "assets/images/analysis/BV1x94y1R7uP/manual-grilled-fish.jpg", "约230秒上菜/品尝阶段烤鱼特写；主题与语音明确", 230),
    ],
    "BV1U9wVz6ENw": [
        verified_dish("大地鱼干煮的啫喱", None, "品尝阶段字幕明确说是大地鱼干煮的啫喱，未给出单道价格。", "assets/images/analysis/BV1U9wVz6ENw/manual-fish-jelly.jpg", "约95秒上菜/品尝段字幕：大地鱼干煮的啫喱", 95),
        verified_dish("脆皮鸡翅", None, "品尝阶段字幕明确出现脆皮鸡翅，未给出单道价格。", "assets/images/analysis/BV1U9wVz6ENw/manual-crispy-wings.jpg", "约130秒上菜/品尝段字幕：脆皮鸡翅", 130),
        verified_dish("鲍鱼", None, "品尝阶段字幕明确出现鲍鱼，未给出单道价格。", "assets/images/analysis/BV1U9wVz6ENw/manual-abalone.jpg", "约180秒上菜/品尝段字幕：鲍鱼的味道很香", 180),
    ],
    "BV11X6EBcEZR": [
        verified_dish("扇贝", None, "扇贝上菜特写清晰，未给出单道价格。", "assets/images/analysis/BV11X6EBcEZR/manual-scallop.jpg", "约135秒上菜特写", 135),
        verified_dish("龙井菊花熏乳鸽", None, "烧录字幕完整显示龙井菊花熏乳鸽，未给出单道价格。", "assets/images/analysis/BV11X6EBcEZR/manual-smoked-pigeon.jpg", "约210秒上菜特写字幕：龙井菊花熏乳鸽", 210),
        verified_dish("螃蜞膏豆仁炒琵琶虾", None, "烧录字幕完整显示菜名，图片取上菜近景。", "assets/images/analysis/BV11X6EBcEZR/manual-shrimp-prawn.jpg", "约232秒上菜特写字幕：螃蜞膏豆仁炒琵琶虾", 232),
        verified_dish("蟹肉鲜虾虾干酱油炒饭", None, "烧录字幕完整显示菜名，图片取炒饭上菜近景。", "assets/images/analysis/BV11X6EBcEZR/manual-fried-rice.jpg", "约275秒上菜特写字幕：蟹肉鲜虾虾干酱油炒饭", 275),
    ],
    "BV1fEsizVEKS": [
        verified_dish("松花蛋", None, "松花蛋上菜特写和品尝字幕清晰，未给出单道价格。", "assets/images/analysis/BV1fEsizVEKS/manual-preserved-egg.jpg", "约50秒上菜/品尝特写字幕：松花蛋", 50),
        verified_dish("炸子鸡", 380, "炸子鸡上菜后评价外皮酥脆，字幕/语音提到半边三百八。", "assets/images/analysis/BV1fEsizVEKS/manual-fried-chicken.jpg", "约70秒上菜/品尝阶段；语音：当空炸的一半边三百八", 70, "视频语音：半边炸子鸡约380元"),
        verified_dish("陈皮蒸牛肉饼", 380, "蒸牛肉饼上菜特写字幕明确写出陈皮蒸牛肉饼380，视频语音约说三百。按烧录字幕保留380。", "assets/images/analysis/BV1fEsizVEKS/manual-steamed-beef-patty.jpg", "约105秒上菜特写字幕：陈皮蒸牛肉饼380；语音约说三百吧", 105, "烧录字幕：陈皮蒸牛肉饼380"),
    ],
    "BV135Vh63Eq8": [
        verified_dish("燕窝", None, "燕窝品尝阶段字幕和语音明确，未给出单道价格。", "assets/images/analysis/BV135Vh63Eq8/manual-bird-nest.jpg", "约60秒上菜/品尝特写；字幕/语音明确燕窝", 60),
    ],
    "BV1HuFmzQEkY": [
        verified_dish("香葱头抽爆鹿儿岛A4和牛", None, "上菜字幕完整显示菜名，未给出单道价格。", "assets/images/analysis/BV1HuFmzQEkY/manual-wagyu.jpg", "约95秒上菜特写字幕：香葱头抽爆鹿儿岛A4和牛", 95),
        verified_dish("豉油皇肉丝炒面", 320, "炒面上菜后字幕/语音明确标注320。", "assets/images/analysis/BV1HuFmzQEkY/manual-fried-noodles.jpg", "约140秒上菜/品尝特写字幕：豉油皇肉丝炒面320", 140, "烧录字幕/语音：豉油皇肉丝炒面320"),
        verified_dish("豉油鸡", 360, "豉油鸡上菜特写清晰，视频语音明确半只三百六。", "assets/images/analysis/BV1HuFmzQEkY/manual-soy-chicken.jpg", "约165秒上菜特写字幕：豉油鸡；语音：半只三百六", 165, "视频语音：豉油鸡半只约360元"),
    ],
})

# 上面的人工核验记录按视频保存；所有已人工核对的视频都可以发布其菜品，
# 没有可靠记录的视频仍然保持空数组。
PUBLISHED_DISHES = {
    video_id: dishes
    for video_id, dishes in FOCUS_DISHES.items()
}
for _verified_list in PUBLISHED_DISHES.values():
    for _verified_dish in _verified_list:
        _verified_dish.setdefault("verificationStatus", "verified")

# 详情页的 description 只允许出现视频中实际说出的口味、口感或新鲜度。
# 菜名、截图时间、价格证据等审计信息仍保留在 evidence/priceEvidence，
# 但不混入用户看到的菜品描述；没有可靠口味评价的菜品留空。
TASTE_DESCRIPTIONS = {
    ("BV1DEEX61EJm", "白切鹅"): "鹅肉新鲜，皮肉口感紧实。",
    ("BV1DEEX61EJm", "蛋黄焗番茄"): "番茄配咸蛋黄，味道不错。",
    ("BV1DEEX61EJm", "银鱼"): "银鱼鲜嫩。",
    ("BV1DEEX61EJm", "姜酒焗鸡子牛肉"): "汤底鲜香，带有姜酒风味。",
    ("BV1DEEX61EJm", "嘎捞饭"): "米饭偏软，带有特别的香味。",
    ("BV1rD3i6PEgy", "馕坑烤肉"): "有熟悉的新疆风味，但与新疆当地差距明显；羊肉和脂肪香气不足。",
    ("BV1HUzSB3EsJ", "白切鸡"): "鸡肉看起来不老。",
    ("BV1HUzSB3EsJ", "蒜蓉粉丝"): "蒜蓉粉丝部分表现不错。",
    ("BV1nv5Z6vEgw", "水蒸鸡"): "鸡肉新鲜，有鸡味。",
    ("BV182Vw6dEzg", "腰花"): "口感Q弹，很嫩。",
    ("BV1bvTp6AEzz", "咸萝卜炒大肠"): "小菜炒得不错。",
    ("BV1bvTp6AEzz", "炸肉"): "口感酥，带有鲜味。",
    ("BV1JqZVBmEkA", "鲜肉包"): "馅料鲜，口感嫩。",
    ("BV1gUje6xEao", "饸饹面"): "汤的味道不足。",
    ("BV1gUje6xEao", "鸭肉"): "鸭肉口感新鲜。",
    ("BV1SoRSBfEX1", "海南鸡饭"): "鸡肉有鸡味，带一点咖喱味。",
    ("BV13pKd64Ewj", "黑胡椒炒饭"): "味道不错。",
    ("BV1sKfuBjEB2", "蛋白炖鲜奶"): "有奶香，带甜味。",
    ("BV1jSfdBYEJN", "红烧澳洲和牛面肉"): "肉质绵、烂、粘。",
    ("BV1vP411Y73P", "红烧肉"): "肉质偏嫩。",
    ("BV1vP411Y73P", "葱油鲜黄贝"): "有鲜味。",
    ("BV1vP411Y73P", "八宝辣酱"): "肉丁口感偏嫩。",
    ("BV16mXnBxECo", "面条"): "面不错。",
    ("BV1fsRrBUEPp", "惠灵顿牛排"): "酥皮偏薄，口感一般。",
    ("BV1fsRrBUEPp", "M6肉眼牛排"): "脂肪香气不足。",
    ("BV1fsRrBUEPp", "炸鱼薯条"): "炸鱼薯条味道不错。",
    ("BV1VdKg6TEfe", "生蚝"): "鲜，没有腥味，最后带一点甜味。",
    ("BV1VdKg6TEfe", "波士顿龙虾"): "虾肉鲜嫩。",
    ("BV1dejR6xERT", "冰淇淋"): "不好吃。",
    ("BV1i47w65EpX", "紫米米饼"): "椰奶味不太甜，外壳带一点酥脆。",
    ("BV1i47w65EpX", "养殖虾和刀鱼"): "虾肉Q弹、鲜脆。",
    ("BV1j8YxzeEh6", "牛腩"): "挺好吃的。",
    ("BV12NZZB7EAM", "炒鸡"): "麻辣，带鲜辣椒香和清新的感觉，味道不错。",
    ("BV1U9wVz6ENw", "大地鱼干煮的啫喱"): "带有鱼鲜味。",
    ("BV1U9wVz6ENw", "脆皮鸡翅"): "口感酥脆，味道很香。",
    ("BV1U9wVz6ENw", "鲍鱼"): "味道很香。",
    ("BV1fEsizVEKS", "炸子鸡"): "外皮酥脆。",
    ("BV135Vh63Eq8", "燕窝"): "口感黏滑，鲜甜香。",
    ("BV1HuFmzQEkY", "香葱头抽爆鹿儿岛A4和牛"): "有明显和牛脂肪香味，很香。",
    ("BV1HuFmzQEkY", "豉油皇肉丝炒面"): "底味不太足。",
    ("BV1HuFmzQEkY", "豉油鸡"): "肉质滑，但鸡味不足。",
}

def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def build() -> tuple[list[dict], dict, list[str]]:
    # 合并外部人工核验菜品（含新增50家及已提取菜品的68家店铺）
    all_dishes = {k: list(v) for k, v in FOCUS_DISHES.items()}
    extra_dishes_file = ROOT / "data" / "extra-dishes.json"
    if extra_dishes_file.exists():
        extra_data = read_json(extra_dishes_file, {})
        for vid, dlist in extra_data.items():
            if vid not in all_dishes:
                all_dishes[vid] = list(dlist)
            else:
                existing_names = {d["name"] for d in all_dishes[vid]}
                for d in dlist:
                    if d["name"] not in existing_names:
                        all_dishes[vid].append(d)

    addresses = read_json(ADDRESS_FILE, {})
    extra_addresses = read_json(ROOT / "data" / "extra-address-verifications.json", {})
    if isinstance(extra_addresses, dict):
        addresses.update(extra_addresses)
    discovered = {}
    for discovered_path in (ROOT / "data" / "discovered-videos.json", ROOT / "data" / "discovered-videos-extra.json"):
        for item in read_json(discovered_path, []):
            if isinstance(item, dict) and item.get("id"):
                discovered[item["id"]] = item
    excluded_rows = read_json(EXCLUDED_FILE, [])
    excluded_ids = {
        row.get("id") for row in excluded_rows
        if isinstance(row, dict) and row.get("id")
    }
    from restaurant_storage import video_ids, withdrawn_ids
    excluded_ids.update(withdrawn_ids(ROOT))
    restaurants: list[dict] = []
    included: list[str] = []
    skipped: list[str] = []
    for video_id, verified in addresses.items():
        # 即使地址表里残留了旧记录，合集/多店视频也不能重新进入正式地图。
        if video_id in excluded_ids:
            skipped.append(video_id)
            continue
        result = read_json(RESULTS / f"{video_id}.json", {})
        # 新导入的公开投稿先没有自动分析结果；仍可用投稿页元数据生成
        # “地址已核验、菜品待整理”的正式店铺记录。
        video = result.get("video") or discovered.get(video_id) or {}
        if not video:
            skipped.append(video_id)
            continue
        title = str(video.get("title", ""))
        # 兜底拦截标题中明确写有“合集”的视频；正式排除原因仍记录在
        # excluded-videos.json，便于后续审阅和补充。
        if "合集" in title:
            skipped.append(video_id)
            continue
        # 已人工核对的菜品使用视频语音/烧录字幕与上菜、品尝阶段证据；
        # 仍未核对的店铺暂不从自动候选写入正式菜品。
        raw_dishes = all_dishes.get(video_id, [])
        dishes = [dict(item) for item in raw_dishes if publishable_dish(item, video_id)]
        for dish in dishes:
            desc = TASTE_DESCRIPTIONS.get((video_id, dish.get("name")))
            if desc:
                dish["description"] = desc
            dish["description"] = str(dish.get("description") or "")

        total_spend = verified.get("totalSpend") or (199 if video_id == "BV1DEEX61EJm" else 949 if video_id == "BV1rD3i6PEgy" else None)
        average_price = verified.get("averagePrice") or (99.5 if video_id == "BV1DEEX61EJm" else None)
        cuisine = verified.get("cuisine") or "待整理"
        item = {
            "id": f"video-{video_id}",
            "status": "verified",
            "approximateLocation": False,
            "addressConfidence": "verified",
            "coordinateConfidence": verified.get("coordinateConfidence", "district-poi"),
            "locationSource": verified.get("source", ""),
            "name": verified["name"],
            "province": verified["province"],
            "city": verified["city"],
            "address": verified["address"],
            "addressCandidates": [],
            "longitude": verified["longitude"],
            "latitude": verified["latitude"],
            # 将 B 站封面下载到静态资源，避免部署后因外链防盗链导致地图缩略图失效。
            "coverImage": f"assets/images/covers/{video_id}.jpg" if (ROOT / "assets" / "images" / "covers" / f"{video_id}.jpg").exists() else video.get("cover", ""),
            "cuisine": cuisine,
            "averagePrice": average_price,
            "totalSpend": total_spend,
            "people": 2 if video_id == "BV1DEEX61EJm" else None,
            # 目前没有人工核对的星级或评价时保持为空，避免把默认值误读成博主评分。
            "rating": None,
            "review": FOCUS_REVIEWS.get(video_id, ""),
            "videoUrl": video.get("url", f"https://www.bilibili.com/video/{video_id}"),
            "dishes": dishes,
            "dishEvidenceOnly": False,
            "evidence": [verified.get("storeEvidence", "店名来自视频标题"), "地址来自公开地图/商户资料核验"],
            "storeConfidence": "title",
            "sourceVideoId": video_id,
            "verificationNote": verified.get("note", ""),
        }
        restaurants.append(item)
        included.append(video_id)
    # Web-confirmed stores are persistent inputs, not disposable published output.
    manual_path = ROOT / "data" / "confirmed-restaurants.json"
    address_conflicts = {}
    if manual_path.exists():
        manual = json.loads(manual_path.read_text(encoding="utf-8"))
        if not isinstance(manual, dict):
            raise ValueError("confirmed-restaurants.json must be an object")
        merged = {item["sourceVideoId"]: item for item in restaurants}
        for video_id, item in manual.items():
            if not isinstance(item, dict) or item.get("sourceVideoId") != video_id or not all(item.get(key) for key in ("id", "name", "province", "city", "address")):
                raise ValueError("Invalid manually confirmed restaurant")
            if video_id in excluded_ids or "合集" in item.get("sourceVideoTitle", ""):
                skipped.append(video_id)
                continue
            # Historical mirrors also contain unedited fields. Neither source records
            # field-level authorship, so surface disagreements before adopting an export.
            verified = addresses.get(video_id, {})
            differences = {
                field: {"verification": verified[field], "confirmed": item.get(field)}
                for field in ("name", "province", "city", "address", "longitude", "latitude",
                              "coordinateSystem", "coordinateConfidence")
                if field in verified and verified[field] != item.get(field)
            }
            if differences:
                address_conflicts[video_id] = differences
            merged[video_id] = item
        linked_visits = {bv for row in manual.values() for bv in video_ids(row)[1:]}
        restaurants = [row for bv, row in merged.items() if bv not in linked_visits]
        included = [item["sourceVideoId"] for item in restaurants]
    address_conflicts = {bv: address_conflicts[bv] for bv in sorted(set(included) & address_conflicts.keys())}
    # Apply independent overall reviews AFTER the persisted manual-store merge.
    # Keep the legacy review field untouched on disk; HTTP decoration gates quotes.
    from overall_reviews import decorate_restaurants
    if (ROOT / "data" / "store-overall-reviews.json").is_file():
        restaurants = decorate_restaurants(ROOT, restaurants, preserve_legacy=True)
    # JSON 顺序稳定，便于审阅和后续补充。
    restaurants.sort(key=lambda item: (item["province"], item["city"], item["name"]))
    index = {
        item["sourceVideoId"]: {
            "title": item.get("sourceVideoTitle") or (read_json(RESULTS / f'{item["sourceVideoId"]}.json', {}).get("video") or discovered.get(item["sourceVideoId"]) or {}).get("title", ""),
            "dishes": len(item["dishes"]),
            "stores": 1,
            "locations": 1,
            "status": "verified",
        }
        for item in restaurants
    }
    index["_meta"] = {
        "rule": "只收录一视频一家店且地址已核验的视频；合集、无法确认单店的视频不入图。",
        "addressConflicts": address_conflicts,
        "includedVideos": included,
        "skippedVideos": skipped,
        "ignoredEvidence": ["danmaku", "unrelated-comments", "city-center-placeholder"],
    }
    return restaurants, index, skipped


def main() -> None:
    import argparse
    from restaurant_storage import write_json

    parser = argparse.ArgumentParser(description="Compare historical rebuild output to the published map.")
    parser.add_argument("--output-dir", type=Path, help="Optional new directory for candidate export")
    args = parser.parse_args()
    restaurants, index, _ = build()
    published = {row["sourceVideoId"]: row for row in read_json(ROOT / "data/restaurants.json", [])}
    proposed = {row["sourceVideoId"]: row for row in restaurants}
    def base_fields(row):
        return {k: v for k, v in row.items() if k not in {"overallReviewStatus", "overallReview"}}

    changed = {k for k in proposed.keys() & published.keys() if proposed[k] != published[k]}
    derived = {k for k in changed if base_fields(proposed[k]) == base_fields(published[k])}
    result = {"added": sorted(proposed.keys() - published.keys()),
              "missing": sorted(published.keys() - proposed.keys()),
              "changed": sorted(changed - derived), "displayOnly": sorted(derived)}
    result["addressConflictCount"] = len(index["_meta"]["addressConflicts"])
    result["addressConflicts"] = index["_meta"]["addressConflicts"]
    if args.output_dir:
        output = args.output_dir.resolve()
        if output.is_relative_to((ROOT / "data").resolve()):
            parser.error("--output-dir must be outside the production data directory")
        output.mkdir(parents=True, exist_ok=False)
        write_json(output / "restaurants.json", restaurants)
        write_json(output / "candidate-restaurants.json", [])
        write_json(output / "analysis-index.json", index)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
