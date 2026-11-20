"""Conservative recommendations calibrated against human-reviewed label patterns."""
import re
import math

QUALITY_VERSION = 'reviewed-patterns-2-episode-bound'

def apply_quality(candidates, video_id, profiles):
    for dish in candidates:
        name = dish.get('baseName') or re.sub(r'[（(].*$', '', dish.get('name', ''))
        observations = [o for o in dish.get('observations', []) if o.get('source') == 'ocr'
                        and o.get('evidenceRole', 'caption') == 'caption'
                        and o.get('mentionRole', 'current') == 'current'
                        and name in o.get('text', '')]
        concise = bool(re.fullmatch(r'[\u4e00-\u9fff]{2,12}', name)) and not re.search(r'说|然后|可以|免费|什么|多少|如果|加.*加|很|觉得|那|这|我', name)
        price_ok = dish.get('price') is None or any(o.get('price') == dish['price'] and o.get('priceEvidence') for o in observations)
        label_pattern = re.compile(re.escape(name) + r'(?:也是|售价|是|卖)?\d+(?:\.\d+)?(?:块钱|元|块)?(?:/中例|/小例|/大例)?')
        labels = [o for o in observations if label_pattern.fullmatch(o['text']) and o.get('phase') != 'order']
        labelled_images = {o.get('image') for o in labels}
        selection = dish.get('imageSelection') or {}
        images = []
        for entry in dish.get('imageCandidates', []):
            image = str(entry.get('image') or '').replace(chr(92), '/')
            profile = profiles.get(image, {})
            stamp = entry.get('time')
            if not isinstance(stamp, (int, float)) or not math.isfinite(stamp):
                continue
            if (not video_id or ('/' + video_id + '/') not in image or '..' in image.split('/')
                    or image not in labelled_images or not entry.get('inCurrentPresentation')
                    or entry.get('phase') == 'order'
                    or profile.get('kind') != 'detail-candidate' or profile.get('blackFrame')
                    or profile.get('faceRatio') is None or profile['faceRatio'] != 0):
                continue
            if not selection.get('episodeStart', float('inf')) <= stamp <= selection.get('episodeEnd', float('-inf')):
                continue
            images.append(entry)
        label = bool(labels)
        checks = {'name': concise, 'visibleLabel': label, 'price': bool(price_ok),
                  'timedEvidence': bool(observations), 'sameVideoPresentation': bool(images),
                  'context': not dish.get('contextUncertain') and not dish.get('priceConflict')}
        dish['qualityChecks'] = checks
        dish['qualityVersion'] = QUALITY_VERSION
        dish['recommended'] = all(checks.values())
        # Never reintroduce an observation that the presentation selector excluded.
        dish.update(image='', imageTime=None)
        if dish['recommended']:
            best = max(images, key=lambda o: profiles[o['image']].get('sharpness', 0))
            dish.update(image=best['image'], imageTime=best['time'], description='')
            dish['imageSelection'] = {**selection, 'status': 'suggested', 'manualReviewRequired': True,
                                     'reason': '推荐图限于当前介绍片段内的同菜报价画面，仍须人工核对。'}
        elif selection.get('status') == 'suggested':
            dish['imageSelection'] = {**selection, 'status': 'needs-human-selection', 'manualReviewRequired': True}
    return sorted(candidates, key=lambda d: (not d.get('recommended'), float(d.get('sourceTime') or 0)))
