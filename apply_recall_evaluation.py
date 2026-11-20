"""Apply explicitly reviewed shadow stores in batches <=3, with conflict guards.

Does not resume bulk media analysis. Store selection is a review decision, not a
production dish-name whitelist. Unreviewed stores are deliberately not rewritten.
"""
import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path
from analysis_jobs import AnalysisJobManager
from review_progress import completed
from video_analyzer import analysis_fingerprint


def apply(root, evaluation, video_ids):
    root,evaluation=Path(root),Path(evaluation)
    ids=list(video_ids)
    if not ids or len(ids)>3:raise ValueError('每批只允许1～3家明确复核过的店铺')
    report=json.loads((evaluation/'report.json').read_text('utf-8-sig'))
    if not report.get('complete'):raise ValueError('离线评估尚未完整结束，不能应用')
    if report['fingerprint']!=analysis_fingerprint(root):raise ValueError('评估代码或模型已变化，请重新离线提取')
    rows={r['id']:r for r in report['rows']}
    prepared=[]
    for vid in ids:
        if completed(root,vid):raise ValueError('人工完成店只读保护')
        if vid not in rows:raise ValueError('不在本次已扫描评估范围')
        path=root/'analysis-results'/(vid+'.json')
        if hashlib.sha256(path.read_bytes()).hexdigest()!=rows[vid]['sourceFileHash']:
            raise ValueError('源草稿发生变化，拒绝覆盖：'+vid)
        result=json.loads((evaluation/(vid+'.json')).read_text('utf-8-sig'))
        if result.get('analysisFingerprint')!=report['fingerprint']:raise ValueError('评估结果指纹不一致')
        for c in result['dishCandidates']:
            if c.get('selected'):raise ValueError('恢复的自动草稿不能预先勾选')
            for im in c.get('imageCandidates',[]):
                value=im.get('image','');target=(root/value).resolve()
                if not target.is_relative_to(root.resolve()) or ('/'+vid+'/') not in value.replace('\\','/') or not target.is_file():
                    raise ValueError('图片缺失或不属于同一视频')
        prepared.append((vid,path,result))
    backup=root/'work'/('recall-applied-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'));backup.mkdir(parents=True)
    for vid,path,result in prepared:
        shutil.copy2(path,backup/path.name)
        work=root/'analysis-work'/vid/'result.json'
        if work.exists():shutil.copy2(work,backup/(vid+'-work.json'))
        result['refreshMode']='reviewed-recall-shadow-application'
        AnalysisJobManager._write(work,result)
        AnalysisJobManager._write(path,result)
    receipt={'ids':ids,'backup':str(backup),'sourceEvaluation':str(evaluation),'formalDataWritten':False}
    AnalysisJobManager._write(backup/'receipt.json',receipt)
    return receipt
