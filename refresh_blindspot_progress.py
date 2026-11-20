"""Refresh audit delivery counts only. Does not run analysis or alter any dishes."""
from pathlib import Path
from datetime import datetime
from collections import Counter
from audit_blindspots import read,write,protect,digest,intervals,report


def refresh(root, output):
    root,output=Path(root).resolve(),Path(output).resolve()
    summary=read(output/'summary.json');queue=[];dense_full=[];evidence_limits=[];closed=[]
    for row in summary['rows']:
        ledger=read(output/'stores'/f"{row['id']}.json")
        if not ledger['denseUnviewedIntervals']:
            dense_full.append(row['id'])
        item={'id':row['id'],'name':row['name'],'priority':row['priority'],
              'baselineCompleteNames':row['unionComplete']}
        is_closed=ledger.get('reviewPassClosed',False) or row['reviewStatus']=='reviewed-within-recorded-scope'
        if is_closed:closed.append(row['id'])
        if row['reviewStatus']=='needs-review':
            queue.append(dict(item,stage='overview-unviewed',intervals=ledger['unviewedIntervals'],
                              reason='尚未实际查看，不可记为无遗漏'))
        else:
            pending=[a for a in ledger['appearances'] if a.get('verdict') in ('unnamed-visual','needs-context','uncertain')]
            if pending:
                suspects=[]
                for a in pending:
                    chunks=[{'start':a['start']+x,'end':a['start']+y} for x,y in intervals(a['end']-a['start'])] if a['end']>a['start'] else []
                    suspects.append({'name':a.get('name'),'start':a['start'],'end':a['end'],
                                     'images':a['images'],'reason':a['reason'],'chunks':chunks})
                issue=dict(item,stage='evidence-limit' if is_closed else 'dense-and-context-followup',suspicions=suspects,
                           materialReason='已查看材料仍不足以命名；不凭外观编造。' if is_closed else '疑点不等于新增菜品；先查看密集帧及上下文，无原文保留未命名。')
                (evidence_limits if is_closed else queue).append(issue)
    queue.sort(key=lambda x:(not x['priority'],x['baselineCompleteNames'],x['id']))
    now=datetime.now().astimezone().isoformat(timespec='seconds')
    write(output/'remaining-review-queue.json',{'bulkPaused':True,'generatedAt':now,'maxStoresPerBatch':3,
                                             'rows':queue,'order':'原47家和保守完整名不足3优先；达到3也不提前结束'})
    write(output/'evidence-limits.json',{'generatedAt':now,'rows':evidence_limits,
          'meaning':'完成本轮本地材料检查，仍缺完整名称/图片/报价证据；不代表这些问题已经解决。'})
    previous=read(root/'work/recall-protected-hashes-20261027.json')
    checks={p:digest(root/p)==h for p,h in previous['reviewSnapshots'].items()}
    current=protect(root);baseline=read(output/'protected-hashes.json')
    protected=current==baseline and all(checks.values())
    write(output/'protected-final-check.json',{'updatedAt':now,'checks':{p:current.get(p)==h for p,h in baseline.items()},
         'reviewSnapshots':checks,'hashes':current,'allUnchanged':protected})
    if not protected:
        raise ValueError('Protected data changed. Stop; do not overwrite or restore it automatically.')
    changes=[]
    evaluations=['blindspot-drafts-samples-20261027','blindspot-drafts-followup-20261027',
                 'blindspot-drafts-zero-name-followup-20261027',
                 'blindspot-drafts-three-followup-20261027',
                 'blindspot-drafts-small-menu-followup-20261027',
                 'blindspot-drafts-low-name-followup-20261028',
                 'blindspot-drafts-low-count-context-20261028',
                 'blindspot-drafts-priced-labels-20261028',
                 'blindspot-drafts-composite-dishes-20261028',
                 'blindspot-drafts-low-count-round7-20261028']
    folders=[root/'work'/f for f in evaluations]
    folders+=sorted(p.parent for p in (root/'work/blindspot-final-pass-20261028/evaluations').glob('*/application.json'))
    for folder in folders:
        if not (folder/'application.json').exists():
            continue
        for row in read(folder/'report.json')['rows']:
            for change in row['changes']:
                # The first audit receipts predate explicit changeType.
                kind=change.get('changeType') or ('field-correction' if change.get('previousName')==change['name']
                     else 'name-correction' if change.get('previousName') else 'omission')
                changes.append(dict(change,changeType=kind,id=row['id'],application=str(folder.relative_to(root))))
    notes={p.stem:read(p) for p in (output/'findings').glob('*.json')}
    counts=Counter(a['verdict'] for n in notes.values() for a in n['appearances'])
    stats={'updatedAt':now,'ledgerPrepared':len(summary['rows']),
           'overviewReviewed':sum(r['reviewStatus']!='needs-review' for r in summary['rows']),
           'priorityTotal':summary['priorityCount'],'unviewed':sum(r['reviewStatus']=='needs-review' for r in summary['rows']),
           'pendingFurtherReview':sum(x['stage']=='dense-and-context-followup' for x in queue),
           'scopedConclusion':sum(r['reviewStatus']=='reviewed-within-recorded-scope' for r in summary['rows']),
           'fullTimelineDenseSampling':dense_full,
           'baselineConservativeUnderThree':sum(r['unionComplete']<3 for r in summary['rows']),
           'actualCompleteNameCountIsProvisional':True,'newUnselectedDrafts':sum(c['changeType']=='omission' for c in changes),
           'nameCorrections':sum(c['changeType']=='name-correction' for c in changes),
           'fieldCorrections':sum(c['changeType']=='field-correction' for c in changes),
           'excludedDraftRowsArchived':sum(c['changeType']=='exclusion' for c in changes),
           'storesWithDraftChanges':len({c['id'] for c in changes}),
           'componentRowsArchived':sum(len(c.get('supersededNames',[])) for c in changes),
           'unnamedAppearanceIntervals':sum(r['imageOnlyClues'] for r in summary['rows']),
           'verdictCounts':dict(counts),'changes':changes,'pausedUnscanned':len(summary['pausedUnscanned']),
           'humanCompletedProtected':len(summary['archivedProtected']),'formalDataWritten':False,
           'auditPassClosed':len(closed),'auditPassComplete':len(closed)==len(summary['rows']),
           'closedWithEvidenceLimits':len(evidence_limits),
           'remainingEvidenceIntervals':sum(len(x['suspicions']) for x in evidence_limits),
           'fullReviewComplete':len(closed)==len(summary['rows']) and not evidence_limits,
           'reviewQueueStores':len(queue)}
    write(output/'progress.json',stats);write(output/'reviewer-findings.json',notes);report(output)
    return stats


if __name__=='__main__':
    import json,argparse
    p=argparse.ArgumentParser();p.add_argument('--output',default='work/blindspot-audit-20261027-v2');a=p.parse_args()
    stats=refresh(Path(__file__).resolve().parent,a.output)
    print(json.dumps({k:v for k,v in stats.items() if k!='changes'},ensure_ascii=False))
