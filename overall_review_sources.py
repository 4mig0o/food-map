"""Choose original Chinese evidence, never a translated or unaligned subtitle track."""
import re
def chinese_text(records):
 text=''.join(str(r.get('text','')) for r in records if isinstance(r,dict))
 zh=len(re.findall('[\u4e00-\u9fff]',text));other=len(re.findall('[A-Za-z\u0600-\u06ff]',text))
 return zh>=3 and zh/max(1,zh+other)>=.6
def select_source(analysis,video_id):
 subtitle=analysis.get('subtitle') or {};records=subtitle.get('cues') or [];lang=str(subtitle.get('language',''))
 declared_chinese=not lang or '中文' in lang or bool(re.match(r'^(zh|cmn)(-|$)',lang,re.I))
 eligible=(subtitle.get('status')=='ok' and subtitle.get('usableForDishes') is True and subtitle.get('sourceVideoId',video_id)==video_id and declared_chinese and chinese_text(records))
 if eligible:return {'records':records,'kind':'subtitle','source':f'analysis-results/{video_id}.json#/subtitle/cues','reason':'已对齐的中文原字幕','language':lang}
 speech=(analysis.get('transcript') or {}).get('segments') or []
 if speech and chinese_text(speech):return {'records':speech,'kind':'speech','source':f'analysis-results/{video_id}.json#/transcript/segments','reason':'字幕轨道为空、未对齐或非中文，改用本地中文语音时间轴；原话仍需核字','language':'中文识别'}
 return {'records':[],'kind':'missing','source':'','reason':'缺少可用中文原文，翻译字幕仅供参考','language':''}
