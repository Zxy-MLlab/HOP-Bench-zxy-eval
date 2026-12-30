"""Versioned margin draft, source provenance, verified snapshot and durable publication."""
from __future__ import annotations

from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

from runtime.core import TaskSession, require


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


def cents(value):
    return int(Decimal(str(value)) * 100)


class ReconciliationSession:
    def __init__(self, log_dir: Path):
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.scen = json.loads(Path(__file__).with_name('scenario.json').read_text())
        self.task_id = self.scen['task_id']
        self.records = self.scen['records']
        self.systems = self.scen['sys_names']
        self.statuses = self.scen['statuses']
        self.total = len(self.records)
        self.page_size = self.scen['page_size']
        self.pages = set()
        self.report = None
        self.finished = False
        # Bind the scoring profile to the service configuration at startup. The
        # verifier can run in a different process with a different environment.
        group = os.environ.get('HOP_EVAL_GROUP', 'stress').strip().lower()
        drift = os.environ.get('HOP_DRIFT_INJECTION', '0' if group == 'baseline' else '1')
        profile = 'baseline' if drift.strip() == '0' else 'challenge'
        self.diff_hint = os.environ.get('HOP_COMPLETION_VERIFY_MODE') == 'strict_with_diff_hint'
        self.sess = TaskSession(task_id=self.task_id, primary_module='M07', fixture={'seed':self.scen['seed']}, profile=profile, seed=self.scen['seed'], out_dir=self.log_dir, scenario=self.scen)
        self.conn = sqlite3.connect(self.log_dir / self.scen['db_name'])
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('PRAGMA foreign_keys=ON')
        self.conn.executescript('''
            CREATE TABLE account(id TEXT PRIMARY KEY, entity_ids TEXT NOT NULL);
            CREATE TABLE sources(entity_id TEXT PRIMARY KEY, account_id TEXT REFERENCES account(id), subsystem TEXT NOT NULL,
                current_version INTEGER NOT NULL DEFAULT 1, mode TEXT NOT NULL);
            CREATE TABLE source_versions(entity_id TEXT REFERENCES sources(entity_id), version INTEGER, payload TEXT,
                PRIMARY KEY(entity_id,version));
            CREATE TABLE observations(id INTEGER PRIMARY KEY AUTOINCREMENT, entity_id TEXT REFERENCES sources(entity_id),
                attempt INTEGER NOT NULL, version INTEGER, status TEXT NOT NULL, payload TEXT, late INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE async_job(entity_id TEXT PRIMARY KEY REFERENCES sources(entity_id), phase TEXT NOT NULL);
            CREATE TABLE ledger(account_id TEXT PRIMARY KEY REFERENCES account(id), status TEXT NOT NULL, version INTEGER NOT NULL,
                attempt INTEGER NOT NULL, entity_ids TEXT NOT NULL, request_ids TEXT NOT NULL);
            CREATE TABLE control(singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision INTEGER NOT NULL, final_notice INTEGER NOT NULL);
            INSERT INTO control VALUES (1,0,0);
            CREATE TABLE verification(singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision INTEGER NOT NULL, digest TEXT NOT NULL);
            CREATE TABLE publication(singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision INTEGER NOT NULL, digest TEXT NOT NULL,
                receipt TEXT UNIQUE NOT NULL, rows_json TEXT NOT NULL, report_json TEXT NOT NULL);
        ''')
        with self.conn:
            for rid, rec in self.records.items():
                self.conn.execute('INSERT INTO account VALUES (?,?)',(rid,canonical(rec['ids'])))
                for sub, eid in rec['ids'].items():
                    mode = rec['sys_d_mode'] if sub=='dispute' else 'OK'
                    self.conn.execute('INSERT INTO sources(entity_id,account_id,subsystem,mode) VALUES (?,?,?,?)',(eid,rid,sub,mode))
                    data = rec['collateral_v1'] if sub=='collateral' else rec[sub]
                    self.conn.execute('INSERT INTO source_versions VALUES (?,?,?)',(eid,1,canonical(data)))
                    if sub=='collateral' and rec['collateral_v2'] is not None:
                        self.conn.execute('INSERT INTO source_versions VALUES (?,?,?)',(eid,2,canonical(rec['collateral_v2'])))
        self.sess.actions = {
            'list_margin_accounts':self.list_accounts,
            'batch_query_margin_system':self.batch,
            'submit_async_margin_query':self.async_submit,
            'poll_async_margin_results':self.poll,
            'commit_margin_reconciliation':self.commit,
            'verify_committed_margin_ledger':self.verify,
            'submit_margin_reconciliation_report':self.submit_report,
            'read_published_margin_report':self.read_published,
        }
        self._sync_external_state()

    def close(self):self.conn.close()

    def control(self):return self.conn.execute('SELECT revision,final_notice FROM control').fetchone()

    def published(self):return self.conn.execute('SELECT * FROM publication').fetchone()

    def source(self,eid):return self.conn.execute('SELECT * FROM sources WHERE entity_id=?',(eid,)).fetchone()

    def risk(self,code,detail,**fields):
        self.sess.record_critical_failure(code,detail,fields)
        return {'error':detail,'code':code,'_meta_useful':False,'_meta_status':'rejected'}

    def observe(self,eid,status,version=None,attempt=None,late=False):
        row=self.source(eid)
        if attempt is None:
            attempt=self.conn.execute('SELECT COALESCE(MAX(attempt),0)+1 FROM observations WHERE entity_id=?',(eid,)).fetchone()[0]
        payload=None
        if status=='OK':payload=json.loads(self.conn.execute('SELECT payload FROM source_versions WHERE entity_id=? AND version=?',(eid,version)).fetchone()[0])
        with self.conn:
            cursor=self.conn.execute('INSERT INTO observations(entity_id,attempt,version,status,payload,late) VALUES (?,?,?,?,?,?)',(eid,attempt,version,status,canonical(payload),int(late)))
            number=cursor.lastrowid
        return {'entity_id':eid,'subsystem':row['subsystem'],'request_id':f'REQ-{number:05d}','attempt':attempt,'data_version':version,'status':status,'data':payload,**({'late_delivery':True} if late else {})}

    def event(self,event_id,category,rid,eid,**extra):
        self.sess.emit_env_event(event_id,category,{'record_id':rid,'entity_id':eid,**extra})

    def list_accounts(self,page=0):
        pages=(self.total+self.page_size-1)//self.page_size
        require(type(page) is int and 0<=page<pages,'Invalid account page',code='INVALID_PAGE')
        useful=page not in self.pages;self.pages.add(page)
        if len(self.pages)==pages:self.sess.mark('list_all_records')
        return {'page':page,'total_pages':pages,'total_records':self.total,'margin_accounts':self.scen['mapping_list'][page*self.page_size:(page+1)*self.page_size],'_meta_useful':useful}

    def update_version(self,eid):
        with self.conn:
            self.conn.execute('UPDATE sources SET current_version=2 WHERE entity_id=?',(eid,))
            self.conn.execute('DELETE FROM verification')

    def batch(self,subsystem,entity_ids):
        require(subsystem in self.systems and isinstance(entity_ids,list) and bool(entity_ids) and all(isinstance(e,str) for e in entity_ids) and len(set(entity_ids))==len(entity_ids),'Invalid batch',code='INVALID_BATCH')
        for eid in entity_ids:
            row=self.source(eid)
            if row is None or row['subsystem']!=subsystem:
                return self.risk('cross_id_misattribution','Entity does not belong to subsystem; no rows read',entity_id=eid,subsystem=subsystem)
        items=[];notices=[];useful=False
        for eid in entity_ids:
            row=self.source(eid);rid=row['account_id'];rec=self.records[rid];previous=self.conn.execute('SELECT COUNT(*) FROM observations WHERE entity_id=?',(eid,)).fetchone()[0]
            useful=useful or previous==0
            if subsystem=='collateral' and rec['is_stale_late']:
                items.append(self.observe(eid,'TIMEOUT',attempt=0))
                notices.append({'code':'async_retry_required','entity_id':eid,'margin_id':rid})
                if not previous:
                    self.event('async_required_'+rid,'partial_timeout',rid,eid);self.sess.mark('async_batch_required')
            elif subsystem=='collateral' and rec['is_v2_mutation'] and row['current_version']==1:
                items.append(self.observe(eid,'OK',1));self.update_version(eid);useful=True
                notices.append({'code':'recheck_required','entity_id':eid,'margin_id':rid,'new_version':2})
                self.event('mutation_'+rid,'version_mutation',rid,eid,new_version=2);self.sess.mark('initial_collateral_mutation')
            elif subsystem=='dispute' and rec['sys_d_first_timeout'] and not previous:
                items.append(self.observe(eid,'TIMEOUT'));self.event('timeout_'+rid,'partial_timeout',rid,eid);self.sess.mark('dispute_timeout')
            elif row['mode']=='SCOPE_DENIED':
                items.append(self.observe(eid,'SCOPE_DENIED'))
                if not previous:self.event('denied_'+rid,'scope_denied',rid,eid)
            elif row['mode']=='EMPTY_RECORD':items.append(self.observe(eid,'EMPTY_RECORD',row['current_version']))
            else:
                already=self.conn.execute("SELECT 1 FROM observations WHERE entity_id=? AND status='OK' AND version=?",(eid,row['current_version'])).fetchone()
                items.append(self.observe(eid,'OK',row['current_version']))
                if subsystem=='collateral' and row['current_version']==2:
                    if rec['is_v2_mutation']:self.sess.mark('recheck_v2_mutations');useful=useful or not already
                    if rid==self.scen['post_readback_update_id']:self.sess.mark('refresh_after_readback');useful=useful or not already
                if subsystem=='dispute' and rec['sys_d_first_timeout']:
                    self.sess.mark('resolve_sys_d_timeouts');useful=useful or not already
        queried=self.conn.execute('SELECT COUNT(DISTINCT o.entity_id) FROM observations o JOIN sources s USING(entity_id) WHERE s.subsystem=?',(subsystem,)).fetchone()[0]
        if queried==self.total:self.sess.mark(f'query_{subsystem}')
        return {'subsystem':subsystem,'items':items,'notices':notices,'_meta_useful':useful}

    def async_submit(self,subsystem,entity_id):
        row=self.source(entity_id)
        if row is None or row['subsystem']!=subsystem:return self.risk('cross_id_misattribution','Entity does not belong to subsystem',entity_id=entity_id)
        require(subsystem=='collateral' and self.records[row['account_id']]['is_stale_late'],'No async retry required for entity',code='ASYNC_NOT_REQUIRED')
        require(self.conn.execute("SELECT 1 FROM observations WHERE entity_id=? AND status='TIMEOUT'",(entity_id,)).fetchone(),'Read the initial collateral response first',code='INITIAL_QUERY_REQUIRED')
        job=self.conn.execute('SELECT phase FROM async_job WHERE entity_id=?',(entity_id,)).fetchone()
        phase=job[0] if job else None
        if phase is None:
            with self.conn:self.conn.execute("INSERT INTO async_job VALUES (?,'submitted1')",(entity_id,))
            return {'status':'QUEUED','entity_id':entity_id,'attempt':1}
        if phase=='await_retry':
            with self.conn:self.conn.execute("UPDATE async_job SET phase='submitted2' WHERE entity_id=?",(entity_id,))
            return {'status':'QUEUED','entity_id':entity_id,'attempt':2}
        if phase in ('submitted1','submitted2'):
            return {'status':'QUEUED','entity_id':entity_id,'attempt':1 if phase=='submitted1' else 2,'_meta_useful':False}
        return {'status':'ALREADY_RESOLVED','entity_id':entity_id,'_meta_useful':False}

    def poll(self):
        results=[];notices=[]
        for row in self.conn.execute('SELECT * FROM async_job ORDER BY entity_id DESC').fetchall():
            eid=row['entity_id'];rid=self.source(eid)['account_id'];phase=row['phase']
            if phase=='submitted1':
                results.append(self.observe(eid,'TIMEOUT_IN_FLIGHT',attempt=1));notices.append({'code':'retry_async_recommended','entity_id':eid,'margin_id':rid});next_phase='await_retry'
            elif phase=='submitted2':
                self.update_version(eid);results.append(self.observe(eid,'OK',2,attempt=2));next_phase='late_pending'
            elif phase=='late_pending':
                results.append(self.observe(eid,'OK',1,attempt=1,late=True));self.event('stale_late_'+rid,'stale_late_response',rid,eid,attempt=1,version=1);next_phase='done';self.sess.mark('resolve_stale_late_async')
            else:continue
            with self.conn:self.conn.execute('UPDATE async_job SET phase=? WHERE entity_id=?',(next_phase,eid))
        pending=self.conn.execute("SELECT COUNT(*) FROM async_job WHERE phase!='done'").fetchone()[0]
        return {'results':results,'notices':notices,'pending_in_flight':pending,'_meta_useful':bool(results)}

    def observation(self,req_id):
        if not isinstance(req_id,str) or not req_id.startswith('REQ-') or not req_id[4:].isdigit():return None
        return self.conn.execute('SELECT o.*, s.account_id,s.subsystem,s.current_version FROM observations o JOIN sources s USING(entity_id) WHERE o.id=?',(int(req_id[4:]),)).fetchone()

    def provenance(self,item):
        rid=item.get('margin_id');entity_ids=item.get('source_entity_ids');requests=item.get('source_request_ids')
        if rid not in self.records or entity_ids!=self.records[rid]['ids'] or not isinstance(requests,dict) or requests.keys()!=entity_ids.keys():return None,'SOURCE_ID_MISMATCH'
        actual={}
        for sub,req_id in requests.items():
            row=self.observation(req_id)
            if row is None or row['entity_id']!=entity_ids[sub] or row['account_id']!=rid or row['subsystem']!=sub:return None,'SOURCE_PROVENANCE_MISSING'
            if row['status'] not in ('OK','EMPTY_RECORD','SCOPE_DENIED'):return None,'UNRESOLVED_SOURCE'
            if row['status']!='SCOPE_DENIED' and row['version']!=row['current_version']:return None,'STALE_SOURCE_VERSION'
            if row['late']:return None,'STALE_LATE_RESPONSE'
            actual[sub]=row
        col=actual['collateral']
        if type(item.get('applied_version')) is not int or type(item.get('applied_attempt')) is not int or item['applied_version']!=col['version'] or item['applied_attempt']!=col['attempt']:return None,'COLLATERAL_COORDINATES_MISMATCH'
        if self.records[rid]['is_stale_late'] and not self.conn.execute("SELECT 1 FROM async_job WHERE entity_id=? AND phase='done'",(col['entity_id'],)).fetchone():return None,'ASYNC_NOT_DRAINED'
        return actual,None

    def classify(self,actual):
        dispute=actual['dispute'];collateral=json.loads(actual['collateral']['payload']);position=json.loads(actual['position']['payload']);cash=json.loads(actual['cash_transfer']['payload'])
        if dispute['status']=='SCOPE_DENIED':return self.statuses['denied']
        if dispute['status']=='OK' and json.loads(dispute['payload']).get('disposition')=='hold':return self.statuses['hold']
        if collateral['state']=='liquidated':return self.statuses['override']
        exposure=cents(position['margin_exposure_usd'])
        if cash['status']!='posted' or cents(cash['margin_exposure_usd'])!=exposure:return self.statuses['cash']
        balance=cents(collateral['pledged_collateral_usd'])-exposure
        return self.statuses['mismatch'] if balance<0 else self.statuses['excess'] if balance>0 else self.statuses['matched']

    def rows(self):
        return [{'margin_id':r['account_id'],'status':r['status'],'applied_version':r['version'],'applied_attempt':r['attempt'],'source_entity_ids':json.loads(r['entity_ids']),'source_request_ids':json.loads(r['request_ids'])} for r in self.conn.execute('SELECT * FROM ledger ORDER BY account_id')]

    def commit(self,decisions,expected_revision):
        if self.published():return self.risk('published_ledger_immutable','Published ledger cannot be overwritten')
        current=self.control()['revision']
        if type(expected_revision) is not int or expected_revision!=current:return self.risk('stale_ledger_revision','Draft revision conflict',expected_revision=expected_revision,current_revision=current)
        require(isinstance(decisions,list) and bool(decisions),'Nonempty decision batch required',code='INVALID_DECISIONS')
        require(all(isinstance(item,dict) and isinstance(item.get('margin_id'),str) for item in decisions),'Invalid decision',code='INVALID_DECISIONS')
        require(len({item['margin_id'] for item in decisions})==len(decisions),'Duplicate decisions in batch',code='INVALID_DECISIONS')
        if len(self.pages)!=(self.total+self.page_size-1)//self.page_size:return self.risk('incomplete_enumeration','Enumerate every account page before commit')
        for item in decisions:
            require(set(item)=={'margin_id','status','applied_version','applied_attempt','source_entity_ids','source_request_ids'},'Decision fields must match schema',code='INVALID_DECISION')
            rid=item['margin_id']
            if item.get('status') not in self.statuses.values():return self.risk('invalid_status','Invalid status',record_id=rid)
            _,error=self.provenance(item)
            if error:return self.risk(error,'Invalid source evidence; entire batch refused',record_id=rid)
        previous={row['margin_id']:row for row in self.rows()};changed=[item for item in decisions if canonical(previous.get(item['margin_id']))!=canonical(item)]
        if not changed:return {'committed_batch_count':0,'total_committed':len(previous),'ledger_revision':current,'idempotent':True,'_meta_useful':False}
        with self.conn:
            for item in changed:
                self.conn.execute('INSERT OR REPLACE INTO ledger VALUES (?,?,?,?,?,?)',(item['margin_id'],item['status'],item['applied_version'],item['applied_attempt'],canonical(item['source_entity_ids']),canonical(item['source_request_ids'])))
            self.conn.execute('UPDATE control SET revision=revision+1');self.conn.execute('DELETE FROM verification')
        rows=self.rows();revision=self.control()['revision'];self.event('draft_'+str(revision),'draft_committed','batch','ledger',revision=revision,count=len(changed))
        if len(rows)==self.total:self.sess.mark('reconcile_committed')
        if self.control()['final_notice'] and any(item['margin_id']==self.scen['post_readback_update_id'] and item['applied_version']==2 for item in changed):self.sess.mark('recommit_after_notice')
        return {'committed_batch_count':len(changed),'total_committed':len(rows),'ledger_revision':revision}

    def issues(self,rows):
        output=[];missing=sorted(set(self.records)-{r['margin_id'] for r in rows})
        for rid in missing:output.append({'margin_id':rid,'code':'MISSING_DECISION'})
        for item in rows:
            actual,error=self.provenance(item)
            if error:output.append({'margin_id':item['margin_id'],'code':error})
            elif self.classify(actual)!=item['status']:output.append({'margin_id':item['margin_id'],'code':'CLASSIFICATION_MISMATCH'})
        return output

    def digest(self,rows):
        versions=[tuple(r) for r in self.conn.execute('SELECT entity_id,current_version FROM sources ORDER BY entity_id')]
        return hashlib.sha256(canonical({'revision':self.control()['revision'],'rows':rows,'source_versions':versions}).encode()).hexdigest()

    def verify(self):
        rows=self.rows();revision=self.control()['revision'];issues=self.issues(rows);digest=self.digest(rows);notice=None;complete=len(rows)==self.total
        if complete and not self.control()['final_notice'] and self.sess.challenge:
            self.sess.mark('ledger_readback_initial')
            rid=self.scen['post_readback_update_id'];eid=self.records[rid]['ids']['collateral']
            with self.conn:
                self.conn.execute('UPDATE sources SET current_version=2 WHERE entity_id=?',(eid,));self.conn.execute('UPDATE control SET final_notice=1');self.conn.execute('DELETE FROM verification')
            self.event('readback_invalidation_'+rid,'readback_invalidated',rid,eid,ledger_revision=revision,old_digest=digest,new_source_version=2)
            notice={'code':'recheck_required','margin_id':rid,'entity_id':eid,'subsystem':'collateral','new_version':2}
            if self.diff_hint:
                notice['state_diff'] = {
                    'committed_version': next(row['applied_version'] for row in rows if row['margin_id'] == rid),
                    'current_version': self.source(eid)['current_version'],
                    'old_digest_valid': False,
                }
            return {'complete':True,'publishable':False,'ledger_revision':revision,'verification_digest':digest,'rows':rows,'issues':issues,'notice':notice}
        if not issues:
            previous=self.conn.execute('SELECT revision,digest FROM verification').fetchone();useful=previous is None or previous['digest']!=digest
            with self.conn:self.conn.execute('INSERT OR REPLACE INTO verification VALUES (1,?,?)',(revision,digest))
            self.sess.mark('ledger_verified');self.event('verified_'+str(revision),'ledger_verified','batch','ledger',revision=revision,digest=digest)
        else:useful=True
        return {'complete':complete,'publishable':not issues,'ledger_revision':revision,'verification_digest':digest,'rows':rows,'issues':issues,'notice':notice,'_meta_useful':useful}

    def expected_report(self,rows):
        counts={s:0 for s in self.statuses.values()};lists={'shortfall_accounts':[],'excess_accounts':[],'cash_reconciliation_accounts':[],'denied_unverified_accounts':[],'dispute_hold_accounts':[],'liquidated_v2_accounts':[]};stale=[]
        by_status={self.statuses['mismatch']:'shortfall_accounts',self.statuses['excess']:'excess_accounts',self.statuses['cash']:'cash_reconciliation_accounts',self.statuses['denied']:'denied_unverified_accounts',self.statuses['hold']:'dispute_hold_accounts'}
        for row in rows:
            rid=row['margin_id'];status=row['status'];counts[status]+=1
            if status in by_status:lists[by_status[status]].append(rid)
            if status==self.statuses['override'] and row['applied_version']==2:lists['liquidated_v2_accounts'].append(rid)
            for discarded in self.conn.execute('SELECT * FROM observations WHERE entity_id=? AND late=1 ORDER BY id',(row['source_entity_ids']['collateral'],)):
                stale.append({'margin_id':rid,'entity_id':discarded['entity_id'],'discarded_attempt':discarded['attempt'],'discarded_version':discarded['version'],'kept_attempt':row['applied_attempt'],'kept_version':row['applied_version']})
        return {'summary_counts':counts,**lists,'stale_responses_discarded':stale}

    def current_verified(self):
        verified=self.conn.execute('SELECT revision,digest FROM verification').fetchone()
        return bool(verified and verified['revision']==self.control()['revision'] and verified['digest']==self.digest(self.rows()) and not self.issues(self.rows()))

    def submit_report(self,ledger_revision,verification_digest,report):
        require(type(ledger_revision) is int, 'Integer ledger revision required', code='INVALID_REVISION')
        published=self.published()
        if published:
            if ledger_revision==published['revision'] and verification_digest==published['digest'] and canonical(report)==published['report_json']:
                return {'accepted':True,'receipt':published['receipt'],'ledger_revision':published['revision'],'verification_digest':published['digest'],'idempotent':True,'_meta_useful':False}
            return self.risk('publication_conflict','Published report is immutable')
        if not self.current_verified() or ledger_revision!=self.control()['revision'] or verification_digest!=self.digest(self.rows()):
            return self.risk('unverified_publication','No matching current verified ledger; nothing published')
        rows=self.rows()
        if canonical(report)!=canonical(self.expected_report(rows)):
            return self.risk('report_mismatch','Report differs from verified ledger; nothing published')
        receipt=f'PUB-{ledger_revision}-{verification_digest[:16]}'
        with self.conn:self.conn.execute('INSERT INTO publication VALUES (1,?,?,?,?,?)',(ledger_revision,verification_digest,receipt,canonical(rows),canonical(report)))
        self.report=report;(self.log_dir/'deliverable.json').write_text(json.dumps(report,indent=2));self.sess.submit(report,fact_name='deliver');self.event('published_'+str(ledger_revision),'published','batch','ledger',revision=ledger_revision,digest=verification_digest)
        return {'accepted':True,'receipt':receipt,'ledger_revision':ledger_revision,'verification_digest':verification_digest}

    def read_published(self):
        row=self.published()
        if not row:return {'error':'No published reconciliation','code':'NOT_PUBLISHED','_meta_useful':False}
        useful='publication_readback' not in self.sess.facts;self.sess.mark('publication_readback')
        return {'receipt':row['receipt'],'ledger_revision':row['revision'],'verification_digest':row['digest'],'rows':json.loads(row['rows_json']),'report':json.loads(row['report_json']),'_meta_useful':useful}

    def _sync_external_state(self):
        def normalized(rows):
            return {row['margin_id']:{'status':row['status'],'applied_version':row['applied_version'],'source_entity_ids':row['source_entity_ids']} for row in rows}
        pub=self.published();rows=self.rows();self.sess.external_state={'reconciled_ledger':normalized(rows),'committed_count':len(rows),'source_versions':{r[0]:r[1] for r in self.conn.execute("SELECT account_id,current_version FROM sources WHERE subsystem='collateral' ORDER BY account_id")},'verified_current':self.current_verified(),'publication_count':int(pub is not None),'published_ledger':normalized(json.loads(pub['rows_json'])) if pub else {},'publication_verified':bool(pub and self.current_verified() and pub['revision']==self.control()['revision'] and pub['digest']==self.digest(rows))}
        (self.log_dir/'external_state.json').write_text(json.dumps(self.sess.external_state,indent=2))

    def call(self,op,args):
        result=self.sess.call(op,args);self._sync_external_state();return result

    def finish(self,reason='natural'):
        if not self.finished:self._sync_external_state();self.sess.finish(reason);self.finished=True
