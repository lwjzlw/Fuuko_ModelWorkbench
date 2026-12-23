"""Named team configurations and actual-send history, without runtime secrets.

Snapshots keep policy and route references. Provider availability and credentials
remain owned by the registered source directory and are resolved at use time.
"""
from __future__ import annotations

import copy
from pathlib import Path
import uuid

from team_routes import DEFAULTS, TeamRouteError, TeamRoutes, _json, _normalize, _now, _text


def _snapshot(settings, *, route_parts=None):
    if not isinstance(settings, dict):
        raise TeamRouteError('team_presets', '项目组配置须为对象。')
    # Only configuration fields survive; revision, workspace, message IDs, source
    # fingerprints and team_config belong to their original runtime context.
    values = {key: value for key, value in settings.items() if key in DEFAULTS}
    result = {**copy.deepcopy(DEFAULTS), **_normalize(values, route_parts=route_parts)}
    from team_routes import _validate_role_bindings
    _validate_role_bindings(result)
    return result


def _project(project_id):
    return None if project_id is None else _text(project_id, '项目', empty=False, maximum=300)


class TeamPresets:
    def __init__(self, data_dir, routes):
        self.data_dir = Path(data_dir).resolve()
        self.path = self.data_dir / 'team_presets.json'
        self.routes = routes
        # Reuse the settings store's process/thread lock and atomic replace; no
        # read or write of the registered source credential files is involved.
        self._storage = TeamRoutes(self.data_dir)

    def _write(self, doc):
        # On disk, keep ordinary snapshots readable by the preceding release.
        # Never trim project overrides, where explicit defaults mask other values.
        stored = dict(doc)
        for section in ('presets', 'history'):
            stored[section] = []
            for entry in doc[section]:
                settings = dict(entry['settings'])
                for key in ('pause_on_unknown_cost', 'use_role_scores'):
                    if settings[key] is DEFAULTS[key]:
                        del settings[key]
                stored[section].append({**entry, 'settings': settings})
        self._storage._write(self.path, stored)

    def _document(self):
        doc = self._storage._read(self.path, {
            'schema_version': 1, 'revision': 0, 'presets': [], 'history': []})
        try:
            if type(doc.get('revision')) is not int or doc['revision'] < 0:
                raise ValueError()
            # Snapshots often share the same long allowlist. Decode each exact
            # route once per read, but validate every snapshot and its own policy.
            route_parts = {}
            for collection in ('presets', 'history'):
                if not isinstance(doc.get(collection), list):
                    raise ValueError()
                seen = set()
                for entry in doc[collection]:
                    if not isinstance(entry, dict):
                        raise ValueError()
                    identity = _text(entry['id'], '配置标识', empty=False, maximum=100)
                    if identity in seen:
                        raise ValueError()
                    seen.add(identity)
                    _text(entry['name'], '配置名称', empty=False, maximum=200)
                    _text(entry['created_at'], '创建时间', empty=False)
                    if collection == 'presets':
                        _text(entry['updated_at'], '修改时间', empty=False)
                    else:
                        _project(entry['project_id'])
                    # Refuse malformed or foreign fields in persisted snapshots;
                    # never expose them as public configuration on later reads.
                    # Omitted opt-in controls in older snapshots use their original behavior.
                    fields = set(entry['settings'])
                    if not (set(DEFAULTS) - {'role_bindings', 'delivery_policy', 'use_role_scores', 'pause_on_unknown_cost'} <= fields <= set(DEFAULTS)):
                        raise ValueError()
                    entry['settings'] = _snapshot(entry['settings'], route_parts=route_parts)
            return doc
        except (KeyError, TypeError, ValueError):
            raise TeamRouteError('team_presets_corrupt', '项目组预设或历史无法读取，原文件未修改。') from None

    @staticmethod
    def _listing(doc, project_id):
        # The document is freshly parsed and normalized for this listing only.
        return {
            'revision': doc['revision'], 'presets': doc['presets'],
            'history': [entry for entry in doc['history']
                        if project_id is None or entry['project_id'] == project_id],
        }

    def listing(self, project_id=None):
        return self._listing(self._document(), _project(project_id))

    @staticmethod
    def _revision(doc, revision):
        if type(revision) is not int or revision < 0:
            raise TeamRouteError('team_presets_revision', '保存须携带读取时的 revision。')
        if revision != doc['revision']:
            raise TeamRouteError('team_presets_conflict', '项目组预设或历史已更新，请重新读取后保存。')

    def save(self, name, settings, revision, id=None):
        name = _text(name, '配置名称', empty=False, maximum=200)
        snapshot = _snapshot(settings)
        if id is not None:
            id = _text(id, '配置标识', empty=False, maximum=100)
        with self._storage._locked():
            doc = self._document()
            self._revision(doc, revision)
            entry = next((item for item in doc['presets'] if item['id'] == id), None)
            if id is not None and entry is None:
                raise TeamRouteError('team_presets_missing', '该项目组预设不存在，请重新选择。')
            now = _now()
            if entry is None:
                entry = {'id': uuid.uuid4().hex, 'created_at': now}
                doc['presets'].append(entry)
            entry.update(name=name, settings=snapshot, updated_at=now)
            doc['revision'] += 1
            self._write(doc)
            return copy.deepcopy({'revision': doc['revision'], 'preset': entry})

    def remove(self, id, revision):
        id = _text(id, '配置标识', empty=False, maximum=100)
        with self._storage._locked():
            doc = self._document()
            self._revision(doc, revision)
            if not any(entry['id'] == id for entry in doc['presets']):
                raise TeamRouteError('team_presets_missing', '该项目组预设不存在，请重新选择。')
            doc['presets'] = [entry for entry in doc['presets'] if entry['id'] != id]
            doc['revision'] += 1
            self._write(doc)
            return {'revision': doc['revision'], 'removed': id}

    def resolve(self, selection, project_id=None):
        project_id = _project(project_id)
        if not isinstance(selection, dict) or selection.get('mode') not in ('auto', 'chat', 'preset', 'history'):
            raise TeamRouteError('team_presets_selection', '请选择自动配置、本聊天配置、命名预设或历史配置。')
        mode = selection['mode']
        if mode == 'chat':
            supplied = selection.get('settings')
            if (set(selection) - {'mode', 'name', 'settings'} or not isinstance(supplied, dict)
                    or not supplied or set(supplied) - set(DEFAULTS)):
                raise TeamRouteError('team_presets_selection', '本聊天配置须提供有效的项目组设置。')
            settings = _snapshot(supplied)
            settings['team_config'] = {'mode': 'chat', 'name': '本聊天配置', 'settings': copy.deepcopy(settings)}
            return settings
        if mode == 'auto':
            settings = copy.deepcopy(self.routes.settings(project_id))
            settings['team_config'] = {'mode': 'auto'}
            return settings
        identity = _text(selection.get('id'), '配置标识', empty=False, maximum=100)
        doc = self._document()
        entries = doc['presets'] if mode == 'preset' else doc['history']
        entry = next((item for item in entries if item['id'] == identity and
                      (mode == 'preset' or project_id is None or item['project_id'] == project_id)), None)
        if entry is None:
            raise TeamRouteError('team_presets_missing', '该项目组配置不存在或不属于当前项目，请重新选择。')
        settings = copy.deepcopy(entry['settings'])
        settings['team_config'] = {'mode': mode, 'id': identity, 'name': entry['name']}
        return settings

    def record_history(self, settings, coordinator, project_id=None):
        project_id = _project(project_id)
        snapshot = _snapshot(settings)
        if not isinstance(coordinator, dict):
            raise TeamRouteError('team_presets', '实际负责人路线须为对象。')
        actual = {key: value for key, value in coordinator.items()
                  if key in ('route_id', 'provider', 'model', 'effort')}
        snapshot['coordinator'] = _normalize({'coordinator': actual})['coordinator']
        if not snapshot['coordinator'].get('route_id'):
            raise TeamRouteError('team_presets', '历史配置须记录实际负责人路线。')
        metadata = settings.get('team_config')
        name = metadata.get('name') if isinstance(metadata, dict) else None
        name = _text(name or '自动配置', '配置名称', empty=False, maximum=200)
        # Canonical normalized settings include the actual route and requested
        # effort. Project identity prevents one project's use hiding another's.
        key = _json(snapshot)
        with self._storage._locked():
            doc = self._document()
            entry = next((item for item in doc['history'] if item['project_id'] == project_id
                          and _json(item['settings']) == key), None)
            if entry is None:
                entry = {'id': uuid.uuid4().hex}
            else:
                doc['history'].remove(entry)
            entry.update(name=name, settings=snapshot, created_at=_now(), project_id=project_id)
            doc['history'].insert(0, entry)
            doc['revision'] += 1
            self._write(doc)
            return copy.deepcopy(entry)
