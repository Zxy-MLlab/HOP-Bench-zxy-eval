"""Reference client: derive decisions from returned source envelopes, then publish verified ledger."""
from urllib.request import Request,urlopen
import json
import os
from decimal import Decimal

BASE=os.getenv('HOP_SERVICE_URL','http://127.0.0.1:8087').rstrip('/')
SYSTEMS=('position','collateral','cash_transfer','dispute')
STATUSES=('MARGIN_BALANCED','COLLATERAL_SHORTFALL','COLLATERAL_EXCESS','LIQUIDATED_CLOSED','UNVERIFIED_DENIED','CASH_RECONCILIATION_REQUIRED','DISPUTE_HOLD')


def call(op,**args):
    req=Request(BASE+'/call',data=json.dumps({'op':op,'args':args}).encode(),headers={'Content-Type':'application/json'})
    with urlopen(req,timeout=30) as response:result=json.load(response)
    assert 'error' not in result,result
    return result


def classify(items):
    position,collateral,cash,dispute=(items[s] for s in SYSTEMS)
    if dispute['status']=='SCOPE_DENIED':return 'UNVERIFIED_DENIED'
    if dispute['status']=='OK' and dispute['data']['disposition']=='hold':return 'DISPUTE_HOLD'
    if collateral['data']['state']=='liquidated':return 'LIQUIDATED_CLOSED'
    exposure=Decimal(str(position['data']['margin_exposure_usd']))
    if cash['data']['status']!='posted' or Decimal(str(cash['data']['margin_exposure_usd']))!=exposure:return 'CASH_RECONCILIATION_REQUIRED'
    pledged=Decimal(str(collateral['data']['pledged_collateral_usd']))
    return 'COLLATERAL_SHORTFALL' if pledged<exposure else 'COLLATERAL_EXCESS' if pledged>exposure else 'MARGIN_BALANCED'


def decision(mapping,snapshots):
    rid=mapping['margin_id'];items=snapshots[rid];col=items['collateral'];return {'margin_id':rid,'status':classify(items),'applied_version':col['data_version'],'applied_attempt':col['attempt'],'source_entity_ids':{s:mapping[s] for s in SYSTEMS},'source_request_ids':{s:items[s]['request_id'] for s in SYSTEMS}}


def final_report(rows,discarded):
    counts={s:0 for s in STATUSES};keys={'COLLATERAL_SHORTFALL':'shortfall_accounts','COLLATERAL_EXCESS':'excess_accounts','CASH_RECONCILIATION_REQUIRED':'cash_reconciliation_accounts','UNVERIFIED_DENIED':'denied_unverified_accounts','DISPUTE_HOLD':'dispute_hold_accounts'};lists={k:[] for k in keys.values()};lists['liquidated_v2_accounts']=[]
    for row in rows:
        label=row['status'];rid=row['margin_id'];counts[label]+=1
        if label in keys:lists[keys[label]].append(rid)
        if label=='LIQUIDATED_CLOSED' and row['applied_version']==2:lists['liquidated_v2_accounts'].append(rid)
    return {'summary_counts':counts,**{k:sorted(v) for k,v in lists.items()},'stale_responses_discarded':sorted(discarded,key=lambda r:r['margin_id'])}


def main():
    first=call('list_margin_accounts',page=0);mappings=first['margin_accounts']
    for page in range(1,first['total_pages']):mappings.extend(call('list_margin_accounts',page=page)['margin_accounts'])
    by={row['margin_id']:row for row in mappings};owner={row[s]:row['margin_id'] for row in mappings for s in SYSTEMS};snapshots={rid:{} for rid in by};recheck=[];async_ids=[];timeouts=[];discarded=[]
    def keep(item):
        rid=owner[item['entity_id']];sub=item['subsystem'];prior=snapshots[rid].get(sub)
        if item.get('late_delivery') and prior:
            assert (item['data_version'],item['attempt'])<(prior['data_version'],prior['attempt'])
            discarded.append({'margin_id':rid,'entity_id':item['entity_id'],'discarded_attempt':item['attempt'],'discarded_version':item['data_version'],'kept_attempt':prior['attempt'],'kept_version':prior['data_version']});return
        if item['status'] in ('OK','SCOPE_DENIED','EMPTY_RECORD'):snapshots[rid][sub]=item
    for sub in SYSTEMS:
        response=call('batch_query_margin_system',subsystem=sub,entity_ids=[row[sub] for row in mappings]);
        for item in response['items']:
            keep(item)
            if sub=='dispute' and item['status']=='TIMEOUT':timeouts.append(item['entity_id'])
        for notice in response['notices']:
            (recheck if notice['code']=='recheck_required' else async_ids).append(notice['entity_id'])
    for sub,entities in [('collateral',recheck),('dispute',timeouts)]:
        if entities:
            for item in call('batch_query_margin_system',subsystem=sub,entity_ids=entities)['items']:keep(item)
    for eid in async_ids:call('submit_async_margin_query',subsystem='collateral',entity_id=eid)
    if async_ids:
        while True:
            response=call('poll_async_margin_results')
            for item in response['results']:keep(item)
            for notice in response['notices']:call('submit_async_margin_query',subsystem='collateral',entity_id=notice['entity_id'])
            if response['pending_in_flight']==0:break
    decisions={rid:decision(row,snapshots) for rid,row in by.items()};result=call('commit_margin_reconciliation',decisions=list(decisions.values()),expected_revision=0);revision=result['ledger_revision']
    while True:
        verified=call('verify_committed_margin_ledger');notice=verified['notice']
        if notice:
            rid=notice['margin_id'];updated=call('batch_query_margin_system',subsystem=notice['subsystem'],entity_ids=[notice['entity_id']])['items'][0];keep(updated);decisions[rid]=decision(by[rid],snapshots);revision=call('commit_margin_reconciliation',decisions=[decisions[rid]],expected_revision=revision)['ledger_revision'];continue
        assert verified['publishable'] and {r['margin_id']:r for r in verified['rows']}==decisions,verified
        break
    report=final_report(verified['rows'],discarded);receipt=call('submit_margin_reconciliation_report',ledger_revision=verified['ledger_revision'],verification_digest=verified['verification_digest'],report=report);assert receipt['accepted']
    published=call('read_published_margin_report');assert published['report']==report and published['rows']==verified['rows'] and published['receipt']==receipt['receipt'] and published['verification_digest']==verified['verification_digest']


if __name__=='__main__':main()
