"""§0.2.30：分析完成后的「漏菜自检」——跨行价格关联是否还有漏网的。

**为什么需要**：`dish_evidence` 的跨行价格补价（§0.2.29）有六条严格约束，
宁可漏也不误伤。但「漏」意味着真菜没进候选池、人工也看不到。
所以每次分析完成后自动跑一次自检，把**可疑漏菜**记进 `result["crossLineAudit"]`，
并在 `warnings` 里提示，让人在核对界面就能看到。

**判据**（与 `work/_scan_crossline_prices.py` 一致，但更保守）：
- 取 `dishCandidates` 里 `priceStatus != "known"` 的候选；
- 在 `ocr.items` 里找它 `nameEvidenceTime` ±3 秒内、**含价格单位**的行；
- 排除价目牌/促销海报（一行多个数字）、整餐/人均/黄牛费等非单菜价；
- 候选名必须是 2–12 个纯汉字（排除 OCR 残片）。

**只报告，不改数据**。人工在核对界面看到 warning 后自行判断。

用法（在 video_analyzer 里调用）：
    from cross_line_audit import audit_cross_line_prices
    result["crossLineAudit"] = audit_cross_line_prices(result["dishCandidates"], result["ocr"].get("items") or [])
"""
from __future__ import annotations

import re

PRICE_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:元|块|钱|蚊|毛|角)|[¥￥]\s*\d+")
WINDOW = 3.0
# 明显不是单菜价的
NOISE = re.compile(
    r"人均|一共|总共|共\d|这顿|两个人|两位|一桌|套餐|黄牛|服务费|押金|优惠|券后|共花|花了|"
    r"满了|不含|特价|赠送|就这盆|整盆|全部|一共是"
)
# 价目牌/海报：一行里数字太多
MENU_BOARD = re.compile(r"(?:\d+[^\d]{0,3}){6,}")
# 名字像正经菜名
GOOD_NAME = re.compile(r"^[\u4e00-\u9fff]{2,12}$")
# 菜名里至少要有一个「食材 / 做法 / 性状」字，否则多半是 OCR 残片。
DISH_CHARS = re.compile(
    r"[肉鸡鸭鱼鹅猪牛羊虾蟹贝螺蛙蛇鸽兔驴狗豆藕笋菇椒葱蒜姜蛋奶茶酒糕酥卷丝片块段条丁末泥酱汁油盐糖醋辣香鲜脆嫩滑爽糯软硬干湿热凉生熟炸炒煎烤蒸煮焖炖烧卤腌拌爆溜烩煨熘汆涮烫泡浸熏腊糟醉饭面饼包饺馄串丸排翅腿肚肠肝腰血筋皮骨脑髓舌掌爪蹄腩胸脯"
    r"菜羹汤粥糊冻冰糕糖果仁籽叶根花苗芽苔藻粉条皮布丁拉沙律堡塔挞派酥酪乳]"
)


def _is_menu_board(text):
    t = str(text or "")
    if MENU_BOARD.search(t):
        return True
    if len(t) > 60 and len(PRICE_RE.findall(t)) >= 3:
        return True
    if NOISE.search(t):
        return True
    # 价目牌残片：一行里塞了多个菜名/多个「元」「块」
    if len(PRICE_RE.findall(t)) >= 2:
        return True
    # 像店招/电话/地址的（含「电话」「饭店」「餐厅」且很长）
    if len(t) > 30 and re.search(r"电话|地址|营业|订餐|外卖", t):
        return True
    return False


def _good_price_line(text):
    """价格行要像**一句干净的自然语句**，不能是价目牌碎片。"""
    t = str(text or "").strip()
    if len(t) < 4 or len(t) > 24:
        return False
    if len(re.findall(r"\d", t)) > 2:      # 一行最多两个数字
        return False
    # 去掉水印后，剩下的应该是「菜名/主语 + 价格」这种自然结构
    body = re.sub(r"真探唐仁杰|真探唐仁|真探唐|真深唐仁|bilibili|bilbil|blbl|Lilbil|bilbll|bilibli",
                  "", t, flags=re.I)
    body = re.sub(r"[\s#|·•\-—*（）()]+", "", body)
    if len(body) < 3:
        return False
    # 必须有「数字 + 价格单位」
    if not re.search(r"\d+(?:\.\d+)?\s*(?:元|块|钱)|[¥￥]\s*\d+", body):
        return False
    return True


def _good_dish_name(name):
    """菜名要像正经菜名，排除 OCR 残片。"""
    n = str(name or "").strip()
    if not GOOD_NAME.match(n):
        return False
    # 明显不是菜的词
    if re.search(r"唐仁杰|bilibili|探唐|真探|唐二|唐化|唐修|唐土|唐杰|其沫", n, re.I):
        return False
    if n in {"市山", "山山", "市街", "倍香", "点菜中", "切镜", "费满", "骨髓"}:
        return False
    # 最后一层：至少含一个「食材/做法/性状」字，否则多半是 OCR 残片
    # （实测噪声：「唐二本」「唐二态」「其沫店杰州街」「发面」「肉丝」「骨头汤」）。
    if not DISH_CHARS.search(n):
        return False
    return True


def _one_char_apart(a, b):
    """两个等长字符串是否只差一个字（OCR 常见错字/近音字）。"""
    if len(a) != len(b) or len(a) < 2:
        return False
    diff = sum(1 for x, y in zip(a, b) if x != y)
    return diff == 1


def _same_dish_as_published(name, published):
    """候选名是不是某道**已发布菜**（完全同名、包含关系、或只差一个字）。

    实测噪声大户：「东西拼老上海熏鱼」vs 已发布「老上海熏鱼」、
    「子姜肉丝」vs「仔姜肉丝」、「牛油多士」vs「鲜油多士」（只差一个字，不互相包含）；
    也有完全同名的（「蛋白炖鲜奶」「杏汁炖鸡蛋」）——那种更该排除。
    """
    for p in published or ():
        if not p:
            continue
        if p == name:                     # 完全同名：已发布，不是漏菜
            return True
        if name in p or p in name:
            if abs(len(name) - len(p)) <= 4:
                return True
        if _one_char_apart(name, p):      # 只差一个字（OCR 错字/近音字）
            return True
    return False


def audit_cross_line_prices(candidates, ocr_items, published_names=None):
    """-> {"suspected": [...], "count": n}

    每个 suspected 项：{"name", "nameTime", "priceTime", "priceText", "tier"}
    `published_names`：该店已发布的菜名集合，用来排除「已发布菜的 OCR 变体」。
    """
    timed = [(float(it["time"]), str(it.get("text") or ""))
             for it in (ocr_items or []) if it.get("time") is not None]
    published = {str(n).strip() for n in (published_names or ()) if str(n).strip()}
    suspected = []
    for c in candidates or []:
        name = str(c.get("name") or "").strip()
        if not _good_dish_name(name):
            continue
        # 高置信度过滤（2026-11-11 收紧）：`contextUncertain` 是提取器自己判的
        # 「这个菜名在上下文里站不站得住」。实测真菜（隔山肉猪大肠小肚、鸭肠、鸭胗）
        # 都是 False，而 OCR 残片（医小家王、送小发王）都是 True。
        # 不加这条，91 条可疑里约 40% 是残片，人工没法看。
        if c.get("contextUncertain"):
            continue
        if c.get("priceStatus") == "known":
            continue
        if _same_dish_as_published(name, published):
            continue
        stamp = c.get("nameEvidenceTime")
        if stamp is None:
            stamp = c.get("sourceTime")
        if stamp is None:
            continue
        stamp = float(stamp)
        hits = [(st, txt) for st, txt in timed
                if abs(st - stamp) <= WINDOW and PRICE_RE.search(txt)
                and not _is_menu_board(txt) and _good_price_line(txt)]
        if not hits:
            continue
        st, txt = hits[0]
        suspected.append({
            "name": name,
            "nameTime": stamp,
            "priceTime": st,
            "priceText": txt[:60],
            "tier": c.get("reviewTier"),
        })
    return {"suspected": suspected, "count": len(suspected)}
