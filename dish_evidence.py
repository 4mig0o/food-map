"""Extract whole dish labels from timed visible text, without inventing names."""

from __future__ import annotations

import math
import re
from dish_context import classify
from decimal import Decimal, InvalidOperation

try:
    import cn2an
except ImportError:
    cn2an = None


NAME_END = re.compile(
    r"(?:肉丝|土豆丝|肉片|鱼片|肉丁|鸡丁|百叶|蹄筋|牛排|猪排|金包银|"
    r"豆腐|皮蛋|鸡蛋|狮子头|冬阴功|毛肚|粉丝|羊杂|牛杂|锅巴|"
    r"面|粉|饭|汤|羹|包|饼|鸡|鸭|鱼|肉|虾|菜|锅|肠|粥|酥|丸|"
    r"糕|茶|奶|汁|卷|串|肚|螺|馍|麦|卖|饺|贝|血|翅|肝|腿|排|丁|丝|片)$"
)
BAD_CONTEXT = re.compile(
    r"不是|没有|没吃|不吃|别点|没见过|闭嘴|盗版|假的|听说|平时|以前|昨天|上次|"
    r"人均|总共|一共|买单|结账|消费|这顿|这一顿|总结|套餐|整桌|"
    r"(?:啥菜|什么菜|啥东西|什么东西|排名第|第[一二两三四五六七八九十\d]+名)|"
    r"里面|里边|原料|食材|放了|撒了|加了|配了|还有一点|口感|味道|香味|"
    r"虽然|但是|因为|所以|另一|一块|这块|那块|几块|两人|俩人|两个人|"
    r"餐厅|饭店|牛肉店|烧麦店|门口|洗手间|订餐|电话|地址"
)
NAME_BAD = re.compile(
    r"^(?:我|你|他|她|它|这|那|也是|就是)|(?:也是|就是|也|是)$|有点|感觉|好像|好吃|很香|真香|好大|一些|一点|"
    r"多少|多了|吃着|吃了|块|价格|放了|撒了|然后|虽然|因为|所以|之一|下饭|稍微|给点|作品|真探|咱们|不会|不像|还有|"
    r"不长肉|尝一口|来自|看着|说实话|是什么|怎么样|比较|小包包|真的|特别|另$"
)
FOOD_NAME = re.compile(
    r"牛|羊|猪|鸡|鸭|鹅|鱼|虾|蟹|贝|螺|肠|蛋|豆腐|海参|里脊|肉|粉|面|米|饭|菜|萝卜|"
    r"包菜|酸菜|芋|薯|藕|笋|菇|菌|饼|包|饺|丸|翅|肚|筋|骨|排|酥|糕|馍|卷|串|锅|羹|粥|血|蹄|参"
)
INGREDIENTS = {"肉", "牛肉", "猪肉", "鸡肉", "鸭肉", "鱼肉", "蒜蓉", "粉丝", "葱花", "姜丝", "辣椒", "韭菜", "肉汁", "卤汁", "豆腐", "花生酱"}
GENERIC_UNPRICED_NAMES = {"蟹肉", "马肉", "牛肉", "猪肉", "鸡肉", "鸭肉", "鱼肉", "羊肉", "大菜"}
UNPRICED_PROMOTIONAL_PHRASE = re.compile(r"(?:喝酒吃|吃面喝酒|喝酒就吃|下酒吃面)")
PREFIX = re.compile(
    r"^(?:他们家(?:的)?|本店的|这家店的|我们点的|这个(?:菜)?(?:叫|是)|这道(?:菜)?(?:叫|是)|这份(?:叫|是)|"
    r"今天点的是|点的是|吃的是|这是|叫做|这个|这个叫|这道|这份|这盘|这碗|"
    r"这样的|这样|好吃|先尝一尝|尝一尝|先尝尝|尝尝|再来|来一份|"
    r"点了一个|点了一份|点了|一个|一份|一碗|一盘|个|来个|吃|叫|特色|招牌)\s*"
)
VARIANT = re.compile(r"(?:我这(?:是)?|这(?:是)?|要(?:的)?|来(?:的)?)?(小份|大份|中份|中例|小例|大例|半份|整份|半只|整只|一斤半|半斤|一斤)(?:的)?")
NUMBER = r"(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千]+)"
MONEY = re.compile(rf"(?P<symbol>[¥￥])\s*(?P<symbol_amount>{NUMBER})|(?P<amount>{NUMBER})\s*(?P<unit>块钱|元|块|钱)")
BARE_MONEY = re.compile(rf"(?P<amount>{NUMBER})(?:啊|呀|呢)?[。！!\s]*$")
PRICE_ONLY = re.compile(rf"^(?:小份|大份|一份|一碗|一盘)?\s*(?:[¥￥]\s*{NUMBER}|{NUMBER}\s*(?:块钱|元|块|钱))(?:一碗|一份|一个|一盘)?(?:啊|呀|呢|嗯|钱)*[。！!\s]*$")
DETACHED_VARIANT_PRICE = re.compile(
    r"^(?:(?:我(?:这是|这|是)?|咱们这|我们这|这个|这))?"
    r"(?P<variant>小份|大份|中份|中例|小例|大例|半份|整份|半只|整只|一斤半|半斤|一斤)(?:的)?(?P<price>.*)$"
)
UNSCOPED_SERVING_PRICE = re.compile(r"(?:一碗|一份|一盘)$")
UNSCOPED_ITEM_PRICE = re.compile(r"一个$")
ORDER_CONTEXT = re.compile(r"^(?:一个|一份|一碗|一盘|来个|来一|点了|点个|我们点|要个|要一|再来)")
PRICE_CONTEXT = re.compile(r"^(?:这盘|这碗|这份|这个|这个菜|这道菜|该菜|菜品)")
UNIT_PRICE_CONTEXT = re.compile(r"(?:论个卖|按个(?:卖|算)?|每个(?:卖|算)?)")
QUANTITY_TAIL = re.compile(r"(?P<quantity>[0-9零〇一二两三四五六七八九十百千]+)(?P<unit>个|只|碗|份|串|条|块)(?:[\u4e00-\u9fff]{1,8})?$")
NON_DISH_LABEL = re.compile(
    r"^(?:[零〇一二两三四五六七八九十百千]+种东西|几种东西|好几个菜|这顿饭|总共|一共|"
    r"个?别几个[\u4e00-\u9fff]{0,6}菜|几个[\u4e00-\u9fff]{0,4}菜|几道菜|多道菜)"
)
# A reason label is not a verdict. These contexts measure *something else*
# (a sign, another shop's advert, a comparison against a rival dish, a cell of
# a price table), so a number found there may not be attached to this dish.
#
# The menu reasons are blocked on measurement, not on principle: letting a menu
# cell donate adds exactly two rows corpus-wide and one of them is ``￥4025``,
# a two-column price read as one number. The geometric table channel
# (dish_table.py) owns the menu instead - it knows which row a price belongs to.
# "uncertain-background-text" stays open: it is the loose OCR line around the
# dish, and it is what puts 达达炒鸡's 大锅 138 on the right row.
PRICE_DONOR_BLOCKED = frozenset({
    "signage-not-order",
    "subtitle-comparison-conflict",
    "comparison-reference",
    "comparison-continuation",
    "possible-comparison",
    "menu-aligned-price-and-label-columns",
    "menu-region-layout",
    "vertical-menu-column",
    "menu-price-layout",
})


def number_value(text):
    text = str(text or "").strip()
    try:
        value = Decimal(text)
    except InvalidOperation:
        try:
            value = Decimal(str(cn2an.cn2an(text, "smart"))) if cn2an else Decimal(_chinese_number(text))
        except (ValueError, TypeError, KeyError, IndexError, InvalidOperation):
            return None
    return float(value) if value.is_finite() and 0 <= value <= 10000 else None


def _chinese_number(text):
    digits = {char: index for index, char in enumerate("零一二三四五六七八九")}
    digits.update({"〇": 0, "两": 2})
    small_units = {"十": 10, "百": 100, "千": 1000}
    large_units = {"万": 10000, "亿": 100000000}
    if not text or any(char not in digits and char not in small_units and char not in large_units for char in text):
        raise ValueError("not a Chinese number")
    total = section = digit = 0
    for char in text:
        if char in digits:
            digit = digits[char]
        elif char in small_units:
            section += (digit or 1) * small_units[char]
            digit = 0
        else:
            section = (section + digit) * large_units[char]
            total += section
            section = digit = 0
    return total + section + digit


def _price_match(line):
    half_yuan = re.search(rf"(?P<whole>{NUMBER})\s*块\s*(?P<jiao>[0-9一二三四五六七八九])(?:毛)?(?=$|\s|[，,。！!]|一(?:只|个|份|碗|盘|斤)|每(?:只|个|份|斤))", line)
    if half_yuan:
        whole = number_value(half_yuan.group("whole"))
        jiao = number_value(half_yuan.group("jiao"))
        if whole is not None and jiao is not None and jiao < 10:
            return half_yuan, float(Decimal(str(whole)) + Decimal(str(jiao)) / 10), "块"
    matches = list(MONEY.finditer(line))
    if len(matches) > 1:
        return None, None, ""
    if matches:
        match = matches[0]
        value = number_value(match.group("symbol_amount") or match.group("amount"))
        return match, value, match.group("unit") or "元"
    match = re.search(rf"(?P<amount>{NUMBER})(?P<size>\s*/\s*(?:中例|小例|大例))?(?:啊|呀|呢)?[。！!\s]*$", line)
    if match:
        size = (match.group("size") or "").strip(" /")
        return match, number_value(match.group("amount")), size or "元"
    return None, None, ""


def strip_overlay(text):
    """Remove isolated watermark tokens, never rewrite Chinese dish words."""
    value = re.sub(r"^(?:真探(?:唐仁杰|康仁杰|仁杰)?|唐仁杰|bilibili)\s*", "", str(text or "").strip(), flags=re.I)
    tokens = value.split()
    while tokens and (re.search(r"(?:真|实|其|深)?探.*仁|唐仁杰|bili", tokens[0], re.I) or re.fullmatch(r"[A-Za-z#]+", tokens[0])):
        tokens.pop(0)
    return " ".join(tokens).strip(" ，,。！？!?:：、")


NARRATIVE = re.compile(
    r"(?:探店|厨子说|厨子探|真假|仁杰|唐仁|唐恒|bilibili)|"
    r"(?:最近|人家|一定要|回北京|以为|发现|不错|哎呀|坏了|快快|工伤|质量|脂肪|没毛病|新鲜|水平|有弹性|韧性|腥味|需求)|"
    r"(?:的话|下面是|下面的话|底下是|最下边|上面是|中间那层|做成的|做了一层|搭配的是|用菠菜|来自|有层次感)|"
    r"(?:应该|能够|不能|可以|知道|觉得|能不能|需要|证明|说白了|同时|非常|最后|之前|现在|今天|明天|快过年|愿望|说话|共同|操作|加工|方式|处理|新意)|"
    r"(?:拼多多|补贴|年货|承保|品质|商品|保险|保单|保障|现货|店铺|链接|评论区|搜索|参与活动|最高领|领券|游戏本|正品|品牌)|"
    r"(?:支付|付款|实收|红收|合计|订单|冷敷贴|药品|说明书|手机|创于|台创|便宜|优惠|成本|价钱|评论|评价|结算|收款)|"
    r"(?:如果|反正|其实|还是|而且|不管|除了|那种|那个|这种|可能|好东西|冤大头|是个|是一|没有|没错|没菜|还行|够鲜|很嫩|鲜甜|外酥|里嫩|香十足|九分烂|不点|带馅|加上|配点|拌了点|下锅|先来一|放在|炖了|炖在一起|小时候|前两天|之类)|"
    r"(?:东西就|啊对|的时候|人气第|亚洲第|世界第|正常菜价|推荐指数|刚才|平均|折合|泰铢|任选|出杯|这边|肯定|不贵|那么贵|那么丝滑|又嫩|跟着|一块下锅|一口就|转一下|开车|第几|您|后背溜着)|"
    r"[一二两三四五六七八九十仨俩仁住]+(?:个)?人$|(?:路|大街|巷|大道|公路)$|"
    r"^(?:[零〇一二两三四五六七八九十仨俩]+(?:人|位|个|屉|斤|毛)|住人|仁人|售人|候人|仨仁|一打|大几|大凡|只有|只要|日常|正常吃|实话|啥呀|哪有|谢谢|卧槽)$|"
    r"^(?:就|还没|或者|咱吃|每人|有啊|有吗|五个人|一会|一进|进嘴|哦|嗯|哇|嘿)|"
    r"(?:了|呢|吗|吧|啊|哦|的|不太|很多|挺好|很传统|非常好|得)$|"
    r"(?:没|不|很|太|挺).{0,3}(?:好|香|淡|腻|鲜|甜|腥)|(?:会加|还挺|少了|多了|着很|给你|让你|看您|什么)"
)

SENTENCE_BOUNDARY = re.compile(
    r"^(?:点|吃|拿|加|换|看|给)(?:它|他|这|那|个)$|^(?:单点|贴在|土长的要|家常菜这个就|真带那味嗨|砍下来论斤称|连续.{0,4}(?:年|亚洲)|亚洲|世界)$|"
    r"^(?:但|再|让|该|首先|有时|当初|跟|边上|旁边|每人|给|由于|所以|原来|主要|提前|剩下|结果|绝对|日常|把|在|也就|凭啥|一屉|小碗|大碗|不是)|"
    r"(?:咱们|我们|你们|他们)|(?:就|还|都)(?:是|有|要|能|会|很|太|不|没|得|让|把)|"
    r"(?:我|你|他|它)(?:觉得|说|看|吃|尝|要|去|来|能|会|让)|(?:能|会|让|把)(?:这个|那个|它|它们|我|你|一|两)|"
    r"(?:炸|煮|烤|炒|烧|炖|蒸|拌|切|撕|剁)(?:完|过|了|吧)|"
    r"(?:很|好|真|太|挺|不|没).{0,3}(?:棒|香|明显|可惜|正常|行|够|浓|烂|辣|贵|脆|嫩)|"
    r"(?:东西|保安|情怀|认知|学习|影响|食欲|相机|目前|往后|看一|看看|一样|不够|一抿|味倒|起来|下去|上来)|"
    r"(?:是|有)(?:个|这|那|一种|一层|一点)|(?:口|味)(?:咸鲜|鲜甜)|(?:酥脆|嫩滑|咸鲜|酸甜|偏甜|偏咸)$|"
    r"^(?:唐|真|直|深|探).{0,3}(?:杰|仁|唐|忙|信).{0,3}$"
)


def whole_name(prefix, allow_unlisted=False):
    text = prefix.strip(" ，,。！？!?:：、")
    text = re.sub(r"论个卖$", "", text)
    variant = ""
    match = VARIANT.search(text)
    if match:
        variant = match.group(1)
        text = text[:match.start()].strip(" ，,：:、")
        text = re.sub(r'(?:也是|售价|卖|是)$','',text)
    for _ in range(4):
        stripped = PREFIX.sub("", text, count=1).strip()
        if stripped == text:
            break
        text = stripped
    if NARRATIVE.search(text) or SENTENCE_BOUNDARY.search(text):
        return None
    quantity = QUANTITY_TAIL.search(text)
    if quantity:
        text = text[:quantity.start()].strip(" ，,：:、")
    if re.search(r"[，,、：:]", text):
        return None
    if not re.fullmatch(r"[\u4e00-\u9fff]{2,64}", text) or NAME_BAD.search(text):
        return None
    if NON_DISH_LABEL.search(text):
        return None
    # Food vocabulary is a ranking hint, never a name-validity gate. Novel names
    # and complete long labels remain verbatim and receive a conservative tier.
    return text, variant


def time_value(value):
    try:
        stamp = float(value)
        return stamp if math.isfinite(stamp) and stamp >= 0 else None
    except (TypeError, ValueError):
        return None


def price_ocr_outliers(items):
    """Quarantine a low-confidence extra OCR digit, never pick a cheaper quote.

    Only a single introduction episode with 3+ independent clear frames can
    disprove a one-character numerical extension. Different episodes, sizes and
    equally reliable competing prices remain a conflict.
    """
    strong = [r for r in items if r.get('source') == 'ocr' and r.get('price') is not None and (r.get('score') or 0) >= .95]
    values = {r['price'] for r in strong}
    if len(values) != 1:
        return []
    price = next(iter(values))
    images = {r.get('image') for r in strong if r.get('image')}
    times = [r['time'] for r in strong]
    if len(images) < 3 or max(times)-min(times) < .5 or max(times)-min(times) > 8:
        return []
    outliers=[]
    for row in items:
        value=row.get('price')
        if value is None or value == price:
            continue
        left,right = format(price,'g'),format(value,'g')
        if (row.get('source') != 'ocr' or (row.get('score') or 0) >= .92
                or not min(times)-1 <= row['time'] <= max(times)+1
                or not (right.startswith(left) and len(right)==len(left)+1)):
            return []
        outliers.append(row)
    for row in outliers:
        row.update(priceReviewReason='low-confidence-extra-digit-versus-clear-frames',
                   originalPrice=row['price'],price=None,priceEvidence='',priceTime=None)
    return [{'text':r['text'],'time':r['time'],'price':r['originalPrice'],'score':r.get('score'),
             'reason':r['priceReviewReason']} for r in outliers]


def observation(record):
    raw = str(record.get("text") or "").strip()
    line = strip_overlay(raw)
    stamp = time_value(record.get("time"))
    if not line or stamp is None:
        return None
    explicit_quotes = list(MONEY.finditer(line))
    match, price, price_unit = _price_match(line)
    if len(explicit_quotes) > 1:
        match = explicit_quotes[0]
        price_unit = match.group("unit") or "元"
    if not match:
        # A compact quote may be followed immediately by the next subtitle.
        match = re.search(r"(?<=[\u4e00-\u9fff])\d+(?:\.\d+)?", line)
        if match and whole_name(re.sub(r"(?:也是|售价|是|卖)$", "", line[:match.start()]), allow_unlisted=True):
            price, price_unit = number_value(match.group()), "元"
        else:
            match = None
    if match:
        prefix = line[:match.start()].strip(" ，,：:、")
        # A preceding judgement must not poison a later complete dish clause.
        if re.search(r'[，,。！!；;]', prefix):
            tail = re.split(r'[，,。！!；;]', prefix)[-1].strip()
            # "拌面，我这小份的四块" has a size clause, not a second name.
            if not VARIANT.match(tail):
                prefix = tail
        prefix = re.sub(r"(?:也是|售价|是|卖)$", "", prefix).strip()
        suffix = line[match.end():]
        if re.match(r'(?:号|度|公里|个评价|个评论|年|的[\u4e00-\u9fff])', suffix):
            return None
        if price == 1 and re.search(r'一块', line):
            return None  # quantity "一块鸭肝" is not a one-yuan quote
        size = re.search(r"/\s*(中例|小例|大例)\s*$", suffix)
        if size:
            price_unit = size.group(1)
            suffix = suffix[:size.start()]
        if suffix and len(explicit_quotes) <= 1 and not re.fullmatch(r"(?:钱|一份|一碗|一个|一盘|啊|呀|呢|嗯|还有点辣味|挺好吃|好吃|吧|，|,|。|！|!|\s)*", suffix) and not re.match(r"[\u4e00-\u9fff]{2}", suffix):
            return None
        quantity_match = QUANTITY_TAIL.search(prefix)
        quantity = number_value(quantity_match.group("quantity")) if quantity_match else None
        quantity_unit = quantity_match.group("unit") if quantity_match else ""
        name = whole_name(prefix, allow_unlisted=True)
        if not name:
            return None
    else:
        name, price = whole_name(line), None
        if not name:
            return None
        # Clause relations in an unpriced sentence, not a naming structure. This
        # never bans 的/和/是, or any character inside a quoted complete name.
        if re.search(r'^(?:我|你|他|她|它|咱|您|就|还|都|能|会|把|让|要|着)|(?:怎么|多少|好香|很小|一塞|一嚼|不服|有时候|谈不上|不酸|不行|正常|不正常|非常|完续|边上|旁边)', name[0]):
            return None
        if name[0] in {"蹄筋", "牛肝", "牛腰子", "毛肚", "牛排肉"} and line == name[0]:
            return None
    base, variant = name
    # Exclusions apply to the name-bearing clause, not a later explanation after
    # the price ("酒糟爆小肠38，里面..."). Do not ban 的/和/是 inside names.
    name_clause = prefix if match else line
    if BAD_CONTEXT.search(name_clause) or re.search(r"配合|先尝口|不应该|不该|不让|单吃|才吃|每根|先来一勺|标榜|咔|很酥|差点", name_clause):
        return None
    if base not in raw:
        return None
    return {
        "name": base, "variant": variant, "source": record.get("source"),
        "time": stamp, "end": time_value(record.get("end")), "text": raw,
        "price": price, "priceEvidence": raw if price is not None else "",
        "priceUnit": price_unit if price is not None else "",
        "quantity": quantity if price is not None else None, "quantityUnit": quantity_unit if price is not None else "",
        "priceSource": record.get("source") if price is not None else "",
        "priceTime": stamp if price is not None else None,
        "phase": "order" if ORDER_CONTEXT.search(line) else "presentation",
        "priceReference": bool(PRICE_CONTEXT.match(line) or UNIT_PRICE_CONTEXT.search(line)),
        "image": record.get("image", ""),
        "nameSpan": [raw.find(base), raw.find(base) + len(base)],
        "nameBasis": "priced-label" if match else "introduced-label" if PREFIX.match(line) else "standalone-label",
        "vocabularyHint": bool(NAME_END.search(base) or FOOD_NAME.search(base)),
        "priceSpan": [raw.find(line) + match.start(), raw.find(line) + match.end()] if match else None,
        "box": record.get("box"), "score": record.get("score"),
        "contextReason": record.get("contextReason", ""),
        "contextEvidence": record.get("contextEvidence", []),
        "evidenceRole": record.get("evidenceRole", "caption"),
        "mentionRole": record.get("mentionRole", "current"),
        "ambiguousPrices": [number_value(m.group("symbol_amount") or m.group("amount")) for m in explicit_quotes] if len(explicit_quotes) > 1 else [],
    }


def detached_variant_price(record):
    """Read a visible size-and-price caption that omits the dish name."""
    line = re.sub(r"\s+", "", strip_overlay(record.get("text", "")))
    match = DETACHED_VARIANT_PRICE.fullmatch(line)
    if not match:
        return None
    price_text = match.group("price")
    if not price_text or UNSCOPED_SERVING_PRICE.search(price_text) or not PRICE_ONLY.fullmatch(price_text):
        return None
    price_match, price, unit = _price_match(price_text)
    stamp = time_value(record.get("time"))
    if price_match is None or price is None or stamp is None:
        return None
    return {
        "source": record.get("source"), "time": stamp, "variant": match.group("variant"),
        "price": price, "priceEvidence": str(record.get("text") or ""), "priceUnit": unit,
    }


def _starts_with_dish_context(item, prefixes):
    text = re.sub(r"\s+", "", strip_overlay(item.get("text", "")))
    name = re.sub(r"\s+", "", str(item.get("name") or ""))
    return bool(name and any(text.startswith(prefix + name) for prefix in prefixes))


def merge_cross_source_referential_names(observations):
    """Resolve a short demonstrative reference only against one explicit full label."""
    reference_prefixes = ("这盘", "这碗", "这份", "这道菜", "这道", "这个菜", "这个")
    introduction_prefixes = ("这个叫", "这个是", "这道菜叫", "这道叫", "这道菜是", "这道是",
                             "这是", "这个", "这道菜", "这道", "这份", "这盘", "这碗",
                             "招牌", "特色", "点的是", "吃的是", "叫做")
    merged = 0
    for reference in list(observations):
        reference_time = time_value(reference.get("time"))
        if (reference.get("source") not in {"ocr", "bilibili-subtitle"}
                or not reference.get("priceReference") or reference.get("price") is None
                or reference_time is None
                or len(str(reference.get("name") or "")) < 2
                or not _starts_with_dish_context(reference, reference_prefixes)):
            continue
        short_name = reference["name"]
        matches = [
            item for item in observations
            if item is not reference
            and item.get("source") in {"ocr", "bilibili-subtitle"}
            and item.get("source") != reference.get("source")
            and (time_value(item.get("time")) is not None and time_value(item.get("time")) < reference_time)
            and str(item.get("name") or "").endswith(short_name)
            and 1 <= len(str(item.get("name") or "")) - len(short_name) <= 4
            and item.get("phase") != "order"
            and _starts_with_dish_context(item, introduction_prefixes)
            and (not reference.get("variant") or not item.get("variant") or reference["variant"] == item["variant"])
        ]
        full_names = {item["name"] for item in matches}
        if len(full_names) != 1:
            continue
        full_name = next(iter(full_names))
        full_variants = {item.get("variant", "") for item in matches if item["name"] == full_name and item.get("variant")}
        if len(full_variants) > 1:
            continue
        antecedent_time = max(time_value(item.get("time")) for item in matches if item["name"] == full_name)
        matched_ids = {id(item) for item in matches}
        intervening_dish = any(
            id(item) not in matched_ids and item is not reference
            and item.get("name") not in {full_name, short_name}
            and (stamp := time_value(item.get("time"))) is not None
            and antecedent_time < stamp < reference_time
            for item in observations
        )
        if intervening_dish:
            continue
        reference["name"] = full_name
        if not reference.get("variant") and full_variants:
            reference["variant"] = next(iter(full_variants))
        merged += 1
    return merged


def _strict_unit_price(text):
    """从一行里读出「明确计价单位」的价格；读不出返回 None。

    只认**按重量/按只/按串**这类明确单位，**不认**「一碗/一份/一个」（盛具/个数）。
    这是 §0.2.28 那次失败尝试的教训：不能放开全局正则，
    必须只在这一行**单独就是一句报价**时才认。
    """
    line = re.sub(r"\s+", "", strip_overlay(text or ""))
    if not line or len(line) > 20:
        return None
    # 「一两」「半斤」「一斤」这种是**重量规格**，不是报价——必须先排除，
    # 否则「真探唐仁杰 一两」会被读成 1.0 元（2026-11-11 松鹤楼 黑珍珠虾蟹双鲜 踩到）。
    if re.fullmatch(r"[一二两三四五六七八九十半\d]+(?:斤|两|只|串|屉|碟)", line):
        return None
    # 「65块一斤」「65块1斤」「198元/斤」「88元一只」「9块9一只」
    m = re.fullmatch(
        r"(?:[¥￥])?(?P<amount>\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千]+)"
        r"(?:(?P<cur>块钱|元|块|钱)(?P<tail>\d+)?)?"
        r"(?:/|／)?(?P<one>一)?(?P<unit>斤|两|只|串|屉|碟)",
        line,
    )
    if not m:
        return None
    amount = m.group("amount")
    tail = m.group("tail")
    has_cur = m.group("cur") is not None
    try:
        value = float(amount)
    except ValueError:
        value = _chinese_number(amount)
        if value is None:
            return None
    # 区分两种「块 + 数字」：
    #   「9块9一只」→ 9.9 元（口语小数，块后数字是角）
    #   「65块1斤」 → 65 元（块后数字是规格数量「1斤」，不是角）
    # 判据：块后的数字后面紧跟单位就是规格数量；否则是小数位。
    if tail and not has_cur:
        pass
    elif tail and "." not in amount:
        nxt = m.string[m.end("tail"):m.end("tail") + 1]
        if nxt and nxt in "斤两串屉碟只":      # 「65块1斤」→ 规格数量
            pass
        else:                                   # 「9块9一只」→ 小数
            value = float(f"{amount}.{tail}")
    unit = m.group("unit")
    return {"price": value, "unit": f"元/{unit}", "variant": unit}


def _chinese_number(text):
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if not text:
        return None
    if all(ch in digits for ch in text):
        return float("".join(str(digits[ch]) for ch in text))
    return None


def _attach_strict_cross_line_unit_prices(records, observations, filtered):
    """§0.2.29：菜名行没价、紧邻行是一句「X块一斤」式报价时，把价补上。

    **严格约束（每一条都必须满足）**：
    1. 目标 observation 当前 `price is None`；
    2. 价格行与菜名行**同 source**，且时间差在 **0 < Δ ≤ 1.5 秒**（只认紧邻，不认 5 秒）；
    3. 价格行**整行就是一句报价**（`_strict_unit_price` 能完整匹配，长度 ≤ 20），
       且含**明确计价单位**（斤/两/只/串/屉/碟），不收「一碗/一份/一个」；
    4. 价格行**不含任何其他菜名**（不能把别家的价抢过来）；
    5. 菜名行与价格行之间**没有出现别的菜名**（避免跨菜）；
    6. 该菜名在**整个视频里只对应一个候选名**（避免歧义）。

    满足才补，任何一条不满足就跳过并记 filtered。
    """
    added = 0
    names = {item["name"] for item in observations}
    for item in observations:
        if item.get("price") is not None:
            continue
        stamp = time_value(item.get("time"))
        if stamp is None:
            continue
        # 约束 6：同名只允许一个 baseName
        base = re.sub(r"（.*?）$", "", str(item.get("name") or ""))
        if sum(1 for n in names if re.sub(r"（.*?）$", "", n) == base) > 1:
            continue
        for record in records:
            if record.get("source") != item.get("source"):
                continue
            rtime = time_value(record.get("time"))
            if rtime is None:
                continue
            delta = rtime - stamp
            if not (0 < delta <= 1.5):          # 约束 2
                continue
            text = str(record.get("text") or "")
            got = _strict_unit_price(text)      # 约束 3
            if got is None:
                continue
            # 约束 4：价格行里不能有别的菜名
            stripped = re.sub(r"\s+", "", strip_overlay(text))
            if any(n and n in stripped for n in names if n != item["name"]):
                continue
            # 约束 5：中间不能出现别的菜名
            between = [
                other for other in observations
                if other is not item and other.get("name") != item["name"]
                and stamp < (time_value(other.get("time")) or -1) < rtime
            ]
            if between:
                continue
            # 约束 6：同名观测里**不能已经有价**（已有价的说明价格已定，别覆盖）
            same = [o for o in observations if o.get("name") == item.get("name")]
            if any(o.get("price") is not None for o in same):
                continue
            item.update(
                price=got["price"], priceEvidence=text, priceUnit=got["unit"],
                priceSource=item.get("source"), priceTime=rtime,
                quantity=None, quantityUnit="", variant=item.get("variant") or "",
            )
            added += 1
            break
    return added


def extract_dish_evidence(records):
    records = classify([{**record, "sourceId": str(index)} for index, record in enumerate(records)])
    observations, detached_quotes, filtered, clues = [], [], [], []
    table_cells = []
    for record in records:
        source = record.get("source")
        text = str(record.get("text") or "").strip()
        if source == "speech":
            start, end = time_value(record.get("time")), time_value(record.get("end"))
            duration = end - start if start is not None and end is not None else None
            reason = "speech-segment-too-long" if (duration is not None and duration > 8) or len(text) > 90 else "speech-only-not-visible"
            filtered.append({"text": text, "time": record.get("time"), "reason": reason})
            if (duration is None or 0 <= duration <= 8) and len(text) <= 90:
                clues.append({"text": text, "time": record.get("time"), "source": "speech"})
            continue
        if source not in {"ocr", "bilibili-subtitle"}:
            continue
        if record.get("evidenceRole") in {"menu", "signage"}:
            # A cell of a price table is not a dish label, so it must not open an
            # observation. It is still evidence: keep it as a price witness and
            # let the geometric table channel own the pairing (dish_table.py).
            filtered.append({**record, "reason": record.get("contextReason", "excluded-context")})
            table_cells.append(record)
            continue
        if record.get("mentionRole") == "comparison":
            filtered.append({**record, "reason": record.get("contextReason", "excluded-context")})
            continue
        item = observation(record)
        if item:
            observations.append(item)
        elif source in {"ocr", "bilibili-subtitle"} and (quote := detached_variant_price(record)):
            if not record.get("contextReason"):
                detached_quotes.append(quote)
        elif text:
            filtered.append({"text": text, "time": record.get("time"), "reason": "not-a-whole-visible-dish-label"})

    quote_clusters = []
    for quote in sorted(detached_quotes, key=lambda item: item["time"]):
        duplicate = next((
            old for old in reversed(quote_clusters)
            if old["source"] == quote["source"] and old["variant"] == quote["variant"]
            and old["priceEvidence"] == quote["priceEvidence"]
            and quote["time"] - old["time"] <= 1.5
        ), None)
        if duplicate:
            continue
        quote_clusters.append(quote)

    for quote in quote_clusters:
        nearby = [
            item for item in observations
            if item["source"] == quote["source"]
            and 0 <= quote["time"] - item["time"] <= 5.0
        ]
        if not nearby:
            filtered.append({"text": quote["priceEvidence"], "time": quote["time"], "reason": "detached-quote-without-nearby-dish"})
            continue
        latest_time = max(item["time"] for item in nearby)
        latest = [item for item in nearby if item["time"] == latest_time]
        latest_names = {item["name"] for item in latest}
        if len(latest_names) != 1:
            filtered.append({"text": quote["priceEvidence"], "time": quote["time"], "reason": "detached-quote-ambiguous-dish"})
            continue
        target_name = next(iter(latest_names))
        target = max((item for item in latest if item["name"] == target_name), key=lambda item: bool(item.get("image")))
        if target["variant"] and target["variant"] != quote["variant"]:
            filtered.append({"text": quote["priceEvidence"], "time": quote["time"], "reason": "detached-quote-variant-conflict"})
            continue
        duplicate_price = next((
            item for item in observations
            if item.get("name") == target_name and item.get("variant") == quote["variant"]
            and item.get("price") == quote["price"] and item.get("priceEvidence") == quote["priceEvidence"]
            and abs(float(item.get("priceTime") or -1000) - quote["time"]) <= 1.5
        ), None)
        if duplicate_price:
            continue
        price_item = dict(target)
        price_item.update(
            variant=quote["variant"], price=quote["price"], priceEvidence=quote["priceEvidence"],
            priceUnit=quote["priceUnit"], priceSource=quote["source"], priceTime=quote["time"],
            quantity=None, quantityUnit="", image=target.get("image", ""),
        )
        observations.append(price_item)

    # §0.2.29：菜名行没价、紧邻行是「X块一斤」式报价时补价（严格约束，见函数注释）
    _attach_strict_cross_line_unit_prices(records, observations, filtered)

    for item in observations:
        if item["price"] is not None:
            continue
        if not item.get('vocabularyHint') and item.get('nameBasis') != 'introduced-label':
            # A weak unknown label next to a receipt/advertising amount is not
            # enough to attach that amount. Keep its name as an unpriced clue.
            continue
        other_times = [
            other["time"] for other in observations
            if other is not item and other["source"] == item["source"]
            and other["name"] != item["name"] and other["time"] > item["time"]
        ]
        episode_end = min([item["time"] + 4.0, *other_times])
        for record in records:
            if record.get("contextReason") in PRICE_DONOR_BLOCKED:
                continue
            if record.get("source") != item["source"]:
                continue
            stamp = time_value(record.get("time"))
            if stamp is None or stamp < item["time"] or stamp > episode_end:
                continue
            text = strip_overlay(record.get("text", ""))
            if (
                not PRICE_ONLY.fullmatch(text)
                or UNSCOPED_SERVING_PRICE.search(text)
                or (UNSCOPED_ITEM_PRICE.search(text) and not item["priceReference"])
            ):
                continue
            if any(other is not item and other["source"] == item["source"] and item["time"] < other["time"] <= stamp for other in observations):
                continue
            match, value, unit = _price_match(text)
            if match and value is not None:
                item["price"] = value
                item["priceEvidence"] = str(record.get("text", ""))
                item["priceUnit"] = unit
                item["priceSource"] = item["source"]
                item["priceTime"] = stamp
                break

    # A short caption like “这盘米粉25块” can refer to one recent longer
    # dish label, but only when it is unique and no other dish intervenes.
    for item in list(observations):
        if not item.get("priceReference") or item["price"] is None:
            continue
        shorter = item["name"]
        matches = [
            other for other in observations
            if other is not item and other["source"] == item["source"]
            and len(other["name"]) > len(shorter) >= 2
            and other["name"].endswith(shorter)
            and 0 <= item["time"] - other["time"] <= 30
        ]
        longer_names = {other["name"] for other in matches}
        if len(longer_names) != 1:
            continue
        target = max(matches, key=lambda other: other["time"])
        intervening = any(
            other is not item and other is not target and other["source"] == item["source"]
            and other["name"] not in {target["name"], shorter}
            and target["time"] < other["time"] < item["time"]
            for other in observations
        )
        if intervening:
            continue
        for field in ("price", "priceEvidence", "priceUnit", "priceSource", "priceTime", "quantity", "quantityUnit"):
            target[field] = item.get(field)
        observations.remove(item)

    merged_cross_source_references = merge_cross_source_referential_names(observations)
    variants = {}
    for item in observations:
        if item["variant"]:
            variants.setdefault(item["name"], set()).add(item["variant"])
    grouped = {}
    for item in observations:
        if not item["variant"] and len(variants.get(item["name"], set())) == 1:
            item["variant"] = next(iter(variants[item["name"]]))
        grouped.setdefault((item["name"], item["variant"]), []).append(item)
    candidates = []
    for (name, variant), items in grouped.items():
        trusted = [item for item in items if item.get("evidenceRole") != "unknown" and item.get("mentionRole") != "uncertain"]
        if trusted:
            items = trusted
        has_price = any(item["price"] is not None for item in items)
        presentation_items = [item for item in items if item["phase"] != "order"]
        introduced = any(
            item["phase"] != "order"
            and re.match(r"^(?:这个叫|这道(?:菜)?叫|这道(?:菜)?是|这是|招牌|特色)", strip_overlay(item["text"]))
            for item in items
        )
        repeated_times = sorted({
            item["time"] for item in presentation_items
            if item["source"] in {"ocr", "bilibili-subtitle"}
        })
        repeated_caption = len(repeated_times) >= 2 and repeated_times[-1] - repeated_times[0] >= 4.5
        corroborated = len({item["source"] for item in presentation_items}) >= 2 and any((item.get("score") or 0) >= 0.9 for item in presentation_items)
        if not has_price:
            rejection_reason = ""
            explicit_ingredient = name in INGREDIENTS and any(re.match(r"^(?:点了一份|点了|来一份|这是|这道是|这个叫)", strip_overlay(item['text'])) for item in items)
            if not presentation_items and not explicit_ingredient:
                rejection_reason = "order-only-unpriced-mention"
            elif name in GENERIC_UNPRICED_NAMES and not explicit_ingredient:
                rejection_reason = "generic-unpriced-label"
            elif UNPRICED_PROMOTIONAL_PHRASE.search(name):
                rejection_reason = "promotional-phrase-not-dish"
            elif re.search(r"先尝|尝口|炸两|炒菜|生面|好茶", name):
                rejection_reason = "narration-not-dish"
            if rejection_reason:
                filtered.append({"name": name, "text": items[0]["text"], "time": items[0]["time"], "reason": rejection_reason})
                continue
        # Visual, priced introductions anchor both name and picture, not earlier mentions.
        items.sort(key=lambda item: (item["phase"] == "order", item["price"] is None, item["source"] != "ocr", not bool(item["image"]), -item["time"]))
        outliers = price_ocr_outliers(items)
        anchor = items[0]
        # Repetition alone cannot promote a previously unknown short narrative.
        # A complete priced label is structural evidence even without food words.
        lexical_hint = bool(NAME_END.search(name))
        clear_quotes=[i for i in items if i.get('price') is not None and i.get('source')=='ocr' and (i.get('score') or 0)>=.95 and i.get('evidenceRole')=='caption']
        stable_label=len({i.get('image') for i in clear_quotes if i.get('image')})>=3
        tier = "candidate" if (has_price and (lexical_hint or stable_label)) or introduced and lexical_hint else "clue"
        if len(name) > 16:
            tier = "clue"
        uncertain = all(item.get("evidenceRole") == "unknown" or item.get("mentionRole") == "uncertain" for item in items)
        if uncertain:
            tier = "clue"
            for item in items:
                item.update(price=None, priceEvidence="", priceTime=None)
        prices = sorted({value for item in items for value in [item["price"], *item.get("ambiguousPrices", [])] if value is not None})
        evidence = list(dict.fromkeys([
            *(item["text"] for item in items),
            *(item["priceEvidence"] for item in items if item.get("priceEvidence")),
        ]))
        source = "+".join(sorted({item["source"] for item in items}, key=lambda value: value != "ocr"))
        price = prices[0] if len(prices) == 1 else None
        price_item = next((item for item in items if item["price"] == price), anchor)
        candidates.append({
            "name": f"{name}（{variant}）" if variant else name, "baseName": name, "variant": variant,
            "dedupKey": f"{name.lower()}|{variant}", "price": price,
            "priceStatus": "conflict" if len(prices) > 1 else "known" if price is not None else "unknown",
            "priceUnit": price_item.get("priceUnit", "") if price is not None else "",
            "quantity": price_item.get("quantity") if price is not None else None,
            "quantityUnit": price_item.get("quantityUnit", "") if price is not None else "", "description": "",
            "nameEvidence": anchor["text"], "evidence": [anchor["text"], *[line for line in evidence if line != anchor["text"]]],
            "priceEvidence": price_item["priceEvidence"] if price is not None else "",
            "priceSource": price_item["priceSource"] if price is not None else "",
            "priceTime": price_item.get("priceTime") if price is not None else None,
            "priceSpan": price_item.get('priceSpan') if price is not None else None,
            "nameEvidenceTime": anchor["time"], "nameSpan": anchor.get("nameSpan"),
            "nameBasis": anchor.get("nameBasis"),
            "reviewTier": tier, "reviewReasons": ["brief-unpriced-visible-label"] if tier == "clue" else [],
            # Provisional: the extractor knows price and name basis, not the
            # table layout or the frames. ``dish_tier.settle`` has the final say
            # once both are known, and only ``hasStructure`` is read earlier -
            # by the image selector, to bound a dish's episode.
            "hasStructure": has_price or (introduced and lexical_hint),
            "tierBucket": "unresolved",
            "contextUncertain": uncertain,
            "contextEvidence": [ref for item in items for ref in item.get("contextEvidence", [])],
            "priceConflict": len(prices) > 1,
            "priceOcrOutliers": outliers,
            "priceObservations": [{"price": item["price"], "evidence": item["priceEvidence"], "time": item.get("priceTime") or item["time"], "source": item["priceSource"] or item["source"]} for item in items if item["price"] is not None],
            "evidenceSource": source, "confidence": anchor["source"], "sourceTime": anchor["time"],
            "image": anchor["image"], "imageTime": anchor["time"], "imageCandidates": [
                {"image": item["image"], "time": item["time"], "phase": item["phase"], "relation": "visible-text"} for item in items if item["image"]
            ], "observations": items, "selected": False, "autoSelectable": tier != "clue", "kind": "dish", "parent": "",
        })
    candidates, merged_duplicates = merge_same_episode_name_variants(candidates)
    candidates, merged_ocr_variants = merge_repeated_ocr_name_variants(candidates)
    candidates, audit = self_check_candidates(candidates)
    audit["mergedDuplicates"] = merged_duplicates
    audit["mergedOcrNameVariants"] = merged_ocr_variants
    audit["mergedCrossSourceReferences"] = merged_cross_source_references
    audit["tableCells"] = len(table_cells)
    audit["decisions"] = []
    for record in records:
        if record.get("source") not in {"ocr", "bilibili-subtitle"}:
            continue
        targets = [c for c in candidates if any(o.get("text") == record.get("text") and o.get("time") == record.get("time") for o in c.get("observations", []))]
        reason = next((f["reason"] for f in filtered if f.get("text") == record.get("text") and f.get("time") == record.get("time")), "no-valid-name-span")
        audit["decisions"].append({"sourceId": record["sourceId"], "text": record.get("text"), "time": record.get("time"),
                                  "outcome": targets[0].get("reviewTier", "candidate") if targets else "excluded",
                                  "targetKeys": [c["dedupKey"] for c in targets], "reason": reason if not targets else "verbatim-span-retained",
                                  "evidenceRole": record.get('evidenceRole'), "mentionRole": record.get('mentionRole'),
                                  "box": record.get('box'), "score": record.get('score')})
        if record.get('contextTriggerStatus'):
            audit['decisions'][-1].update(contextReason=record.get('contextReason'),
                                          contextTriggerStatus=record['contextTriggerStatus'],
                                          contextEvidence=record.get('contextEvidence', []))
    audit['comparisonConflicts'] = sum(r.get('contextReason') == 'subtitle-comparison-conflict' for r in audit['decisions'])
    return {"candidates": candidates, "filteredMentions": filtered, "speechClues": clues, "candidateAudit": audit}


def merge_same_episode_name_variants(candidates):
    """Merge short OCR truncations only when the longer name is also verbatim."""
    merged = list(candidates)
    removed = set()
    count = 0
    for shorter in candidates:
        if shorter.get("reviewTier") == "clue":
            continue
        if id(shorter) in removed or shorter.get("priceStatus") != "known":
            continue
        short_name = str(shorter.get("baseName") or "")
        matches = [
            longer for longer in candidates
            if longer is not shorter and id(longer) not in removed
            and longer.get("priceStatus") == "known"
            and longer.get("variant", "") == shorter.get("variant", "")
            and longer.get("price") == shorter.get("price")
            and str(longer.get("baseName") or "").startswith(short_name)
            and 1 <= len(str(longer.get("baseName") or "")) - len(short_name) <= 2
            and abs(float(longer.get("sourceTime") or 0) - float(shorter.get("sourceTime") or 0)) <= 3.0
            and "ocr" in str(longer.get("evidenceSource") or "")
            and "ocr" in str(shorter.get("evidenceSource") or "")
        ]
        if len(matches) != 1:
            continue
        longer = matches[0]
        for field in ("evidence", "observations", "priceObservations"):
            longer[field] = list(longer.get(field) or []) + [item for item in shorter.get(field, []) if item not in longer.get(field, [])]
        image_candidates = list(longer.get("imageCandidates") or [])
        seen_images = {(item.get("image"), item.get("time")) for item in image_candidates}
        for item in shorter.get("imageCandidates", []):
            key = (item.get("image"), item.get("time"))
            if key not in seen_images:
                image_candidates.append(item)
                seen_images.add(key)
        longer["imageCandidates"] = image_candidates
        removed.add(id(shorter))
        count += 1
    return [item for item in merged if id(item) not in removed], count


def merge_repeated_ocr_name_variants(candidates):
    """Collapse a local OCR spelling split while retaining the alternate text."""
    removed = set()
    merged_count = 0
    ranked = sorted(candidates, key=_ocr_name_observation_count, reverse=True)
    for first in ranked:
        if id(first) in removed:
            continue
        first_name = str(first.get("baseName") or "")
        for second in ranked:
            if second is first or id(second) in removed:
                continue
            second_name = str(second.get("baseName") or "")
            if not _one_character_apart(first_name, second_name):
                continue
            if first.get("priceStatus") != "known" or second.get("priceStatus") != "known":
                continue
            if first.get("price") != second.get("price") or first.get("priceUnit") != second.get("priceUnit"):
                continue
            if first.get("variant", "") != second.get("variant", ""):
                continue
            if "ocr" not in str(first.get("evidenceSource") or "") or "ocr" not in str(second.get("evidenceSource") or ""):
                continue
            first_anchor = time_value(first.get("sourceTime"))
            second_anchor = time_value(second.get("sourceTime"))
            if first_anchor is None or second_anchor is None or abs(first_anchor - second_anchor) > 3.0:
                continue
            center = (first_anchor + second_anchor) / 2
            first_count = _ocr_name_observation_count(first, center=center, radius=1.5)
            second_count = _ocr_name_observation_count(second, center=center, radius=1.5)
            leading_one = first_name == f"一{second_name}" or second_name == f"一{first_name}"
            if leading_one:
                if min(first_count, second_count) < 2:
                    continue
                if first_name.startswith("一"):
                    primary, alternative_candidate = second, first
                    primary_name, alternative_name = second_name, first_name
                    primary_count, alternative_count = second_count, first_count
                else:
                    primary, alternative_candidate = first, second
                    primary_name, alternative_name = first_name, second_name
                    primary_count, alternative_count = first_count, second_count
            else:
                if first_count >= second_count:
                    primary, alternative_candidate = first, second
                    primary_name, alternative_name = first_name, second_name
                    primary_count, alternative_count = first_count, second_count
                else:
                    primary, alternative_candidate = second, first
                    primary_name, alternative_name = second_name, first_name
                    primary_count, alternative_count = second_count, first_count
                if primary_count < 3 or primary_count < max(1, alternative_count) * 3 or primary_count - alternative_count < 2:
                    continue
            times = [
                time_value(row.get("time"))
                for candidate in (first, second)
                for row in candidate.get("observations", [])
                if row.get("source") == "ocr"
                and abs((time_value(row.get("time")) or -1000) - center) <= 1.5
            ]
            times = [stamp for stamp in times if stamp is not None]
            if not times or max(times) - min(times) > 3.0:
                continue

            alternative = {
                "name": alternative_name,
                "count": alternative_count,
                "primaryCount": primary_count,
                "evidence": list(dict.fromkeys(
                    row.get("text", "") for row in alternative_candidate.get("observations", [])
                    if row.get("source") == "ocr" and row.get("text")
                    and abs((time_value(row.get("time")) or -1000) - center) <= 1.5
                )),
            }
            alternatives = list(primary.get("ocrNameAlternatives") or [])
            if alternative not in alternatives:
                alternatives.append(alternative)
            primary["ocrNameAlternatives"] = alternatives
            for field in ("evidence", "observations", "priceObservations"):
                values = list(primary.get(field) or [])
                values.extend(value for value in alternative_candidate.get(field, []) if value not in values)
                primary[field] = values
            image_candidates = list(primary.get("imageCandidates") or [])
            seen_images = {(item.get("image"), item.get("time")) for item in image_candidates}
            for item in alternative_candidate.get("imageCandidates", []):
                key = (item.get("image"), item.get("time"))
                if key not in seen_images:
                    image_candidates.append(item)
                    seen_images.add(key)
            primary["imageCandidates"] = image_candidates
            removed.add(id(alternative_candidate))
            merged_count += 1
    return [item for item in candidates if id(item) not in removed], merged_count


def _ocr_name_observation_count(candidate, center=None, radius=None):
    observations = {
        (round(float(row["time"]), 3), row.get("text", ""))
        for row in candidate.get("observations", [])
        if row.get("source") == "ocr" and time_value(row.get("time")) is not None
        and (center is None or abs(float(row["time"]) - center) <= radius)
    }
    return len(observations)


def merge_ambiguous_ocr_name_variants(candidates):
    """Collapse near-identical OCR cards only when they share selected frames."""
    removed = set()
    merged_count = 0
    for first in candidates:
        if id(first) in removed:
            continue
        first_name = str(first.get("baseName") or "")
        for second in candidates:
            if second is first or id(second) in removed:
                continue
            second_name = str(second.get("baseName") or "")
            if not _one_character_apart(first_name, second_name):
                continue
            if first.get("priceStatus") != "known" or second.get("priceStatus") != "known":
                continue
            if first.get("price") != second.get("price") or first.get("priceUnit") != second.get("priceUnit"):
                continue
            if first.get("variant", "") != second.get("variant", ""):
                continue
            if "ocr" not in str(first.get("evidenceSource") or "") or "ocr" not in str(second.get("evidenceSource") or ""):
                continue
            first_time, second_time = time_value(first.get("sourceTime")), time_value(second.get("sourceTime"))
            if first_time is None or second_time is None or abs(first_time - second_time) > 3.0:
                continue
            first_images = {row.get("image") for row in first.get("imageCandidates", []) if isinstance(row, dict) and row.get("image")}
            second_images = {row.get("image") for row in second.get("imageCandidates", []) if isinstance(row, dict) and row.get("image")}
            if len(first_images & second_images) < 2:
                continue

            center = (first_time + second_time) / 2
            first_count = _ocr_name_observation_count(first, center=center, radius=1.5)
            second_count = _ocr_name_observation_count(second, center=center, radius=1.5)
            if first_count >= second_count:
                primary, alternate_candidate = first, second
                alternate_name = second_name
                primary_count, alternate_count = first_count, second_count
            else:
                primary, alternate_candidate = second, first
                alternate_name = first_name
                primary_count, alternate_count = second_count, first_count

            alternative = {
                "name": alternate_name, "count": alternate_count, "primaryCount": primary_count,
                "evidence": list(dict.fromkeys(row.get("text", "") for row in alternate_candidate.get("observations", []) if row.get("source") == "ocr" and row.get("text"))),
            }
            alternatives = list(primary.get("ocrNameAlternatives") or [])
            if not any(row.get("name") == alternate_name for row in alternatives):
                alternatives.append(alternative)
            primary["ocrNameAlternatives"] = alternatives
            primary["ocrNameConflict"] = True
            primary["autoSelectable"] = False
            primary["nameConflictReason"] = "same-presentation-frames-have-ambiguous-ocr-name"
            for field in ("evidence", "observations", "priceObservations"):
                values = list(primary.get(field) or [])
                values.extend(value for value in alternate_candidate.get(field, []) if value not in values)
                primary[field] = values
            removed.add(id(alternate_candidate))
            merged_count += 1
            break
    return [item for item in candidates if id(item) not in removed], merged_count


def reconcile_subtitle_ocr_name_variants(candidates):
    """Prefer a verified CC label over its unique, nearby one-character OCR slip."""
    removed = set()
    reconciled = 0
    for subtitle in candidates:
        if id(subtitle) in removed:
            continue
        sources = set(str(subtitle.get("evidenceSource") or "").split("+"))
        if "bilibili-subtitle" not in sources or "ocr" in sources or subtitle.get("priceStatus") != "known":
            continue
        subtitle_name = str(subtitle.get("baseName") or "")
        stamp = time_value(subtitle.get("nameEvidenceTime", subtitle.get("sourceTime")))
        if not subtitle_name or stamp is None:
            continue
        matches = []
        for ocr in candidates:
            if ocr is subtitle or id(ocr) in removed:
                continue
            ocr_sources = set(str(ocr.get("evidenceSource") or "").split("+"))
            if "ocr" not in ocr_sources or "bilibili-subtitle" in ocr_sources:
                continue
            if not _one_character_apart(subtitle_name, str(ocr.get("baseName") or "")):
                continue
            if ocr.get("variant") and subtitle.get("variant") and ocr["variant"] != subtitle["variant"]:
                continue
            ocr_time = time_value(ocr.get("sourceTime"))
            if ocr_time is None or abs(ocr_time - stamp) > 4.0:
                continue
            if ocr.get("priceStatus") == "known" and ocr.get("price") != subtitle.get("price"):
                continue
            ocr_count = _ocr_name_observation_count(ocr, center=stamp, radius=2.5)
            if ocr_count >= 2:
                matches.append((ocr, ocr_count))
        if len(matches) != 1:
            continue

        alternate, alternate_count = matches[0]
        primary_count = sum(
            1 for item in subtitle.get("observations", [])
            if item.get("source") == "bilibili-subtitle" and subtitle_name in str(item.get("text") or "")
        )
        alternative = {
            "name": alternate.get("baseName") or alternate.get("name"),
            "count": alternate_count,
            "primaryCount": primary_count,
            "evidence": list(dict.fromkeys(row.get("text", "") for row in alternate.get("observations", []) if row.get("source") == "ocr" and row.get("text"))),
        }
        alternatives = list(subtitle.get("ocrNameAlternatives") or [])
        if not any(row.get("name") == alternative["name"] for row in alternatives):
            alternatives.append(alternative)
        subtitle["ocrNameAlternatives"] = alternatives
        subtitle["ocrNameConflict"] = True
        subtitle["subtitleOcrMismatch"] = True
        subtitle["autoSelectable"] = False
        subtitle["nameConflictReason"] = "aligned-subtitle-and-ocr-name-differ"
        for field in ("evidence", "observations", "priceObservations", "imageCandidates"):
            values = list(subtitle.get(field) or [])
            values.extend(value for value in alternate.get(field, []) if value not in values)
            subtitle[field] = values
        if not subtitle.get("image") and alternate.get("image"):
            subtitle["image"] = alternate["image"]
            subtitle["imageTime"] = alternate.get("imageTime", alternate.get("sourceTime"))
        subtitle["evidenceSource"] = "bilibili-subtitle+ocr"
        removed.add(id(alternate))
        reconciled += 1
    return [item for item in candidates if id(item) not in removed], reconciled


def _one_character_apart(left, right):
    if len(left) == len(right) and len(left) >= 3 and sum(a != b for a, b in zip(left, right)) == 1:
        return True
    return any(left.startswith(prefix) and left[len(prefix):] == right or right.startswith(prefix) and right[len(prefix):] == left for prefix in ("一", "个"))


def self_check_candidates(candidates):
    accepted, rejected = [], []
    for item in candidates:
        name = str(item.get("baseName") or item.get("name") or "")
        evidence = str(item.get("nameEvidence") or "")
        reason = ""
        span = item.get('nameSpan')
        # Validate the declared source slice, not whether the name looks like a
        # known food. A stale span also detects truncated/rewritten names.
        valid_span = (isinstance(span, (list, tuple)) and len(span) == 2
                      and all(isinstance(v, int) and not isinstance(v, bool) for v in span)
                      and 0 <= span[0] < span[1] <= len(evidence)
                      and evidence[span[0]:span[1]] == name)
        if not name or not valid_span:
            reason = "name-not-verbatim-in-evidence"
        elif time_value(item.get("sourceTime")) is None:
            reason = "invalid-evidence-time"
        elif item.get("price") is not None:
            value = _price_match(item.get("priceEvidence", ""))[1]
            # A unitless amount can occur in the middle of a caption followed by
            # an explanation. Check its independent quoted slice, not observation().
            if value is None:
                price_text = str(item.get('priceEvidence') or '')
                amount = re.search(r'(?<=[\u4e00-\u9fff])\d+(?:\.\d+)?', price_text)
                if amount and len(list(re.finditer(r'\d+(?:\.\d+)?', price_text))) == 1:
                    value = number_value(amount.group())
            if value is None or abs(float(item["price"]) - float(value)) > 0.001:
                reason = "price-not-in-price-evidence"
        if reason:
            rejected.append({"name": item.get("name"), "reason": reason})
            continue
        item["evidenceCheck"] = {"nameVerbatim": True, "priceConsistent": True, "imageNeedsHumanReview": True}
        if item.get("reviewTier") == "clue":
            item["autoSelectable"] = False
            item["selected"] = False
        accepted.append(item)
    return accepted, {"status": "passed" if not rejected else "filtered", "accepted": len(accepted), "rejected": rejected, "rule": "verbatim-visible-text"}


def subtitle_alignment(subtitle, visual_records):
    """Do not trust a CC track until its timed text agrees with local frames."""
    if subtitle.get("status") != "ok":
        return subtitle
    hits = []
    for record in visual_records:
        stamp = time_value(record.get("time"))
        text = re.sub(r"[^\u4e00-\u9fff]", "", strip_overlay(record.get("text", "")))
        if stamp is None or len(text) < 4:
            continue
        for cue in subtitle.get("cues", []):
            start, end = time_value(cue.get("start")), time_value(cue.get("end"))
            if start is None or stamp < start - 2 or stamp > (end or start) + 2:
                continue
            other = re.sub(r"[^\u4e00-\u9fff]", "", str(cue.get("text", "")))
            if any(text[pos:pos + 4] in other for pos in range(len(text) - 3)):
                if not any(abs(stamp - old) < 4 for old in hits):
                    hits.append(stamp)
                break
    result = dict(subtitle)
    result["alignment"] = {"matchedFrames": len(hits), "times": hits[:12]}
    if len(hits) < 2:
        result.update(status="unverified", reasonCode="alignment-failed", usableForDishes=False)
        result["warnings"] = [*result.get("warnings", []), "B 站字幕与本地画面未通过时间/文字对齐，已隔离，不用于菜品。"]
    else:
        result.update(reasonCode="", usableForDishes=True)
    return result
