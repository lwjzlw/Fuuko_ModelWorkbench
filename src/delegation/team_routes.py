"""Project-team settings and credential-free execution-route directory.

Discovery does not probe models, start agents or decrypt credentials. Capability
observations inform recommendations; missing or unsuccessful observations never
remove an otherwise configured and explicitly allowed route. There is no member
or concurrency limit here. Budgets exist only when the user configures them.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading
from urllib.parse import quote, unquote, urlsplit, urlunsplit
import uuid

import reasoning_effort


class TeamRouteError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


DEFAULTS = {
    'strategy': 'balanced', 'allowed_routes': [], 'coordinator': {}, 'role_bindings': {},
    'route_profiles': {}, 'review_policy': 'adaptive', 'workspace_policy': 'shared', 'delivery_policy': 'classic',
    'pause_on_unknown_cost': False, 'use_role_scores': True,
    'max_cash': None, 'cash_currency': 'CNY', 'max_runtime': None, 'max_steps': None,
}
ROLES = {'secretary': '秘书', 'frontend': '前端', 'backend': '后端', 'reviewer': '审查'}
_ROLE_ALIASES = {**{label: role for role, label in ROLES.items()}, '审核': 'reviewer', '审阅': 'reviewer'}
EFFORTS = frozenset(('', 'auto', *reasoning_effort.LEVELS))


def upstream_key(route):
    """Only known upstream names, never infer independence from a relay URL."""
    name = str(route.get('upstream') or '').strip()
    # A CLI product name or reseller is not evidence of the model upstream.
    if not name and route.get('service_origin') == 'official' and route.get('source_evidence') == 'configured_endpoint':
        name = str(route.get('operator') or '')
    key = ''.join(name.casefold().split())
    key = {'kimi': 'moonshot', 'moonshotai': 'moonshot'}.get(key, key)
    return '' if key in ('unknown', '未知', '不详', '未指定', '未填写', 'n/a', 'none', '-', '?') else key


def normalize_role(value):
    return _ROLE_ALIASES.get(value, value)


def budget_unlimited(settings):
    budget = settings.get('budget') or {}
    return [key for key in ('max_cash', 'max_runtime', 'max_steps')
            if budget.get(key, settings.get(key)) is None]


def resolve_effort(effort, capability, task=None, strategy='balanced'):
    """Resolve a single attempt without changing settings or guessing a source default.

    An explicit level may use any selectable option, including untested ones.
    Automatic choices prefer declarations or successes and avoid doubtful levels.
    Old attempt snapshots without a capability retain their recorded fixed level.
    """
    if not isinstance(effort, str) or effort not in EFFORTS:
        raise TeamRouteError('team_settings', '思考强度无效。')
    if not effort or capability is None:
        return '' if effort == 'auto' else effort
    if capability.get('mode') != 'level':
        return ''
    options = {o['value']: o.get('status', 'unverified') for o in capability.get('options', ())
               if o.get('value') in reasoning_effort.LEVELS}
    if effort != 'auto':
        return effort if effort in options else ''
    choices = [v for v in reasoning_effort.LEVELS if v != 'none' and options.get(v) in ('verified', 'declared')]
    if not choices:
        choices = [v for v in reasoning_effort.CORE if options.get(v) == 'unverified']
    if not choices:
        return ''

    task = task if isinstance(task, dict) else {'goal': str(task or '')}
    role = normalize_role(task.get('role', ''))
    complexity = task.get('complexity')
    text = ' '.join(str(task.get(k) or '') for k in ('kind', 'title', 'goal', 'description')).lower()
    strategy = task.get('strategy') or strategy
    if (role == 'reviewer' or task.get('review_targets') or task.get('previous_feedback')
            or complexity in ('high', 'complex', 'hard', 'deep')
            or len(task.get('dependencies') or ()) >= 3
            or re.search(r'审查|复审|根因|跨模块|架构|迁移|并发|复杂|\b(review|architecture|migration|concurrency)\b', text)):
        target = 'high'
    elif (complexity in ('low', 'simple', 'light') or role == 'secretary'
          or re.search(r'简单|摘录|摘要|排版|改名|错别字|\b(summary|rename|formatting)\b', text)):
        target = 'low'
    elif strategy == 'quality':
        target = 'high'
    elif strategy in ('time', 'cash', 'subscription'):
        target = 'low'
    else:
        target = 'medium'
    rank = reasoning_effort.LEVELS.index
    return min(choices, key=lambda level: abs(rank(level) - rank(target)))


def route_with_effort(route, effort):
    result = copy.deepcopy(route)
    if result.get('effort', '') != effort:
        result['config_fingerprint'] = hashlib.sha256(_json({
            'route_config': result.get('config_fingerprint', ''), 'role_effort': effort}).encode('utf-8')).hexdigest()
    result.update(effort=effort, role_effort=effort)
    for observation in result.get('observations') or ():
        if 'config_fingerprint' in observation and 'config_fingerprint' in result:
            observation['stale'] = observation['config_fingerprint'] != result['config_fingerprint']
    return result


_UNLISTED = '未在单聊目录中'


def catalog_priority(route):
    """Prefer ordinary picker candidates without revoking explicitly configured IDs."""
    notice = route.get('catalog_notice')
    return 1 if notice == _UNLISTED else 2 if notice else 0


def automatic_member(route):
    """A full route catalog also contains exact defaults, login aliases and old bindings."""
    model = str(route.get('model') or '').rsplit('/', 1)[-1].casefold()
    if route.get('protocol') == 'cli_qoder' or route.get('provider') == 'qoder_cli':
        # Qoder exposes opaque IDs. Its current model label takes precedence
        # over the historical dmodel alias if a future release reassigns it.
        label = str(route.get('label') or '').split(' · ', 1)[0].casefold()
        if label.startswith('deepseek-'):
            model = label
        elif model == 'dmodel':
            return False
    return not re.fullmatch(r'deepseek-(?:v\d+(?:\.\d+)*-)?pro(?:-[\w.-]+)?', model)


def configuration_fingerprint(settings, coordinator=None):
    values = {**copy.deepcopy(DEFAULTS), **{k: v for k, v in settings.items() if k in DEFAULTS}}
    # Preserve the existing score history of unchanged, pre-policy configurations.
    if values['delivery_policy'] == 'classic':
        del values['delivery_policy']
    for key in ('pause_on_unknown_cost', 'use_role_scores'):
        if values[key] is DEFAULTS[key]:
            del values[key]
    if coordinator and coordinator.get('provider') and coordinator.get('model'):
        values['coordinator'] = {'route_id': route_id(coordinator['provider'], coordinator['model']),
                                 'effort': settings.get('coordinator_effort', values['coordinator'].get('effort', ''))}
    return hashlib.sha256(_json(values).encode('utf-8')).hexdigest()


_METADATA = {'revision', 'expected_revision', 'project_id', 'overrides', 'inherited', 'inherit',
             'route_profile_overrides'}
_LOCK = threading.RLock()
_HARNESS = {'cli_codex': 'Codex', 'cli_claude': 'Claude Code', 'cli_kimi': 'Kimi Code',
            'cli_dsh': 'DSH', 'cli_agy': 'Antigravity', 'cli_qoder': 'Qoder'}
_OFFICIAL_HOSTS = {'api.openai.com': 'OpenAI', 'api.anthropic.com': 'Anthropic',
                   'generativelanguage.googleapis.com': 'Google', 'api.deepseek.com': 'DeepSeek',
                   'api.moonshot.cn': 'Moonshot', 'api.moonshot.ai': 'Moonshot',
                   'api.kimi.com': 'Kimi', 'api.x.ai': 'xAI'}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def _native_cli(item):
    # agy uses auth.mode=none. API-backed instances of the same executable
    # belong to the configured endpoint and must never inherit login models.
    return bool(item.get('builtin') and item.get('protocol') in _HARNESS
                and not item.get('api_source_id') and not item.get('base_url'))


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _text(value, field, *, empty=True, maximum=4000):
    if not isinstance(value, str) or len(value) > maximum or '\x00' in value or (not empty and not value.strip()):
        raise TeamRouteError('team_settings', field + '格式无效。')
    return value.strip()


def route_id(provider, model):
    """Stable public identity. Model aliases may contain slashes or colons."""
    return quote(_text(provider, '来源', empty=False, maximum=200), safe='') + '::' + quote(
        _text(model, '模型', empty=False, maximum=500), safe='')


def _split_route(value, route_parts=None):
    value = _text(value, '路线', empty=False, maximum=2200)
    if route_parts is not None and value in route_parts:
        return route_parts[value]
    parts = value.split('::', 1)
    if len(parts) != 2 or not all(parts):
        raise TeamRouteError('team_route', '路线格式无效，请从路线目录选择。')
    provider, model = map(unquote, parts)
    if route_id(provider, model) != value:
        raise TeamRouteError('team_route', '路线标识必须采用目录提供的规范格式。')
    if route_parts is not None:
        route_parts[value] = (provider, model)
    return provider, model


def _string_list(value, field):
    if not isinstance(value, list) or len(value) > 10000:
        raise TeamRouteError('team_settings', field + '须为列表。')
    return list(dict.fromkeys(_text(item, field, empty=False, maximum=2200) for item in value))


def _number(value, field, *, integer=False, zero=False):
    if value is None:
        return None
    if type(value) not in ((int,) if integer else (int, float)) or not math.isfinite(value) or value < 0 or (not zero and value == 0):
        raise TeamRouteError('team_settings', field + ('须为空或非负数。' if zero else '须为空或正数。'))
    return value


def _profile(value):
    if not isinstance(value, dict):
        raise TeamRouteError('team_settings', '路线配置须为对象。')
    value = dict(value)
    for old, new in (('origin', 'service_origin'), ('preferences', 'preferred_for'), ('pricing', 'price')):
        if old in value:
            if new in value and value[new] != value[old]:
                raise TeamRouteError('team_settings', '路线配置别名冲突。')
            value[new] = value.pop(old)
    allowed = {'label', 'service_origin', 'operator', 'upstream', 'account_pool', 'effort',
               'preferred_for', 'enabled', 'price', 'network_proxy', 'prompt_style'}
    if set(value) - allowed:
        raise TeamRouteError('team_settings', '路线含未知或敏感字段；凭据应复用现有来源。')
    result = {}
    for key, item in value.items():
        if key == 'service_origin':
            if item not in ('official', 'proxy', 'relay', 'local', 'unknown'):
                raise TeamRouteError('team_settings', '来源关系无效。')
        elif key == 'effort':
            if not isinstance(item, str) or item not in EFFORTS:
                raise TeamRouteError('team_settings', '思考强度无效。')
        elif key == 'prompt_style':
            if item not in ('auto', 'selective', 'structured'):
                raise TeamRouteError('team_settings', '路线提示风格无效。')
        elif key == 'preferred_for':
            item = _string_list(item, '任务偏好')
        elif key == 'enabled':
            if type(item) is not bool:
                raise TeamRouteError('team_settings', '路线启用状态须为布尔值。')
        elif key == 'price':
            if item is None:
                result[key] = None
                continue
            fields = {'currency', 'input_per_million', 'cached_input_per_million',
                      'output_per_million', 'per_request', 'source', 'checked_at'}
            if not isinstance(item, dict) or set(item) - fields:
                raise TeamRouteError('team_settings', '价格快照格式无效。')
            price = {}
            for name, amount in item.items():
                if name in ('source', 'checked_at'):
                    price[name] = _text(amount, '价格来源')
                elif name == 'currency':
                    price[name] = _currency(amount)
                else:
                    price[name] = _number(amount, '价格', zero=True)
            item = price
        else:
            item = _text(item, key)
            if key == 'network_proxy' and item:
                item = _public_url(item)
        result[key] = item
    return result


def _currency(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z]{3}', value):
        raise TeamRouteError('team_settings', '币种须为三个英文字母。')
    return value.upper()


def _normalize(values, *, route_parts=None):
    if not isinstance(values, dict) or set(values) - set(DEFAULTS):
        raise TeamRouteError('team_settings', '项目组设置包含未知字段。')
    result = {}
    for key, value in values.items():
        if key == 'strategy':
            if value not in ('balanced', 'quality', 'cash', 'subscription', 'time'):
                raise TeamRouteError('team_settings', '选型偏好无效。')
        elif key == 'delivery_policy':
            if value not in ('classic', 'wish', 'verified'):
                raise TeamRouteError('team_settings', '项目组交付方式无效。')
        elif key in ('review_policy', 'workspace_policy'):
            value = {'risk': 'adaptive'}.get(value, value) if isinstance(value, str) else value
            choices = ('adaptive', 'independent', 'upstream', 'self') if key == 'review_policy' else ('shared', 'serial')
            if value not in choices:
                raise TeamRouteError('team_settings', '验收或工作区策略无效。')
        elif key == 'allowed_routes':
            value = _string_list(value, '允许路线')
            for item in value:
                _split_route(item, route_parts)
        elif key == 'coordinator':
            if not isinstance(value, dict) or set(value) - {'provider', 'model', 'route_id', 'effort'}:
                raise TeamRouteError('team_settings', '负责人路线格式无效。')
            effort = value.get('effort', '')
            if not isinstance(effort, str) or effort not in EFFORTS:
                raise TeamRouteError('team_settings', '负责人思考强度无效。')
            if value.get('route_id', '') == '' and 'provider' not in value and 'model' not in value:
                value = {'effort': effort} if effort else {}
            else:
                # Store the same canonical strings as the route key. Older
                # records could keep whitespace from a pasted exact model ID.
                key_id = value.get('route_id') or route_id(value.get('provider'), value.get('model'))
                provider, model = _split_route(key_id, route_parts)
                if any(value.get(k) and _text(value[k], k) != item
                       for k, item in (('provider', provider), ('model', model))):
                    raise TeamRouteError('team_settings', '负责人路线与模型不一致。')
                identity = route_id(provider, model)
                value = {'provider': provider, 'model': model, 'route_id': identity, 'effort': effort}
        elif key == 'role_bindings':
            if not isinstance(value, dict) or set(value) - set(ROLES):
                raise TeamRouteError('team_settings', '角色绑定仅支持秘书、前端、后端和审查。')
            bindings = {}
            for role, binding in value.items():
                if binding is None:
                    continue
                if not isinstance(binding, dict) or set(binding) - {'route_id', 'effort'}:
                    raise TeamRouteError('team_settings', '角色配置可指定路线和思考强度。')
                binding = dict(binding)
                if binding.get('route_id', '') != '':
                    _split_route(binding['route_id'], route_parts)
                else:
                    binding.pop('route_id', None)
                effort = binding.get('effort', '')
                if not isinstance(effort, str) or effort not in EFFORTS:
                    raise TeamRouteError('team_settings', '角色思考强度无效。')
                if binding:
                    bindings[role] = binding
            value = bindings
        elif key == 'route_profiles':
            if not isinstance(value, dict) or len(value) > 10000:
                raise TeamRouteError('team_settings', '路线配置须为对象。')
            profiles = {}
            for identity, profile in value.items():
                _split_route(identity, route_parts)
                profiles[identity] = _profile(profile)
            value = profiles
        elif key in ('pause_on_unknown_cost', 'use_role_scores'):
            if type(value) is not bool:
                raise TeamRouteError('team_settings', '未知费用暂停和岗位评分选项须为布尔值。')
        elif key == 'cash_currency':
            value = _currency(value)
        else:
            value = _number(value, key, integer=key == 'max_steps', zero=key == 'max_cash')
        # Each mutable field above has been rebuilt from validated primitives.
        result[key] = value
    if 'allowed_routes' in result and 'role_bindings' in result:
        _validate_role_bindings(result)
    return result


def _validate_role_bindings(settings):
    for binding in settings.get('role_bindings', {}).values():
        if binding and binding.get('route_id') and binding['route_id'] not in settings.get('allowed_routes', []):
            raise TeamRouteError('team_route_not_allowed', '角色绑定路线须在本配置的允许路线列表中。')


def _public_url(value):
    """Do not expose URL credentials, query tokens, or fragments in the UI."""
    if not isinstance(value, str) or not value:
        return ''
    try:
        parts = urlsplit(value)
        host = parts.hostname or ''
        if ':' in host:
            host = '[' + host + ']'
        port = ':' + str(parts.port) if parts.port else ''
        return urlunsplit((parts.scheme, host + port, parts.path, '', ''))
    except ValueError:
        return ''


class TeamRoutes:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir).resolve()
        self.path = self.data_dir / 'team_settings.json'
        self.observation_path = self.data_dir / 'team_route_observations.json'

    @contextmanager
    def _locked(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with _LOCK, (self.data_dir / 'team_routes.lock').open('a+b') as stream:
            if stream.seek(0, os.SEEK_END) == 0:
                stream.write(b'\0')
                stream.flush()
            stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                stream.seek(0)
                if os.name == 'nt':
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    @staticmethod
    def _read(path, default):
        if not path.exists():
            return copy.deepcopy(default)
        try:
            result = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(result, dict) or result.get('schema_version') != 1:
                raise ValueError()
            return result
        except (OSError, ValueError, TypeError):
            raise TeamRouteError('team_settings_corrupt', '项目组配置无法读取，原文件未修改。') from None

    @staticmethod
    def _write(path, value):
        temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        try:
            with temporary.open('x', encoding='utf-8', newline='\n') as stream:
                stream.write(_json(value))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def _document(self):
        doc = self._read(self.path, {'schema_version': 1, 'revision': 0, 'global': {}, 'projects': {}})
        if type(doc.get('revision')) is not int or doc['revision'] < 0 or not isinstance(doc.get('projects'), dict):
            raise TeamRouteError('team_settings_corrupt', '项目组配置版本无效，原文件未修改。')
        route_parts = {}
        doc['global'] = _normalize(doc.get('global'), route_parts=route_parts)
        for identity, settings in doc['projects'].items():
            _text(identity, '项目', empty=False, maximum=300)
            doc['projects'][identity] = _normalize(settings, route_parts=route_parts)
        return doc

    @staticmethod
    def _effective(doc, project_id):
        global_values = {**copy.deepcopy(DEFAULTS), **copy.deepcopy(doc['global'])}
        override = copy.deepcopy(doc['projects'].get(project_id, {})) if project_id else {}
        result = {**global_values, **override}
        if 'route_profiles' in override:
            profiles = global_values['route_profiles'].copy()
            for identity, profile in override['route_profiles'].items():
                base = profiles.get(identity, {})
                # A project-only effort or prompt preference must not shadow a global price,
                # disabled state or other route settings. Keep legacy overrides intact.
                if profile and set(profile) <= {'prompt_style', 'effort'}:
                    profile = {**base, **profile}
                elif 'prompt_style' in base:
                    profile = {'prompt_style': base['prompt_style'], **profile}
                profiles[identity] = profile
            result['route_profiles'] = profiles
        if project_id:
            result['route_profile_overrides'] = {
                key: sorted(profile) for key, profile in override.get('route_profiles', {}).items()}
        result.setdefault('role_bindings', {})
        _validate_role_bindings(result)
        result.update(revision=doc['revision'], project_id=project_id or None,
                      overrides=sorted(override), inherited=sorted(set(DEFAULTS) - set(override)) if project_id else [])
        return result

    def settings(self, project_id=None):
        if project_id is not None:
            project_id = _text(project_id, '项目', empty=False, maximum=300)
        return self._effective(self._document(), project_id)

    def save_settings(self, values, project_id=None):
        if not isinstance(values, dict):
            raise TeamRouteError('team_settings', '项目组设置须为对象。')
        if project_id is not None:
            project_id = _text(project_id, '项目', empty=False, maximum=300)
        expected = values.get('expected_revision', values.get('revision'))
        if type(expected) is not int or expected < 0:
            raise TeamRouteError('team_settings_revision', '保存须携带读取时的 revision。')
        inherit = values.get('inherit', [])
        if not isinstance(inherit, list) or any(k not in DEFAULTS for k in inherit):
            raise TeamRouteError('team_settings', '恢复继承的字段无效。')
        changes = _normalize({k: v for k, v in values.items() if k not in _METADATA})
        with self._locked():
            doc = self._document()
            if expected != doc['revision']:
                raise TeamRouteError('team_settings_conflict', '项目组设置已被其他操作修改，请重新读取后保存。')
            target = doc['projects'].setdefault(project_id, {}) if project_id else doc['global']
            target.update(changes)
            if not project_id:
                for key in ('pause_on_unknown_cost', 'use_role_scores'):
                    if target.get(key) is DEFAULTS[key]:
                        del target[key]
            for key in inherit:
                target.pop(key, None)
            self._effective(doc, None)
            for identity in doc['projects']:
                self._effective(doc, identity)
            doc['revision'] += 1
            self._write(self.path, doc)
            return self._effective(doc, project_id)

    def _observations(self):
        doc = self._read(self.observation_path, {'schema_version': 1, 'revision': 0, 'observations': []})
        if not isinstance(doc.get('observations'), list):
            raise TeamRouteError('team_settings_corrupt', '路线观察记录格式无效，原文件未修改。')
        return doc

    def record_observation(self, route, capability, outcome, evidence=None, run_id='', config_fingerprint='', *, fingerprint=None):
        """Record a host-observed result, not a proactive benchmark or availability ban."""
        _split_route(route)
        capability = _text(capability, '能力', empty=False, maximum=100)
        if outcome not in ('success', 'failure', 'unknown', 'cancelled'):
            raise TeamRouteError('team_observation', '观察结果须为 success、failure、unknown 或 cancelled。')
        run_id = _text(run_id, '运行标识', maximum=300)
        config_fingerprint = fingerprint if fingerprint is not None else config_fingerprint
        config_fingerprint = _text(config_fingerprint, '配置指纹', maximum=200)
        if evidence is None:
            evidence = {}
        if isinstance(evidence, str):
            evidence = {'summary': evidence}
        if not isinstance(evidence, dict) or set(evidence) - {'summary', 'artifact', 'receipt_id', 'message_id', 'error_type', 'duration_ms', 'cash_amount', 'currency', 'failure_kind'}:
            raise TeamRouteError('team_observation', '观察证据仅接收公开摘要与产物/回执引用，不接收原始请求。')
        safe = {}
        for key, value in evidence.items():
            if key in ('duration_ms', 'cash_amount'):
                safe[key] = _number(value, '观察数值', zero=True)
            elif key == 'currency':
                safe[key] = _currency(value)
            else:
                safe[key] = _text(value, '证据')
        entry = {'id': uuid.uuid4().hex, 'route_id': route, 'capability': capability, 'outcome': outcome,
                 'evidence': safe, 'run_id': run_id, 'config_fingerprint': config_fingerprint, 'observed_at': _now()}
        with self._locked():
            doc = self._observations()
            doc['observations'].append(entry)
            doc['revision'] = int(doc.get('revision', 0)) + 1
            self._write(self.observation_path, doc)
        return copy.deepcopy(entry)

    @staticmethod
    def _source(item):
        endpoint = _public_url(item.get('base_url'))
        host = urlsplit(endpoint).hostname or ''
        native = _native_cli(item)
        if host in _OFFICIAL_HOSTS:
            origin, operator = 'official', _OFFICIAL_HOSTS[host]
        elif host in ('localhost', '127.0.0.1', '::1'):
            origin, operator = 'local', ''
        elif native:
            origin, operator = 'official', str(item.get('vendor') or '')
        else:
            origin, operator = 'unknown', str(item.get('vendor') or '')
        return {'service_origin': origin, 'operator': operator, 'upstream': '', 'endpoint': endpoint,
                'source_evidence': 'native_cli_registration' if native else 'configured_endpoint' if origin != 'unknown' else 'unknown',
                'access_channel': 'native_login' if native else 'api', 'network_proxy': ''}

    def _effort_source(self, item, cli_defaults=None, *, login_models=None):
        """Only local saved options and already cached CLI declarations, never list_models()."""
        executor = reasoning_effort.executor(item)
        if executor not in ('agy', 'codex', 'claude', 'kimi', 'qoder'):
            return '', []
        import cli_registry
        adapter = cli_registry.module(item)
        if executor == 'agy':
            # The picker can hold folded family rows while old presets use exact IDs.
            if login_models is not None:
                return '', login_models
            return '', item.get('models') or adapter.cached_models()
        # Several API relays can share a single CLI's saved settings.
        if cli_defaults is None:
            cli_defaults = {}
        if executor not in cli_defaults:
            cli_defaults[executor] = adapter.load_options(self.data_dir).get('effort', '')
        default = cli_defaults[executor]
        if default == 'off':
            default = 'none'
        models = []
        if login_models is not None:
            models = login_models
        elif executor == 'qoder' or (executor in ('codex', 'claude')
                                   and (item.get('auth') or {}).get('mode') == 'cli' and not item.get('base_url')):
            # The curated picker can omit an exact model still used by a saved route.
            models = [*adapter.cached_models(), *(item.get('models') or [])]
        return default if default in reasoning_effort.LEVELS else '', models

    @staticmethod
    def _login_catalog(item, models, listed, exact):
        """Supplement the curated picker with this CLI's local declarations."""
        import cli_registry
        import providers
        extra = []
        for raw in cli_registry.module(item).cached_models():
            if not isinstance(raw, dict) or not isinstance(raw.get('id'), str) or raw['id'] in listed:
                continue
            if exact and item['protocol'] != 'cli_agy' and raw.get('id') != exact[1]:
                continue
            try:
                row = providers.model_metadata(raw)
            except ValueError:
                continue
            if row['selectable']:
                extra.append(row)
        for row in reasoning_effort.fold_model_variants(item, extra):
            models.setdefault(row['id'], row)
        # Preserve the unfiltered ID declarations for exact launch lookups,
        # including the effort variants of a folded Antigravity family.
        return list(models.values())

    def _route(self, item, model, settings, observations, *, effort_catalog=None, effort_source=None, listed=None):
        import providers
        model = {'id': model} if isinstance(model, str) else model
        identity = route_id(item['id'], model['id'])
        profile = settings['route_profiles'].get(identity, {})
        coordinator = settings['coordinator']
        protocol = str(item.get('protocol') or '')
        source = self._source(item)
        for field in ('service_origin', 'operator', 'upstream', 'network_proxy'):
            if field in profile:
                source[field] = profile[field]
        if any(k in profile for k in ('service_origin', 'operator', 'upstream')):
            source['source_evidence'] = 'user_declared'
        # Coordinator overrides belong to that turn only, even when a member
        # uses the very same provider and model.
        effort = profile.get('effort', '')
        if effort_catalog is None:
            effort_catalog = reasoning_effort.load_catalog(self.data_dir)
        default, models = effort_source or self._effort_source(item)
        if reasoning_effort.executor(item) in ('anthropic', 'responses', 'chat_completions', 'dsh'):
            # source_default resolves a copy. Passing the entire model directory
            # for each row would copy every sibling model once per model.
            override = (item.get('model_overrides') or {}).get(model['id'], {})
            default = reasoning_effort.source_default({'options': item.get('options') or {},
                'model_overrides': {model['id']: override}}, model['id'])
        elif not default and protocol in ('cli_codex', 'cli_claude', 'cli_qoder'):
            default = next((r['default_reasoning_effort'] for r in models if isinstance(r, dict)
                            and r.get('id') == model['id'] and r.get('default_reasoning_effort')), '')
        elif protocol == 'cli_agy' and reasoning_effort.agy_model_family(model['id']) != model['id']:
            if not reasoning_effort.agy_selection(item, model['id'], models)[0]:
                import cli_agy
                models = cli_agy.cached_models()
        capability = reasoning_effort.capability(item, model['id'], catalog=effort_catalog, default=default, models=models)
        # Only a digest leaves this boundary: headers/options can contain data
        # that must not be copied into a public route or project task package.
        binding = {k: item.get(k) for k in ('id', 'protocol', 'base_url', 'api_source_id', 'auth', 'options', 'model_overrides', 'context_window_tokens')}
        fingerprint = hashlib.sha256(_json({'binding': binding, 'model': model['id'], 'effort': effort,
                                            'harness_version': item.get('version'), 'profile': profile,
                                             'role_bindings': settings.get('role_bindings', {})}).encode()).hexdigest()
        recorded = []
        for observation in observations:
            if observation.get('route_id') == identity:
                recorded.append({**copy.deepcopy(observation), 'stale': observation.get('config_fingerprint') != fingerprint})
        allowed = settings['allowed_routes'] or ([coordinator['route_id']] if coordinator.get('route_id') else [])
        configured = item.get('configured') is True
        enabled = profile.get('enabled', True)
        subscription = (item.get('auth') or {}).get('mode') in ('cli', 'kimi_cli') or bool(
            item.get('builtin') and protocol.startswith('cli_') and not item.get('base_url'))
        declared = model.get('capabilities')
        declared = [c for c in declared if isinstance(c, str)] if isinstance(declared, list) else []
        warnings = []
        if not recorded:
            warnings.append('尚无实际能力观察；仍可选择和执行。')
        elif any(o['outcome'] == 'failure' and not o['stale'] for o in recorded):
            warnings.append('存在实际失败记录，可查看原因或选择其他路线；未自动禁用。')
        if not configured:
            warnings.append('来源当前未完成可调用配置。')
        notice = ''
        if item.get('picker_unavailable'):
            notice = '来源当前不可用'
        elif model['id'] in (item.get('picker_unavailable_models') or ()):
            notice = '型号当前不可用'
        elif (item.get('picker_filtered') and item.get('models_loaded') is not False
              and listed is not None and model['id'] not in listed):
            notice = _UNLISTED
        if notice:
            warnings.append(notice)
        caps_source = str(model.get('capability_source') or 'unknown')
        return {'route_id': identity, 'provider': item['id'], 'model': model['id'],
                'label': profile.get('label') or str(model.get('label') or model['id']) + ' · ' + str(item.get('label') or item['id']),
                'provider_label': str(item.get('label') or item['id']),
                'harness': _HARNESS.get(protocol, 'MW'), 'harness_version': str(item.get('version') or ''),
                'source_kind': providers.source_kind(item), 'protocol': protocol, **source,
                'account_pool': profile.get('account_pool') or str(item.get('api_source_id') or item['id']),
                'billing_kind': 'subscription' if subscription else 'unknown' if source['service_origin'] == 'local' else 'metered',
                'credential_ref': str(item.get('api_source_id') or item['id']),
                'effort': effort, 'effort_capability': capability, 'effective_effort': None,
                'capabilities': declared, 'capability_source': caps_source,
                'prompt_style': profile.get('prompt_style', 'auto'),
                'observations': recorded, 'available': configured and enabled, 'configured': configured,
                'allowed': identity in allowed, 'enabled': enabled, 'warnings': warnings, 'catalog_notice': notice,
                'preferred_for': list(profile.get('preferred_for', [])), 'price': copy.deepcopy(profile.get('price')),
                'selection_strategy': settings['strategy'],
                'cash_cost': None, 'cost_state': 'estimated' if profile.get('price') else 'unknown',
                'config_fingerprint': fingerprint}

    def catalog(self, project_id=None, *, settings=None, only_route_id=None):
        """Use live source availability with an optional frozen policy snapshot.

        A launch check can ask for an exact ID, including one entered manually.
        It still checks the registered source and policy, but needs no rankings.
        """
        import providers
        exact = _split_route(only_route_id) if only_route_id is not None else None
        if settings is None:
            settings = self.settings(project_id)
        elif not isinstance(settings, dict):
            raise TeamRouteError('team_settings', '项目组设置须为对象。')
        else:
            settings = {**copy.deepcopy(DEFAULTS),
                        **_normalize({key: value for key, value in settings.items() if key in DEFAULTS})}
        # These indexes live for one request only. A subsequent dispatch always
        # sees the latest effective settings, local capabilities and observations.
        extra_models = {}
        if not exact:
            identities = [*settings['allowed_routes'], *settings['route_profiles']]
            if settings['coordinator'].get('route_id'):
                identities.append(settings['coordinator']['route_id'])
            for identity in dict.fromkeys(identities):
                provider, model = _split_route(identity)
                extra_models.setdefault(provider, []).append(model)
        settings = {**settings, 'allowed_routes': set(settings['allowed_routes'])}
        observations = {}
        for observation in self._observations()['observations']:
            identity = observation.get('route_id')
            if not exact or identity == only_route_id:
                observations.setdefault(identity, []).append(observation)
        effort_catalog = reasoning_effort.load_catalog(self.data_dir)
        scores, cli_defaults = {}, {}
        if not exact:
            from team_scores import read_score_history
            for group in read_score_history(self.data_dir, project_id)['roles']:
                for score in group['routes']:
                    scores.setdefault(score['route_id'], {})[str(group['role'])] = score
        result = []
        for item in providers.providers():
            if not isinstance(item, dict) or not item.get('id'):
                continue
            if exact and item['id'] != exact[0]:
                continue
            models = {}
            for model in item.get('models') or []:
                row = {'id': model} if isinstance(model, str) else model
                if isinstance(row, dict) and isinstance(row.get('id'), str) and row['id'] and '*' not in row['id']:
                    models[row['id']] = row
            listed = set(models)
            if item.get('protocol') == 'cli_agy':
                for row in models.values():
                    listed.update((row.get('effort_variants') or {}).values())
            login_models = self._login_catalog(item, models, listed, exact) if _native_cli(item) else None
            if exact:
                models = {exact[1]: models.get(exact[1], {'id': exact[1]})}
            else:
                if item.get('model') and '*' not in item['model']:
                    models.setdefault(item['model'], {'id': item['model']})
                for model in extra_models.get(item['id'], ()):
                    models.setdefault(model, {'id': model})
            if not models:
                continue
            effort_source = self._effort_source(item, cli_defaults, login_models=login_models)
            for model in models.values():
                identity = route_id(item['id'], model['id'])
                row = self._route(item, model, settings, observations.get(identity, ()), effort_catalog=effort_catalog,
                                  effort_source=effort_source, listed=listed)
                row['role_scores'] = scores.get(identity, {})
                row['use_role_scores'] = settings['use_role_scores']
                result.append(row)
        return result

    def resolve(self, selection=None, project_id=None, task=None, *, provider=None, model=None):
        requested = None
        if isinstance(selection, dict):
            requested = selection.get('effort')
            provider, model = selection.get('provider'), selection.get('model')
            if 'effort' in selection and (not isinstance(requested, str) or requested not in EFFORTS):
                raise TeamRouteError('team_settings', '思考强度无效。')
            if selection.get('route_id', '') == '' and requested is not None and not provider and not model:
                selection = None
            else:
                selection = selection.get('route_id') or route_id(provider, model)
        elif selection is None and provider is not None:
            selection = route_id(provider, model)
        if selection is None:
            candidates = self.recommend(task or {}, self.catalog(project_id))
            if not candidates:
                raise TeamRouteError('team_route_unavailable', '当前项目没有已允许且完成配置的路线。')
            route = candidates[0]
            if requested:
                route = next((r for r in candidates if catalog_priority(r) == catalog_priority(route)
                              and resolve_effort(requested, r['effort_capability'], task, r['selection_strategy'])), route)
        else:
            _split_route(selection)
            route = next((r for r in self.catalog(project_id) if r['route_id'] == selection), None)
            if route is None:
                raise TeamRouteError('team_route_missing', '找不到该路线；请登记来源并选择精确模型。')
            if not route['allowed']:
                raise TeamRouteError('team_route_not_allowed', '该路线未列入本项目允许集合。')
            if not route['available']:
                raise TeamRouteError('team_route_unavailable', '该路线尚未配置或已被手动停用。')
        effort = route['effort'] if requested is None else requested
        actual = resolve_effort(effort, route['effort_capability'], task, route['selection_strategy'])
        if effort and not actual:
            route['warnings'].append('所选模型没有匹配的思考强度，本次使用来源默认。')
        return route_with_effort(route, actual) if requested is not None or effort != actual else route

    @staticmethod
    def recommend(task, routes, *, include_explicit=False):
        """Advisory ranking. Unknown capability/price is never zero-cost or a ban."""
        if not include_explicit:
            routes = [row for row in routes if automatic_member(row)]
        task = task if isinstance(task, dict) else {'description': str(task or '')}
        words = ' '.join(str(task.get(key) or '') for key in ('type', 'kind', 'title', 'description', 'goal')).lower()
        preferred = task.get('preferred_routes') or []
        if task.get('preferred_route'):
            preferred = [task['preferred_route'], *preferred]
        requested = task.get('required_capabilities') or []
        def reviewed_tasks(economy):
            return economy.get('reviewed_tasks', economy.get('reviewed')) or 0

        results = []
        for original in routes:
            if not original.get('allowed') or not original.get('available'):
                continue
            route = copy.deepcopy(original)
            score, reasons = 0, []
            if route.get('catalog_notice'):
                reasons.append(route['catalog_notice'] + '，自动选择时排在常用目录候选之后')
            if route['route_id'] in preferred:
                score += 20
                reasons.append('符合本任务指定路线偏好')
            for preference in route.get('preferred_for') or []:
                if preference.lower() in words:
                    score += 5
                    reasons.append('匹配已设置的任务偏好：' + preference)
            observations = [r for r in route.get('observations', []) if not r.get('stale')]
            relevant = [r for r in observations if not requested or r.get('capability') in requested]
            strategy = task.get('strategy') or route.get('selection_strategy', 'balanced')
            # Consider the most recent observation per capability, so old
            # failures cannot permanently penalize a route after recovery.
            latest = {r['capability']: r for r in relevant
                      if (r.get('evidence') or {}).get('failure_kind') != 'infra'}
            for entry in latest.values():
                # In a quality comparison, only the requested capabilities (or
                # basic execution) are relevant. A single image turn must not
                # count as multiple independent quality judgements.
                if strategy=='quality' and not requested and entry['capability']!='agent_execution':
                    continue
                if entry['outcome'] == 'success':
                    score += 2
                elif entry['outcome'] == 'failure':
                    score -= 2
            if relevant:
                reasons.append('参考当前配置的实际观察；失败只影响排序')
            role = normalize_role(task.get('role', ''))
            history = route.get('role_scores', {}).get(str(role if role in ROLES else None))
            if history and history['samples']:
                counts = f"{history['samples']} 次尝试"
                if history.get('task_samples') is not None:
                    counts += f"，{history['task_samples']} 个独立任务，交付 {history['delivery_rate']:.0%}"
                reasons.append(f"{ROLES.get(role, '未分配角色')}历史：{counts}，首次通过 {history['first_pass_rate']:.0%}")
                if not route.get('use_role_scores', True):
                    reasons.append('已关闭岗位历史加权')
                elif history['low_sample']:
                    reasons.append('独立任务不足 3 个，未加权')
                else:
                    adjustment = (14 if strategy=='quality' else 10) * (history['score'] - 0.5)
                    score += adjustment
                    reasons.append(f"岗位历史对本次排序贡献 {adjustment:+.2f} 分")
            evidence = [r.get('evidence') or {} for r in relevant if r.get('outcome') == 'success']
            if strategy == 'quality':
                reasons.append('质量优先，按同岗位验收和返工记录判断。调用成功只证明可执行。')
            elif strategy == 'subscription' and route.get('billing_kind') == 'metered':
                score += 2
                reasons.append('节约订阅额度：优先不占订阅池的已允许路线，现金费用另计')
            elif strategy == 'time':
                durations = [r['duration_ms'] for r in evidence if type(r.get('duration_ms')) in (int, float)]
                if durations:
                    score += 1 / (1 + durations[-1] / 1000)
                    reasons.append('时间偏好：参考本配置最近成功观察的耗时，未作保证')
            elif strategy == 'cash':
                currency = task.get('cash_currency')
                amounts = [r['cash_amount'] for r in evidence if type(r.get('cash_amount')) in (int, float)
                           and currency and r.get('currency') == currency]
                if amounts:
                    score += 1 / (1 + amounts[-1])
                    reasons.append('现金偏好：参考同币种实际支出，未知费用不按零计算')
            economy = route.get('economy') or {}
            if economy.get('blocked'):
                reasons.append('现有预算、预留或余额无法覆盖派发，等待核对')
            count = economy.get('reviewed') or 0
            if count:
                reasons.append(f"同类评审 {count} 次，通过率 {economy['success_rate']:.0%}")
            if economy.get('review_coverage') is not None:
                reasons.append(f"同类评价覆盖 {economy['review_coverage']:.0%}，"
                               f"{reviewed_tasks(economy)} 个独立任务，未评失败或中断 {economy['unreviewed_failures']} 次，"
                               f"费用不全 {economy['unpriced']} 次")
            scores=economy.get('quality_samples') or 0
            if scores:
                reasons.append(f'同类质量评分 {scores} 次' + ('，不足 3 次，未加权' if scores<3 else ''))
            if reviewed_tasks(economy) >= 3:
                score += 6 * (economy['success_rate'] - .5)
                if scores>=3 and economy.get('quality') is not None:
                    score += (6 if strategy=='quality' else 3)*(economy['quality']/100-.5)
                if economy.get('seconds') is not None and strategy=='time':
                    score += 3/(1+economy['seconds']/60)
                cash_choice=(economy.get('expected_cash') is not None and economy.get('cash_unit')
                              and any(r.get('allowed') and r.get('available') and
                                      (r.get('economy') or {}).get('cash_unit')==economy['cash_unit'] and
                                      r['economy'].get('expected_cash') is not None and
                                      r['economy']['expected_cash']!=economy['expected_cash'] and
                                      reviewed_tasks(r['economy'])>=3 and not r['economy'].get('blocked')
                                      for r in routes))
                field='expected_cash' if cash_choice else 'expected'
                denomination='cash_unit' if cash_choice else 'unit'
                cost = economy.get(field)
                comparable = [r['economy'][field] for r in routes if r.get('allowed') and r.get('available')
                              and (r.get('economy') or {}).get(denomination)==economy.get(denomination)
                              and (r.get('economy') or {}).get(field) is not None
                              and reviewed_tasks(r['economy'])>=3 and not r['economy'].get('blocked')]
                if cost is not None and comparable and max(comparable)>min(comparable):
                    relative = (max(comparable)-cost)/(max(comparable)-min(comparable))
                    score += (5 if strategy=='cash' else 2 if strategy=='balanced' else .5)*relative
                    reasons.append(("折合现金" if cash_choice else "同单位")+f"预计完成成本 {cost:.6g} {economy[denomination]}，按已评运行及已知返工估算")
            if not reasons:
                reasons.append('已允许且配置可用；能力未知保持可用')
            if route.get('cost_state') == 'unknown':
                reasons.append('费用未知，未按免费路线计分')
            route.update(recommendation_score=score, recommendation_reasons=reasons)
            results.append(route)
        return sorted(results, key=lambda r: (bool((r.get('economy') or {}).get('blocked')),
                                              catalog_priority(r), -r['recommendation_score']))


def recommend(task, routes):
    return TeamRoutes.recommend(task, routes)
