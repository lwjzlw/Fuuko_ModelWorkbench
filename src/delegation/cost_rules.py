"""Single-request tariff selection. Timestamps are usage observation times, never invoice times."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from team_budget import _estimate

FIELDS = ('input_per_million','cached_input_per_million','output_per_million',
          'cache_write_per_million','per_request')
_ZONE = timezone(timedelta(hours=8))
# State Council calendar. Beyond the verified period weekday daytime is unknown.
_HOLIDAY_2027 = ((101,103),(205,213),(403,405),(501,505),(609,609),(915,915),(1001,1007))


def period(ts):
    if ts is None:
        return None
    t = datetime.fromtimestamp(ts,_ZONE)
    if t.weekday() >= 5 or not (9 <= t.hour < 12 or 14 <= t.hour < 18):
        return 'offpeak'
    md = t.month*100+t.day
    if t.year == 2027:
        return 'offpeak' if any(a<=md<=b for a,b in _HOLIDAY_2027) else 'peak'
    if t.year==2026 and md>=1226:
        return 'peak'
    return None


def select(profile, usage, ts, *, aggregate=False):
    p = profile
    if aggregate and p.get('per_request'):
        return {}
    if p.get('peak'):
        if aggregate:
            return {}
        p=p.get(period(ts)) or {}
    if p.get('tiers'):
        tokens=usage.get('input_tokens')
        if aggregate or tokens is None:
            return {}
        p=next((t for t in p['tiers'] if t.get('up_to') is None or tokens<=t['up_to']),{})
    return {f:p[f] for f in FIELDS if p.get(f) is not None}


def estimate(profile, usage, ts, *, aggregate=False):
    price=select(profile,usage,ts,aggregate=aggregate)
    if not price:
        return None,False
    if 'cache_write_per_million' in price and not any(k in price for k in FIELDS[:3]):
        return None,False
    record=dict(usage)
    # Only tariffs explicitly declaring that a hit/miss partition covers the
    # entire input can omit cache creation. Preserve the unaltered usage event.
    if record.get('cache_write_tokens') is None and profile.get('no_write_charge'):
        total,read,plain=(record.get(k) for k in ('input_tokens','cache_read_tokens','uncached_input_tokens'))
        if total is not None and read is not None and (plain is None or plain+read==total):
            record['cache_write_tokens']=0
    full=record.get('input_tokens')
    parts=[record.get(k) for k in ('cache_read_tokens','uncached_input_tokens','cache_write_tokens')]
    if full is not None and (sum(v or 0 for v in parts)>full or (
            None not in parts and sum(parts)!=full)):
        return None,False
    write=record.get('cache_write_tokens')
    if not write:
        return _estimate(record,price)
    if price.get('cache_write_per_million') is None or record.get('input_tokens') is None:
        return None,False
    record['input_tokens']-=write
    if record['input_tokens']<0:
        return None,False
    record['cache_write_tokens']=0
    cost,ok=_estimate(record,price)
    if not ok or cost is None:
        return None,False
    return float(Decimal(str(cost))+Decimal(write)*Decimal(str(price['cache_write_per_million']))/1000000), True

