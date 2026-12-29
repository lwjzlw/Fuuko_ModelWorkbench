"""Per-project cost and reservation ledger. No prompts, credentials, or responses."""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import json
from pathlib import Path
import re
import sqlite3
import time

from usage_stats import normalize_usage, summarize_usages
import cost_rules
import handoff_usage

RATES = ('input_per_million', 'cached_input_per_million', 'output_per_million', 'per_request')
TASKS = ('general', 'development', 'research', 'creative')
SCALE = 1_000_000_000


def task_type(task):
    if isinstance(task, dict):
        if task.get('template') in TASKS:
            return task['template']
        task = ' '.join(str(task.get(key) or '') for key in ('title', 'description', 'goal', 'role'))
    text = str(task or '')[:4000].lower()
    for name, pattern in (('creative', '动画|画面|绘画|剧本|配乐|插图|分镜|文案|animation|illustration'),
                          ('research', '研究|实验|论文|文献|统计|科研|调研|research|paper'),
                          ('development', '修复|调试|测试|实现|开发|接口|代码|重构|debug|implement|refactor|test')):
        if re.search(pattern, text):
            return name
    return 'general'


def _text(value, label='字段', *, optional=False, limit=180):
    if not isinstance(value, str) or len(value) > limit or re.search(r'[\x00-\x1f]', value) or (
            not optional and not value.strip()):
        raise ValueError(label + '无效。')
    return value.strip()


def _unit(value):
    unit = _text(value, '计量单位', limit=32)
    if not re.fullmatch(r'[\w%$¥€./ -]+', unit):
        raise ValueError('请填写原始币种或计量单位。')
    return unit.upper() if re.fullmatch('[a-zA-Z]{3}', unit) else unit


def _n(value, *, optional=False, negative=False):
    """Store atomic units as integers to avoid floating point budget races."""
    if value is None and optional:
        return None
    try:
        number = Decimal(str(value))
        if (not number.is_finite() or abs(number) > 1_000_000_000 or (number < 0 and not negative)
                or number.as_tuple().exponent < -9):
            raise ValueError
        return int(number * SCALE)
    except (ValueError, InvalidOperation, TypeError):
        raise ValueError('金额须为有效数值，最多九位小数，未知请留空。') from None


def _value(n):
    return None if n is None else n / SCALE


def _balance_parts(value):
    # Only a balance observation can carry an extra decimal place. Keep the
    # accounting scale, old databases and integer budget comparisons compatible.
    try:
        d=Decimal(str(value))
        if not d.is_finite() or abs(d)>1_000_000_000 or d.as_tuple().exponent < -10:
            raise ValueError
        return divmod(int(d*SCALE*10),10)
    except (InvalidOperation,TypeError,ValueError):
        raise ValueError('余额须为有效数值，最多十位小数。') from None


def _sample_price(profile, at):
    """One uncached text request. Never compare unlike units, partial rates or subscriptions."""
    if profile.get('kind')!='metered':
        return None
    cost,complete=cost_rules.estimate(profile,dict(input_tokens=100000,uncached_input_tokens=100000,
                output_tokens=10000,cache_read_tokens=0,cache_write_tokens=0),at)
    return cost if complete else None


def _mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def _profile(row):
    result = dict(provider=_text(row.get('provider')), model=_text(row.get('model'), limit=512),
                  effort=_text(row.get('effort', ''), optional=True), kind=row.get('kind'),
                  source=_text(row.get('source'), '价格依据'), unit=_unit(row.get('unit')))
    if result['kind'] not in ('metered', 'subscription', 'points', 'unknown'):
        raise ValueError('计费方式不支持。')
    for key in (*RATES, 'cache_write_per_million', 'reserve'):
        result[key] = _value(_n(row.get(key), optional=True))
    return result


def _legacy(route):
    p = (route or {}).get('price') or {}
    if not p.get('currency'):
        return {}
    return {**{k:p.get(k) for k in RATES}, 'unit':p['currency'],
            'kind':route.get('billing_kind', 'metered'), 'source':p.get('source') or '项目托管价格'}


def _charge(row):
    if row['actual'] is not None:
        return row['actual']
    if row['reserved'] is not None:
        return max(row['reserved'], row['estimated'] or 0)
    return row['estimated']


def _as_cash(n,unit,profile,currency):
    """Cash equivalent for one reservation, in integer billionths. Do not invent an FX rate."""
    if n is None:
        return None
    if profile.get('cash_rate') is not None:
        if profile.get('cash_unit')!=currency:
            return None
        return int((Decimal(n)*Decimal(str(profile['cash_rate']))).to_integral_value(rounding=ROUND_CEILING))
    # A managed team's existing nominal currency threshold remains conservative
    # if the provider cannot confirm a discount or coupon.
    return n if unit==currency else None


class BudgetHold(ValueError):
    """The host refused a launch before creating a worker or sending anything."""


class Economy:
    def __init__(self, folder):
        self.path = Path(folder) / 'economy.sqlite3'
        with self.db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript("""
                CREATE TABLE IF NOT EXISTS purchases (
                    provider TEXT,period TEXT,at REAL,body TEXT NOT NULL,PRIMARY KEY(provider,period));
                CREATE TABLE IF NOT EXISTS wallet_aliases (alias TEXT PRIMARY KEY,provider TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS coupon_items (
                    provider TEXT, ref TEXT, model TEXT, cost INTEGER, at REAL,
                    PRIMARY KEY(provider,ref));
                CREATE TABLE IF NOT EXISTS observed_at (run_id TEXT,id TEXT,at REAL,PRIMARY KEY(run_id,id));
                CREATE TABLE IF NOT EXISTS profiles (
                    provider TEXT,model TEXT,effort TEXT,body TEXT NOT NULL,PRIMARY KEY(provider,model,effort));
                CREATE TABLE IF NOT EXISTS balances (
                    provider TEXT,unit TEXT,amount INTEGER,source TEXT,at REAL,stale INTEGER,expires REAL,
                    pool TEXT, PRIMARY KEY(provider,unit,source,at));
                CREATE TABLE IF NOT EXISTS balance_digits (
                    provider TEXT,unit TEXT,source TEXT,at REAL,digit INTEGER CHECK(digit BETWEEN 1 AND 9),
                    PRIMARY KEY(provider,unit,source,at));
                CREATE TABLE IF NOT EXISTS budgets (project TEXT,unit TEXT,cap INTEGER,PRIMARY KEY(project,unit));
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,project TEXT,provider TEXT,model TEXT,effort TEXT,task TEXT,
                    unit TEXT,profile TEXT,status TEXT,started REAL,ended REAL,actual INTEGER,estimated INTEGER,
                    reserved INTEGER,released INTEGER DEFAULT 0,success INTEGER,quality REAL,rework INTEGER,
                    message_id TEXT,team_id TEXT,usage TEXT);
                CREATE INDEX IF NOT EXISTS by_project ON runs(project,unit);
                CREATE TABLE IF NOT EXISTS run_checkpoints (
                    run_id TEXT PRIMARY KEY, count INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    run_id TEXT,id TEXT,usage TEXT,unit TEXT,amount INTEGER,PRIMARY KEY(run_id,id));
                CREATE TABLE IF NOT EXISTS receipts (
                    provider TEXT,receipt_id TEXT,unit TEXT,amount INTEGER,source TEXT,run_id TEXT UNIQUE,
                    project TEXT,at REAL,PRIMARY KEY(provider,receipt_id));
                CREATE TABLE IF NOT EXISTS quotes (
                    run_id TEXT, source TEXT, amount REAL, unit TEXT, PRIMARY KEY(run_id,source));
                CREATE TABLE IF NOT EXISTS account_usage (
                    provider TEXT,unit TEXT,amount INTEGER,source TEXT,at REAL,PRIMARY KEY(provider,unit,source,at));
                CREATE TABLE IF NOT EXISTS changes (at REAL,project TEXT,action TEXT,body TEXT);
            """)

    @contextmanager
    def db(self, write=False):
        db = sqlite3.connect(self.path, timeout=8)
        db.row_factory = sqlite3.Row
        try:
            with db:
                if write:
                    db.execute('BEGIN IMMEDIATE')
                yield db
        finally:
            db.close()

    @staticmethod
    def _billing_unit(db,provider,unit):
        if unit not in ('USD','$'):
            return unit
        row=db.execute('SELECT body FROM purchases WHERE provider=? ORDER BY at DESC LIMIT 1',
                       (Economy._owner(db,provider),)).fetchone()
        return 'CNY' if row and json.loads(row[0]).get('dollar_label_cny') else unit

    @staticmethod
    def _receipt(db, project, row):
        if not isinstance(row, dict):
            raise ValueError('每条账单须为一条记录。')
        provider = _text(row.get('provider'))
        identity = _text(row.get('receipt_id'), '原始回执号')
        run_id = _text(row.get('run_id') or '', optional=True) or None
        unit, amount, source = _unit(row.get('unit')), _n(row.get('amount')), _text(row.get('source'), '费用来源')
        actual_unit=Economy._billing_unit(db,provider,unit)
        if actual_unit!=unit:
            source+=' · 原始 '+unit+' 以人民币记'
            unit=actual_unit
        data = (provider, identity, unit, amount, source, run_id, project)
        owner=Economy._owner(db,provider)
        old=db.execute("""SELECT * FROM receipts WHERE receipt_id=? AND
                       (provider=? OR provider IN (SELECT alias FROM wallet_aliases WHERE provider=?))""",
                       (identity,provider,owner)).fetchone()
        if old:
            if tuple(old)[1:-1] != data[1:]:
                raise ValueError('此回执已入账，金额、来源或归属冲突，整批未写入。')
            return
        if run_id:
            run = db.execute('SELECT * FROM runs WHERE run_id=? AND project=? AND provider=?',
                             (run_id, project, provider)).fetchone()
            if not run or run['status']=='running' or run['unit'] not in (None, unit):
                raise ValueError('请核对已结束运行的项目、来源和原始单位。')
            if run['actual'] is not None or db.execute('SELECT 1 FROM receipts WHERE run_id=?',(run_id,)).fetchone():
                raise ValueError('该轮已有实付记录，不能重复入账。')
            db.execute('UPDATE runs SET actual=?,unit=?,reserved=NULL WHERE run_id=?', (amount,unit,run_id))
        db.execute('INSERT INTO receipts VALUES (?,?,?,?,?,?,?,?)', (*data,time.time()))

    @staticmethod
    def _owner(db,provider):
        alias=db.execute('SELECT provider FROM wallet_aliases WHERE alias=?',(provider,)).fetchone()
        return alias[0] if alias else provider

    @classmethod
    def _wallet(cls,db,body,*,seed=False):
        provider=cls._owner(db,_text(body.get('provider')))
        period=_text(body.get('period'),'周期或批次',limit=80)
        kind=body.get('kind')
        if kind not in ('metered','subscription','points','unknown'):
            raise ValueError('计费类型无效。')
        cash_unit=body.get('cash_unit')
        data=dict(provider=provider,period=period,kind=kind,unit=_unit(body.get('unit')),
                  cash_unit=_unit(cash_unit) if cash_unit else None, source=_text(body.get('source'),'购入依据'))
        for k in ('face','gift','paid','list_price'):
            data[k]=_value(_n(body.get(k),optional=True))
        if not data['cash_unit'] and (data['paid'] is not None or data['list_price'] is not None):
            raise ValueError('标价或实付须注明币种。')
        if data['gift'] is not None and data['face'] is not None and data['gift']>data['face']:
            raise ValueError('赠额不能超过含赠送的总面额。')
        if seed and body.get('details'):
            data['details']=_text(body['details'],limit=900)
        # A coupon may not apply to this particular model or bill. It cannot
        # convert every subsequent charge on the provider into zero cash.
        if seed and body.get('par') and kind=='metered' and data['unit']==data['cash_unit']:
            data['par']=True
        if seed and body.get('conditional_credit'):
            data['conditional_credit']=True
        old=db.execute('SELECT at,body FROM purchases WHERE provider=? AND period=?',(provider,period)).fetchone()
        if old and seed:
            return
        if not seed and cls._billing_unit(db,provider,'USD')=='CNY':
            data['dollar_label_cny']=True
            if data['unit'] in ('USD','$'):
                data['unit']='CNY'
            if data['cash_unit'] in ('USD','$'):
                data['cash_unit']='CNY'
            if data['unit']==data['cash_unit']=='CNY':
                data['par']=True
        if old:
            previous=json.loads(old['body'])
            if previous.get('credit_first') and (data['unit']!='CNY' or data['cash_unit']!='CNY' or data['face'] is None):
                raise ValueError('按券优先结算的批次须保留人民币面额。')
            for field in ('credit_first','dollar_label_cny','details'):
                if field in previous:
                    data[field]=previous[field]
        if old and json.loads(old['body']).get('conditional_credit'):
            data['conditional_credit']=True
        if old and json.loads(old['body']).get('par') and kind=='metered' and data['unit']==data['cash_unit']:
            data['par']=True
        if not seed and not old:
            db.execute('INSERT OR IGNORE INTO wallet_aliases VALUES(?,?)',(provider,provider))
        db.execute('INSERT OR REPLACE INTO purchases VALUES (?,?,?,?)',
                   (provider,period,old['at'] if old else time.time(),_json(data)))
        return data

    @staticmethod
    def _funding(row):
        if not row:
            return {}
        w=json.loads(row['body'])
        ratio=1 if w.get('par') else None
        if not w.get('conditional_credit') and w['kind'] in ('points','metered') and w['face'] and w['paid'] is not None:
            ratio=w['paid']/w['face']
        return dict(w,at=row['at'],cash_rate=ratio)

    def video_charge(self,provider,result,at=None):
        """Record a successful Wan request once. Keep no URLs, prompts or clear task IDs."""
        import hashlib
        if result.get('provider')!='bailian' or not result.get('task_id') or not provider:
            return
        tariffs={'wan2.2-kf2v-flash':{'480P':.10,'720P':.20,'1080P':.48},
                 'wan2.7-i2v':{'720P':.60,'1080P':1.0}}
        ref='wan:'+hashlib.sha256(result['task_id'].encode()).hexdigest()
        with self.db(True) as db:
            owner=self._owner(db,provider)
            funding=self._funding(db.execute('SELECT * FROM purchases WHERE provider=? ORDER BY at DESC LIMIT 1',
                                             (owner,)).fetchone())
            if not funding.get('credit_first'):
                return
            row=db.execute('SELECT model,cost FROM coupon_items WHERE provider=? AND ref=?',(owner,ref)).fetchone()
            if row and row['cost'] is not None:
                return _value(row['cost'])
            previous=json.loads(row['model']) if row else {}
            meta={k:result.get(k) or previous.get(k) for k in ('model','duration','resolution')}
            if meta['model'] not in tariffs:
                return
            price=tariffs[meta['model']].get(meta['resolution'])
            seconds=meta['duration']
            if not price or type(seconds) not in (int,float) or not 2<=seconds<=15:
                return
            if result.get('status') not in ('succeeded','submitted'):
                return
            amount=_n(round(price*seconds,9)) if result['status']=='succeeded' else None
            db.execute('INSERT OR REPLACE INTO coupon_items VALUES(?,?,?,?,?)',
                       (owner,ref,_json(meta),amount,at or time.time()))
            return _value(amount)

    @staticmethod
    def _coupon(db,w,run_split):
        """Recompute one shared voucher in charge order, ignoring duplicate
        receipts and preserving 10 decimal places on balance observations. A real balance
        calibration replaces the prior estimate from its observation onward."""
        ids=w['aliases']
        marks=','.join('?' for _ in ids)
        rows=db.execute(f"""SELECT run_id,ended,actual,estimated,reserved FROM runs
            WHERE unit=? AND provider IN ({marks})""",(w['unit'],*ids))
        charges=[]
        held=unknown=0
        for row in rows:
            amount=row['actual'] if row['actual'] is not None else row['estimated']
            if row['ended'] is not None and amount is not None:
                charges.append((row['ended'],row['run_id'],amount))
            else:
                held+=row['reserved'] or 0
                unknown+=1
        for at,amount in db.execute(f"""SELECT at,amount FROM receipts WHERE run_id IS NULL
                AND unit=? AND provider IN ({marks})""",(w['unit'],*ids)):
            charges.append((at,'',amount))
        for at,amount in db.execute('SELECT at,cost FROM coupon_items WHERE provider=? AND cost IS NOT NULL',
                                    (w['provider'],)):
            charges.append((at,'',amount))
        for at,amount,digit in db.execute(f"""SELECT at,amount,COALESCE(digit,0) FROM balances
                LEFT JOIN balance_digits USING(provider,unit,source,at) WHERE unit=?
                AND provider IN ({marks})""",(w['unit'],*ids)):
            charges.append((at,None,amount*10+digit))
        def value(n):
            return n/(10*SCALE)
        face=left=_n(w['face'])*10
        calibrated=False
        last=w['at']
        over=0
        for at,identity,amount in sorted(charges,key=lambda v:(v[0],v[1] or '')):
            last=max(last,at)
            if identity is None:
                left=max(0,amount)
                calibrated=True
                continue
            calibrated=False
            amount*=10
            offset=min(left,amount)
            left-=offset
            over+=amount-offset
            if identity:
                run_split[identity]=dict(coupon_estimate=value(offset),cash_estimate=value(amount-offset),
                                         cash_unit=w['unit'])
        w.update(remaining=value(left),used=value(max(0,face-left)),balance_at=last,used_at=last,
                 balance_calibrated=calibrated,stale=False,credit_reserved=_value(held),
                 credit_available=value(max(0,left-held*10)),cash_overage=value(over),credit_unknown=unknown)

    @classmethod
    def _purchases(cls,db,balances,spends,run_split):
        aliases=defaultdict(list)
        for alias,provider in db.execute('SELECT alias,provider FROM wallet_aliases'):
            aliases[provider].append(alias)
        current,history,totals={},{},{}
        for row in db.execute('SELECT * FROM purchases ORDER BY at DESC,rowid DESC'):
            w=cls._funding(row)
            provider=w['provider']
            ids=w['aliases']=aliases.get(provider) or [provider]
            history[provider,w['period']]=w
            total=totals.setdefault(w['cash_unit'],dict(unit=w['cash_unit'],paid=None,unknown=0))
            if w['paid'] is not None:
                total['paid']=_value(round((total['paid'] or 0)*SCALE)+_n(w['paid']))
            else:
                total['unknown']+=1
            if provider in current:
                continue
            matching=[b for b in balances if b['provider'] in ids and b['unit']==w['unit']]
            balance=matching[0] if matching else {}
            if w['unit']=='%' and matching:
                live=[b for b in matching if not b['stale'] and b['at']==balance['at']]
                if live:
                    balance=min(live,key=lambda b:b['amount'])
            spend=next((s for s in spends if s['provider'] in ids and s['unit']==w['unit'] and '密钥' not in s['source']),{})
            current[provider]=dict(w,remaining=balance.get('amount'),balance_at=balance.get('at'),
                                   stale=balance.get('stale'),used=spend.get('amount'),used_at=spend.get('at'))
            if w.get('credit_first'):
                cls._coupon(db,current[provider],run_split)
        return dict(wallets=list(current.values()),wallet_history=list(history.values()),cash_totals=list(totals.values()))

    def seed(self,wallets,profiles):
        """Import reviewed local evidence atomically. Never overwrite an existing user rate."""
        with self.db(True) as db:
            for entry in wallets:
                owner=_text(entry['provider'])
                for alias in {owner,*entry.get('aliases',[])}:
                    db.execute('INSERT OR IGNORE INTO wallet_aliases VALUES(?,?)',(_text(alias),owner))
                    if self._owner(db,alias)!=owner:
                        raise ValueError('来源归属与此前记录不一致。')
                self._wallet(db,entry,seed=True)
            for entry in profiles:
                data=_profile(entry)
                for key in ('details','tiers','peak','offpeak','no_write_charge','cache_write_per_million'):
                    if key in entry:
                        data[key]=entry[key]
                db.execute('INSERT OR IGNORE INTO profiles VALUES (?,?,?,?)',
                           (data['provider'],data['model'],data['effort'],_json(data)))

    def update(self, project, body):
        action = body.get('action')
        with self.db(True) as db:
            if action=='wallet':
                data=self._wallet(db,body)
            elif action=='reserve_price':
                key=(_text(body.get('provider')),_text(body.get('model'),limit=512),
                     _text(body.get('effort',''),optional=True))
                old=db.execute('SELECT body FROM profiles WHERE provider=? AND model=? AND effort=?',key).fetchone()
                if not old:
                    raise ValueError('单价已变化，请刷新后再试。')
                data=json.loads(old[0])
                data['reserve']=_value(_n(body.get('reserve'),optional=True))
                db.execute('UPDATE profiles SET body=? WHERE provider=? AND model=? AND effort=?',(_json(data),*key))
            elif action == 'profile':
                data = _profile(body)
                data['unit']=self._billing_unit(db,data['provider'],data['unit'])
                db.execute('INSERT OR REPLACE INTO profiles VALUES (?,?,?,?)',
                           (data['provider'],data['model'],data['effort'],_json(data)))
            elif action == 'balance':
                provider,unit = _text(body.get('provider')),_unit(body.get('unit'))
                source = _text(body.get('source'),'余额来源')
                unit=self._billing_unit(db,provider,unit)
                amount,digit=_balance_parts(body.get('amount'))
                at=time.time()
                db.execute('INSERT INTO balances VALUES (?,?,?,?,?,0,NULL,?)',
                           (provider,unit,amount,source,at,provider))
                if digit:
                    db.execute('INSERT INTO balance_digits VALUES (?,?,?,?,?)',(provider,unit,source,at,digit))
                return
            elif action == 'budget':
                unit = _unit(body.get('unit'))
                amount = _n(body['budget'], optional=True) if 'budget' in body else _n(None)
                if amount is None:
                    db.execute('DELETE FROM budgets WHERE project=? AND unit=?',(project,unit))
                else:
                    db.execute('INSERT OR REPLACE INTO budgets VALUES(?,?,?)',(project,unit,amount))
                data = dict(unit=unit, budget=_value(amount))
            elif action == 'receipts':
                rows = body.get('rows')
                if not isinstance(rows,list) or not 1 <= len(rows) <= 500:
                    raise ValueError('单批请提供 1 至 500 条原始费用回执。')
                for row in rows:
                    self._receipt(db,project,row)
                return
            elif action in ('review','release'):
                run_id = _text(body.get('run_id'))
                run = db.execute('SELECT * FROM runs WHERE run_id=? AND project=?',(run_id,project)).fetchone()
                if not run or run['status']=='running':
                    raise ValueError('请选择本项目已结束的运行。')
                data = dict(run_id=run_id)
                if action=='review':
                    success = body.get('success')
                    quality = _value(_n(body.get('quality'),optional=True))
                    rework = _n(body.get('rework'),optional=True)
                    if type(success) is not bool or (quality is not None and quality > 100):
                        raise ValueError('请确认结果与 0–100 的质量分。')
                    if rework is not None and not run['unit']:
                        raise ValueError('费用单位未知，请先关联费用回执。')
                    db.execute('UPDATE runs SET success=?,quality=?,rework=? WHERE run_id=?',
                               (int(success),quality,rework,run_id))
                    data.update(success=success,quality=quality,rework=_value(rework))
                else:
                    if run['reserved'] is None or run['actual'] is not None:
                        raise ValueError('此运行没有待核对的预留。')
                    db.execute('UPDATE runs SET released=1,reserved=NULL WHERE run_id=?',(run_id,))
            else:
                raise ValueError('费用操作无效。')
            db.execute('INSERT INTO changes VALUES (?,?,?,?)',(time.time(),project,action,_json(data)))

    def sync_quota(self, snapshot):
        """Retain timestamp and original unit. Never treat an account spend as a run receipt."""
        from quota import _checked_timestamp, CACHE_STALE_SECONDS
        rows, spends = [], []
        for account in snapshot.get('accounts',[]):
            result = account.get('result') or {}
            at = _checked_timestamp(result.get('checked_at'))
            if result.get('status')!='ok' or not at:
                continue
            pool = next(iter(account.get('probe_ids') or account['ids']), '')
            for provider in account['ids']:
                def add(item, label, expires=None):
                    try:
                        unit = _unit(item['unit'])
                        n = _n(item['amount'],negative=True)
                    except (ValueError, KeyError, TypeError):
                        return
                    rows.append((provider,unit,n,label,at,int(bool(result.get('stale'))),
                                 min(at+CACHE_STALE_SECONDS,expires or float('inf')),pool))
                source = str(account.get('adapter') or 'MW') + ' ' + str(result.get('endpoint') or '额度')
                if (result.get('balance') or {}).get('reported_unit') in ('USD','$'):
                    source+=' · 原标 USD 按人民币记'
                add(result.get('balance'),source)
                used = result.get('used') or {}
                if provider==pool and used.get('unit') and used.get('amount') is not None:
                    try:
                        spends.append((provider,_unit(used['unit']),_n(used['amount']),
                                       source+' · '+(result.get('used_label') or '已用'),at))
                    except ValueError:
                        pass
                for key,label in (('key_cost','密钥标价小计'),('key_actual_cost','密钥实际扣额')):
                    charge=result.get(key) if provider==pool else None
                    if isinstance(charge,dict):
                        try:
                            spends.append((provider,_unit(charge.get('unit')),_n(charge.get('amount')),
                                           source+' · '+label,at))
                        except ValueError:
                            pass
                # Some /usage snapshots omit usage.total but keep the model
                # breakdown. These are provider-level observations, not invoices.
                if provider==pool and not result.get('key_actual_cost') and result.get('balance'):
                    for line in result.get('key_models') or []:
                        for key,label in (('cost','标价'),('actual_cost','实际扣额')):
                            try:
                                spends.append((provider,_unit(result['balance']['unit']),_n(line.get(key)),
                                               source+' · 密钥模型 '+line['model']+' '+label,at))
                            except (KeyError,ValueError,TypeError):
                                pass
                for window in result.get('windows',[]):
                    if type(window.get('remaining')) in (int,float):
                        name = ' '.join(str(window.get(k) or '') for k in ('group','name')).strip()
                        add(dict(unit='%',amount=round(window['remaining']*100,6)),source+' '+name,
                            _checked_timestamp(window.get('reset_at')))
        if rows or spends:
            with self.db(True) as db:
                db.executemany('INSERT OR IGNORE INTO balances VALUES(?,?,?,?,?,?,?,?)',rows)
                db.executemany('INSERT OR IGNORE INTO account_usage VALUES(?,?,?,?,?)',spends)

    @staticmethod
    def _current(db, provider, model, effort):
        row = db.execute("SELECT body FROM profiles WHERE provider=? AND model=? AND effort IN (?,'') "
                         "ORDER BY length(effort) DESC LIMIT 1", (provider,model,effort)).fetchone()
        return json.loads(row[0]) if row else {}

    @staticmethod
    def _totals(db, project):
        totals = {}
        def bucket(unit):
            return totals.setdefault(unit,dict(unit=unit,budget=None,actual=None,estimated=None,reserved=None,
                                               available=None,unknown=0,committed=0))
        for unit,cap in db.execute('SELECT unit,cap FROM budgets WHERE project=?',(project,)):
            bucket(unit)['budget'] = cap
        for row in db.execute('SELECT unit,actual,reserved,estimated,status FROM runs WHERE project=?',(project,)):
            group = bucket(row['unit'])
            if row['actual'] is None:
                group['unknown'] += 1
            for key in ('actual','estimated','reserved'):
                if row[key] is not None and (key=='actual' or row['actual'] is None):
                    group[key] = (group[key] or 0) + row[key]
            amount = _charge(row)
            if amount is not None:
                group['committed'] += amount
        for unit,amount in db.execute('SELECT unit,amount FROM receipts WHERE project=? AND run_id IS NULL',(project,)):
            group = bucket(unit)
            group['actual'] = (group['actual'] or 0) + amount
            group['committed'] += amount
        for group in totals.values():
            if group['budget'] is not None:
                group['available'] = group['budget'] - group['committed']
        return totals

    def reserve(self, project, run_id, provider, model, effort='', task='general', *, route=None, message_id='',
                team_id=None, team_cap=None, currency='CNY'):
        with self.db(True) as db:
            existing = db.execute('SELECT * FROM runs WHERE run_id=?',(run_id,)).fetchone()
            if existing:
                if tuple(existing[k] for k in ('project','provider','model','effort','task')) != (
                        project,provider,model,effort,task) or existing['status'] != 'running':
                    raise ValueError('运行号已经使用，拒绝重复派发。')
                return
            profile = self._current(db,provider,model,effort) or _legacy(route)
            funding=self._funding(db.execute('SELECT * FROM purchases WHERE provider=? ORDER BY at DESC LIMIT 1',
                                             (self._owner(db,provider),)).fetchone())
            if funding.get('dollar_label_cny') and profile.get('unit') in (None,'USD','$'):
                profile=dict(profile,unit='CNY',kind='metered')
            if funding and profile.get('unit')==funding['unit'] and not funding.get('conditional_credit'):
                profile=dict(profile,cash_rate=funding['cash_rate'],cash_unit=funding['cash_unit'],
                             purchase_period=funding['period'])
            unit = profile.get('unit')
            held = _n(profile.get('reserve'),optional=True)
            if db.execute('SELECT 1 FROM budgets WHERE project=?',(project,)).fetchone():
                group = self._totals(db,project).get(unit)
                if not group or group['budget'] is None or not held:
                    raise BudgetHold('项目已启用预算，请在「费用与预算」中为此模型配置同单位预算和正数单轮预留。')
                if held > group['available']:
                    raise BudgetHold('项目可用预算不足，已计入其他任务预留。本次没有派发。')
                if db.execute("SELECT 1 FROM runs WHERE project=? AND status='running' AND reserved IS NULL",
                              (project,)).fetchone():
                    raise BudgetHold('项目中仍有未预留的运行，请待其结束后再派发。')
            if team_cap is not None and held:
                pending_cash=_as_cash(held,unit,profile,currency)
                prior=[_as_cash(_charge(r),r['unit'],json.loads(r['profile']),currency)
                       for r in db.execute('SELECT * FROM runs WHERE team_id=?',(team_id,))]
                committed=sum(v for v in prior if v is not None)
                if pending_cash is not None and pending_cash+committed>_n(team_cap):
                    raise BudgetHold('项目组本轮预留会超出托管现金阈值，已暂停派发。')
            if held and not funding.get('credit_first'):
                owner=self._owner(db,provider)
                latest=db.execute("""SELECT * FROM balances WHERE unit=? AND (provider=? OR provider IN
                                  (SELECT alias FROM wallet_aliases WHERE provider=?)) ORDER BY at DESC LIMIT 1""",
                                  (unit,provider,owner)).fetchone()
                if latest and not latest['stale'] and (latest['expires'] or float('inf'))>time.time():
                    # A window is a rate limit, not a wallet. Pool aliases share one balance.
                    pool = latest['pool']
                    pending = sum(_charge(r) or 0 for r in db.execute(
                        '''SELECT * FROM runs WHERE unit=? AND (reserved IS NOT NULL OR ended>=?)
                        AND (provider IN (SELECT provider FROM balances WHERE pool=? AND unit=? AND at=?)
                        OR provider IN (SELECT alias FROM wallet_aliases WHERE provider=?))''',
                        (unit,latest['at'],pool,unit,latest['at'],owner)))
                    if unit!='%' and held+pending>latest['amount']:
                        raise BudgetHold('同一来源可用余额不足，已计入其他任务占用。请核对最新额度。')
            db.execute('''INSERT INTO runs(run_id,project,provider,model,effort,task,unit,profile,status,
                       started,reserved,message_id,team_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                       (run_id,project,provider,model,effort,task,unit,_json(profile),'running',
                        time.time(),held,message_id,team_id))

    @contextmanager
    def launch(self, run_id):
        try:
            yield
        except BaseException:
            self.abort(run_id)
            raise

    def bind(self, run_id, message_id, team_id=None):
        with self.db(True) as db:
            db.execute('UPDATE runs SET message_id=?,team_id=COALESCE(?,team_id) WHERE run_id=?',
                       (message_id,team_id,run_id))

    def abort(self, run_id):
        """Only for a host-verified failure before the worker was launched."""
        with self.db(True) as db:
            db.execute("DELETE FROM runs WHERE run_id=? AND status='running' AND NOT EXISTS "
                       "(SELECT 1 FROM events WHERE run_id=?)",(run_id,run_id))

    def checkpoint(self, run_id, count):
        # The native worker emits cumulative counts. Replays and out-of-order
        # status delivery must not create extra checkpoints or billable calls.
        if type(count) is not int or not 1 <= count <= 2**53 - 1:
            return
        with self.db(True) as db:
            db.execute('''INSERT INTO run_checkpoints SELECT run_id,? FROM runs
                          WHERE run_id=? AND status='running'
                          ON CONFLICT(run_id) DO UPDATE SET count=MAX(count,excluded.count)''', (count,run_id))

    def observe(self, run_id, event):
        kind = event.get('type')
        if kind not in ('usage','compaction_usage','result'):
            return
        step = event.get('sequence' if kind == 'compaction_usage' else 'step')
        if kind == 'result':
            if not event.get('usage'):
                return
            identity = 'result'
        elif isinstance(event.get('event_id'),str) and event['event_id']:
            identity = kind + ':id:' + _text(event['event_id'])
        elif type(step) is int and 1 <= step <= 2**53 - 1:
            identity = f'{kind}:{step}'
        else:
            return
        usage = normalize_usage(event.get('raw',event.get('usage')),event.get('protocol'))
        if event.get('usage_missing') is True:
            usage['usage_missing'] = True
        if kind == 'compaction_usage':
            handoff_usage.mark_summary(usage,event)
        if event.get('aggregate') or kind=='result':
            usage['aggregate']=True
        receipt = event.get('confirmed_cost')
        unit = amount = None
        if isinstance(receipt,dict):
            try:
                unit = _unit(receipt.get('currency') or receipt.get('unit'))
                amount = _n(receipt.get('amount'))
            except ValueError:
                unit = amount = None
        with self.db(True) as db:
            run = db.execute('SELECT * FROM runs WHERE run_id=?',(run_id,)).fetchone()
            if not run or run['status']!='running':
                return
            if unit:
                unit=self._billing_unit(db,run['provider'],unit)
            # Worker aggregates include runtime compaction but never host preflight jobs.
            if kind=='result' and db.execute(
                    "SELECT 1 FROM events WHERE run_id=? AND id NOT GLOB 'compaction_usage:id:preflight:*'",
                    (run_id,)).fetchone():
                return
            if kind=='usage' or (kind=='compaction_usage' and usage['purpose']!='preflight'):
                db.execute("DELETE FROM events WHERE run_id=? AND id='result'",(run_id,))
            quote = event.get('cli_reference_usd')
            if type(quote) in (int,float) and 0 <= quote <= 10**9:
                db.execute('INSERT OR IGNORE INTO quotes VALUES(?,?,?,?)',
                           (run_id,'Claude Code total_cost_usd',quote,'USD'))
            db.execute('INSERT OR IGNORE INTO events VALUES(?,?,?,?,?)',(run_id,identity,_json(usage),unit,amount))
            db.execute('INSERT OR IGNORE INTO observed_at VALUES(?,?,?)',(run_id,identity,time.time()))
            # Update the outstanding commitment as soon as measured spend exceeds the initial provision.
            profile = json.loads(run['profile'])
            if run['reserved'] is not None and run['unit']:
                # A missing charge cannot erase a prior confirmed part of this commitment.
                known = db.execute('SELECT SUM(amount) FROM events WHERE run_id=? AND unit=?',
                                   (run_id,run['unit'])).fetchone()[0]
                if profile.get('tiers') or profile.get('peak') or any(profile.get(k) is not None for k in RATES):
                    est, paid, _ = self._amounts(db,run,profile)
                    known = paid if paid is not None else est if est is not None else known
                if known is not None and known > run['reserved']:
                    db.execute('UPDATE runs SET reserved=? WHERE run_id=?',(known,run_id))

    @staticmethod
    def _amounts(db, run, profile):
        items = db.execute('SELECT e.*,o.at FROM events e LEFT JOIN observed_at o USING(run_id,id) WHERE e.run_id=?',
                           (run['run_id'],)).fetchall()
        usage = [json.loads(e['usage']) for e in items]
        summary = summarize_usages(usage)
        units = {e['unit'] for e in items if e['amount'] is not None}
        if len(units)>1 or (run['unit'] and units and run['unit'] not in units):
            return None,None,summary
        if items and all(e['amount'] is not None for e in items):
            return None,sum(e['amount'] for e in items),summary
        if not items or not profile:
            return None,None,summary
        total = Decimal(0)
        for item,record in zip(items,usage):
            if item['amount'] is not None:
                total += item['amount']
                continue
            amount,complete = cost_rules.estimate(profile,record,item['at'],aggregate=record.get('aggregate') or item['id']=='result')
            if not complete or amount is None:
                return None,None,summary
            total += Decimal(str(amount))*SCALE
        return int(total.to_integral_value(rounding=ROUND_CEILING)),None,summary

    def finish(self, run_id, status, *, incomplete=False):
        with self.db(True) as db:
            row = db.execute('SELECT * FROM runs WHERE run_id=?',(run_id,)).fetchone()
            if not row or row['status']!='running':
                return
            estimate,actual,usage = self._amounts(db,row,json.loads(row['profile']))
            if incomplete:
                estimate = actual = None
            unit = row['unit']
            if actual is not None and not unit:
                unit = db.execute('SELECT unit FROM events WHERE run_id=? LIMIT 1',(run_id,)).fetchone()[0]
            hold = row['reserved'] if estimate is None and actual is None else None
            db.execute('UPDATE runs SET status=?,ended=?,actual=?,estimated=?,reserved=?,unit=?,usage=? WHERE run_id=?',
                       (status,time.time(),actual,estimate,hold,unit,_json(usage),run_id))

    def settle_abandoned(self, app):
        """Reconcile only a confirmed terminal message, never guess from process age."""
        with self.db() as db:
            pending = db.execute("SELECT run_id,message_id FROM runs WHERE status='running'").fetchall()
        if not pending:
            return
        with app.lock, app.store._connection() as db:
            for run_id, message_id in pending:
                if run_id in app.runs or (app.inbox_root / run_id).exists():
                    continue
                row = db.execute("SELECT status FROM messages WHERE id=? AND role='assistant'",(message_id,)).fetchone()
                if row and row[0] in ('error','complete','cancelled'):
                    self.finish(run_id,row[0])

    @staticmethod
    def _run(row):
        fields = ('run_id','provider','model','effort','task','unit','status','quality','success','released','started')
        result = {k:row[k] for k in fields}
        result.update({k:_value(row[k]) for k in ('actual','estimated','reserved','rework')})
        result['seconds'] = round(row['ended']-row['started'],3) if row['ended'] else None
        result['usage'] = json.loads(row['usage']) if row['usage'] else None
        profile=json.loads(row['profile'])
        result['source']=profile.get('source')
        result['cash_unit']=profile.get('cash_unit')
        result['cash_estimate']=None
        amount=result['actual'] if result['actual'] is not None else result['estimated']
        if profile.get('cash_rate') is not None and amount is not None and profile.get('unit')==result['unit']:
            result['cash_estimate']=round(amount*profile['cash_rate'],9)
        return result

    @staticmethod
    def _stats(runs):
        groups = defaultdict(list)
        for r in runs:
            if r['status']!='running':
                groups[tuple(r[k] for k in ('provider','model','effort','task','unit'))].append(r)
        stats = []
        for (provider,model,effort,task,unit),rows in groups.items():
            rows = rows[:60]
            reviewed = [r for r in rows if r['success'] is not None]
            unreviewed = [r for r in rows if r['success'] is None]
            failed = [r for r in unreviewed if r['status'] in ('failed','error','interrupted')]
            def cost(row):
                return row['actual'] if row['actual'] is not None else row['estimated']
            def subtotal(group):
                known = [cost(r) for r in group if cost(r) is not None]
                return round(sum(known),9) if known else None
            missing = sum(cost(r) is None for r in rows)
            # Multiple reviewed attempts for one assignment cannot qualify a
            # route for ranking by themselves. Standalone runs remain separate.
            reviewed_tasks = len({r.get('_assignment',r['run_id']) for r in reviewed})
            rate = _mean(r['success'] for r in reviewed)
            quality = _mean(r['quality'] for r in reviewed)
            costs = [cost(r) for r in reviewed]
            rework = _mean(r['rework'] for r in reviewed)
            # Independent retries until acceptance. Never equate execution success with quality.
            expected = None
            if rate and all(v is not None for v in costs):
                expected = (_mean(costs)+(rework if rework is not None else 0))/rate
            # Preserve the reviewed-only statistic. Also show a cost including
            # terminal failures with no review. No implied verdict for a run.
            with_failures = None
            if expected is not None and not missing:
                with_failures = expected + (subtotal(failed) or 0) / sum(r['success'] for r in reviewed)
            stats.append(dict(provider=provider,model=model,effort=effort,task=task,unit=unit,
                              reviewed_tasks=reviewed_tasks,review_coverage=len(reviewed)/len(rows),
                              unreviewed=len(unreviewed),unreviewed_cost=subtotal(unreviewed),
                              unreviewed_failures=len(failed),unreviewed_failure_cost=subtotal(failed),
                              unpriced_failures=sum(cost(r) is None for r in failed),
                              known_cost=subtotal(rows),unpriced=missing,expected_with_failures=with_failures,
                              samples=len(rows),reviewed=len(reviewed),success_rate=rate,quality=quality,
                              quality_samples=sum(r['quality'] is not None for r in reviewed),
                              seconds=_mean(r['seconds'] for r in rows),rework=rework,expected=expected,
                              rework_samples=sum(r['rework'] is not None for r in reviewed)))
        return stats

    def snapshot(self, project):
        with self.db() as db:
            db.execute('BEGIN')
            totals = list(self._totals(db,project).values())
            for group in totals:
                for key in ('budget','actual','reserved','estimated','available','committed'):
                    group[key]=_value(group[key])
            profiles = [json.loads(r[0]) for r in db.execute('SELECT body FROM profiles')]
            receipts = [dict(r,amount=_value(r['amount'])) for r in db.execute(
                'SELECT * FROM receipts WHERE project=? ORDER BY at DESC LIMIT 200',(project,))]
            balances = []
            for row in db.execute("""SELECT balances.*,COALESCE(digit,0) AS digit FROM balances
                    LEFT JOIN balance_digits USING(provider,unit,source,at) ORDER BY at DESC LIMIT 400"""):
                r=dict(row)
                r['amount']=(r['amount']*10+r.pop('digit'))/(10*SCALE)
                r['stale']=bool(r['stale'] or (r['expires'] and r['expires']<=time.time()))
                balances.append(r)
            runs = []
            visible = {}
            for i,row in enumerate(db.execute("""SELECT r.*,c.count AS checkpoints FROM runs r
                    LEFT JOIN run_checkpoints c USING(run_id) WHERE r.project=? ORDER BY r.started DESC LIMIT 2000""",
                    (project,))):
                run = self._run(row)
                runs.append(run)
                if i < 150 or run['reserved'] is not None:
                    visible[run['run_id']] = (run,row['checkpoints'])
            # Read live records and settled summary subsets in batches. Never
            # re-add them to the aggregate or reprice them using today's rates.
            ids = list(visible)
            for offset in range(0,len(ids),400):
                batch = ids[offset:offset+400]
                marks = ','.join('?' for _ in batch)
                summaries,live = defaultdict(list),defaultdict(list)
                for key,name,payload,status in db.execute(f"""SELECT e.run_id,e.id,e.usage,r.status
                         FROM events e JOIN runs r USING(run_id) WHERE e.run_id IN ({marks})
                         AND (r.status='running' OR e.id GLOB 'compaction_usage:*')""",batch):
                    record = json.loads(payload)
                    if name.startswith('compaction_usage:'):
                        summaries[key].append(record)
                    if status=='running':
                        live[key].append(record)
                for key in batch:
                    run,checkpoints = visible[key]
                    if summaries[key] or checkpoints:
                        run['handoff'] = dict(handoff_usage.breakdown(summaries[key]) or {},checkpoints=checkpoints)
                    if run['status']=='running':
                        run['seconds'] = round(max(0,time.time()-run['started']),3)
                        run['usage'] = summarize_usages(live[key])
            quotes = {r['run_id']:r['amount'] for r in db.execute(
                 'SELECT q.* FROM quotes q JOIN runs r ON q.run_id=r.run_id WHERE r.project=?',(project,))}
            spends = [dict(r,amount=_value(r['amount'])) for r in db.execute(
                      'SELECT * FROM account_usage ORDER BY at DESC LIMIT 100')]
            run_split={}
            funding=self._purchases(db,balances,spends,run_split)
        for row in runs:
            row.update(run_split.get(row['run_id'],{}))
            row['cli_reference_usd'] = quotes.get(row['run_id'])
        self._apply_reviews(project,runs)
        stats = self._stats(runs)
        for row in runs:
            row.pop('_assignment',None)
        return dict(**funding,profiles=profiles,totals=totals,balances=balances,account_usage=spends,stats=stats,
                    runs=[r for r,_ in visible.values()],receipts=receipts)

    def _apply_reviews(self, project, runs):
        # Use explicit managed-team verdicts only. Manual calibrations take priority.
        path = self.path.with_name('project-teams.sqlite3')
        if not runs or not path.exists():
            return
        from contextlib import closing
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='team_evaluations'").fetchone():
                return
            results = {}
            assignments = {}
            for handle,verdict,team_id,task_id in db.execute('''SELECT a.handle,e.verdict,e.team_id,e.task_id
                    FROM team_evaluations e JOIN team_attempts a ON e.attempt_id=a.id
                    WHERE e.project_id=? ORDER BY e.created_at,e.rowid''',(project,)):
                run_id = json.loads(handle).get('run_id')
                if run_id:
                    assignments[run_id] = (team_id,task_id)
                    if verdict in ('accepted','rejected','needs_revision'):
                        results[run_id] = verdict
        for row in runs:
            if row['run_id'] in assignments:
                row['_assignment'] = assignments[row['run_id']]
            if row['success'] is None and row['run_id'] in results:
                row['success'] = results[row['run_id']]=='accepted'
                row['managed_review'] = True

    def trials(self):
        # Local synthetic checks are context only, never a project review.
        # Import only bounded counters and dates, never model output or free text.
        try:
            rows=json.loads((self.path.parent/'route-trials.json').read_bytes())
        except (OSError,ValueError):
            return {}
        out={}
        if not isinstance(rows,list):return out
        for row in rows:
            if not isinstance(row,dict) or not all(isinstance(row.get(k),str) for k in ('provider','model','date')):
                continue
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',row['date']):continue
            pairs=[('completed','attempts'),('correct','questions'),('repairs_passed','repairs')]
            if not all(type(row.get(k))==int and 0<=row[k]<=10000 for pair in pairs for k in pair):
                continue
            if not row['attempts'] or any(row[a]>row[b] for a,b in pairs):continue
            clean={k:row[k] for k in ['date']+[x for pair in pairs for x in pair]}
            for key,limit in (('sql_passed','sql_cases'),('review_points','review_max')):
                total,value=row.get(limit),row.get(key)
                if type(total) is int and 0<total<=10000 and (value is None or type(value) is int and 0<=value<=total):
                    clean.update({key:value,limit:total})
            out[row['provider'],row['model']]=clean
        return out

    def annotate(self, project, task, routes):
        """Same task, same exact model, provider, effort and unit. No sharing user content."""
        snap = self.snapshot(project)
        trials=self.trials()
        by_key = {(r['provider'],r['model'],r['effort']):r for r in snap['profiles']}
        stats = {(r['provider'],r['model'],r['effort'],r['unit']):r for r in snap['stats'] if r['task']==task}
        wallets={a:w for w in snap['wallets'] for a in w['aliases']}
        caps = {r['unit']:r for r in snap['totals'] if r['budget'] is not None}
        for route in routes:
            provider,model = route['provider'],route['model']
            key = (provider,model,route.get('effort') or '')
            p = by_key.get(key) or by_key.get((provider,model,'')) or _legacy(route)
            wallet=wallets.get(provider,{})
            unit=p.get('unit') or wallet.get('unit')
            if wallet.get('dollar_label_cny') and unit in ('USD','$'):
                unit='CNY'
            s = stats.get((*key,unit)) or {}
            bal=next((b for b in snap['balances'] if b['provider'] in wallet.get('aliases',[provider])
                        and (not unit or b['unit']==unit)),None)
            if bal and bal['stale']:
                bal=None
            if unit=='%' and wallet.get('unit')=='%' and not wallet.get('stale') and wallet.get('remaining') is not None:
                bal={'amount':wallet['remaining'],'unit':'%'}
            cash_rate=wallet.get('cash_rate') if wallet.get('unit')==unit and not wallet.get('conditional_credit') else None
            comparison = s.get('expected')
            cash=round(comparison*cash_rate,9) if cash_rate is not None and comparison is not None else None
            credit=wallet.get('credit_available') if wallet.get('credit_first') and unit==wallet['unit'] else None
            if credit is not None:
                bal=None
                if comparison is not None:
                    cash=round(max(0,comparison-credit),9)
            cap = caps.get(unit)
            hold = p.get('reserve')
            if not p and not s and not caps and not bal and not wallet:
                continue
            blocked = bool(caps and (not cap or not hold or cap['available']<hold))
            if bal and unit and unit!='%' and hold and bal['amount']<hold:
                blocked=True
            # No source text or user-supplied receipt data in model instructions.
            rates=cost_rules.select(p,{},time.time())
            route['economy'] = dict(kind=p.get('kind') or wallet.get('kind') or route.get('billing_kind'),unit=unit,
                cash_rate=cash_rate,cash_unit=wallet.get('cash_unit') if cash_rate is not None or credit is not None else None,
                coupon_estimate=credit,synthetic=trials.get((provider,model)),
                expected_cash=cash,conditional_credit=wallet.get('conditional_credit'),
                pricing='tiers' if p.get('tiers') else 'time' if p.get('peak') else None,
                reserve=hold,remaining=cap['available'] if cap else None,blocked=blocked,
                balance=bal['amount'] if bal else None,balance_unit=bal['unit'] if bal else None,
                rates=rates or None,
                task=task,**{k:s.get(k) for k in ('reviewed','quality','quality_samples','expected','success_rate','seconds','rework',
                     'samples','reviewed_tasks','review_coverage','unreviewed','unreviewed_cost','unreviewed_failures',
                     'unreviewed_failure_cost','unpriced_failures','known_cost','unpriced','expected_with_failures')})
        return routes


def account_project(store, project):
    entry = next((x for x in store.projects() if x['id']==project),None)
    if not entry:
        raise ValueError('项目不存在，请先选择项目。')
    return entry.get('parent_project_id') or project


def sync(app):
    import quota
    quota.configure(app.data_dir)
    app.economy.sync_quota(quota.cached())


def http(app, body, write=False):
    project = account_project(app.store,body.get('project_id'))
    catalog = app.team_routes.catalog(project)
    routes = [dict(provider=r['provider'],model=r['model'],label=r['label'],provider_label=r.get('provider_label',''),
                   efforts=[o['value'] for o in (r.get('effort_capability') or {}).get('options',[])])
              for r in catalog]
    if write:
        if body.get('action')=='wallet' and not (any(r['provider']==body.get('provider') for r in routes) or
               any(body.get('provider') in w['aliases'] for w in app.economy.snapshot(project)['wallets'])):
            raise ValueError('请先选择已有来源。')
        if body.get('action') == 'profile' and not any(
            r['provider']==body.get('provider') and r['model']==body.get('model') and
            (not body.get('effort') or body['effort'] in r['efforts']) for r in routes):
            raise ValueError('来源、模型或思考强度已变化，请刷新后再保存。')
        app.economy.update(project,body)
    sync(app)
    result = app.economy.snapshot(project)
    known = {(p['provider'],p['model'],p['effort']) for p in result['profiles']}
    for r in catalog:
        p = _legacy(r)
        if p and (r['provider'],r['model'],'') not in known:
            result['profiles'].append(dict(p,provider=r['provider'],model=r['model'],effort='',reserve=None))
    # Keep retired accounts and their payments in history only. Do not make
    # their old balance or prices look like a current dispatch option.
    import providers
    muted=providers.muted_sources(app.data_dir)
    if muted:
        retired=muted | {r['id'] for r in providers._read(app.data_dir) if r.get('api_source_id') in muted}
        for name in ('profiles','balances','account_usage'):
            result[name]=[r for r in result[name] if r['provider'] not in retired]
        # A muted group may still be the historical owner of a shared wallet.
        # Use an active alias for display only. New edits map back via _owner.
        visible=[]
        for wallet in result['wallets']:
            ids=[pid for pid in wallet['aliases'] if pid not in retired]
            if ids:
                provider=wallet['provider'] if wallet['provider'] in ids else ids[0]
                visible.append(dict(wallet,aliases=ids,provider=provider))
        result['wallets']=visible
    at=time.time()
    active={(r['provider'],r['model']):r for r in catalog if r.get('available',True)}
    trials=app.economy.trials()
    for profile in result['profiles']:
        key=profile['provider'],profile['model']
        entry=active.get(key)
        if key in trials:
            profile['synthetic']=trials[key]
        if entry and not entry.get('catalog_notice'):
            profile['sample_price']=_sample_price(profile,at)
        elif entry:
            profile['catalog_notice']=entry['catalog_notice']
    return dict(result,routes=routes,project_id=project)

