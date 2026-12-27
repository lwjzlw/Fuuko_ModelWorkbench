"""Workbench integration for persistent, cross-route project teams."""
from __future__ import annotations
import copy
import hashlib
import json
import os
from pathlib import Path
import threading
import time
import uuid

ASSIST_CHOICE = {'mode': 'assist'}


class TeamRuntimeMixin:
    def init_project_teams(self):
        from project_team import ProjectTeam
        from team_routes import TeamRoutes
        from team_budget import TeamBudget
        from team_presets import TeamPresets
        self.team_routes = TeamRoutes(self.data_dir)
        self.team_presets = TeamPresets(self.data_dir, self.team_routes)
        self.team_budget = TeamBudget(self.data_dir)
        self._team_budget_watchers = set()
        self.teams = ProjectTeam(self.data_dir, self.store, start_task=self._start_team_task,
            stop_task=lambda handle: self.cancel(handle['run_id'], defer_stop=True) if handle.get('run_id') in self.runs else None,
            inspect_run=self._inspect_team_run, route_catalog=self._team_route_catalog,
            verify_evidence=self._team_evidence, verify_artifacts=self._team_artifacts,
            select_route=self._economic_routes)
        from team_collection import collect_member_delivery
        self.teams.collect_delivery = collect_member_delivery
        self.teams.dispatch_guard = self._team_dispatch_guard
        import team_director
        with self.teams._db(True) as db:
            team_director.initialize(db)
            db.execute('CREATE TABLE IF NOT EXISTS team_runtime_cursor (team_id TEXT PRIMARY KEY, event_id INTEGER NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS team_chat_selection (chat_id TEXT PRIMARY KEY, selection TEXT NOT NULL)')

    def _economic_routes(self, team, task, routes):
        from economy import task_type, account_project
        rows = [dict(r) for r in routes]
        for r in rows:
            r['effort'] = r.pop('_planned_effort',r.get('effort',''))
        self.economy.annotate(account_project(self.store,team['project_id']),task_type(task),rows)
        return self.team_routes.recommend(task,rows)

    def team_choice(self, chat_id):
        # One persisted choice makes assisted and managed chats mutually exclusive.
        # Only a managed selection can wake an old coordinator.
        with self.teams._db() as db:
            row = db.execute('SELECT selection FROM team_chat_selection WHERE chat_id=?', (chat_id,)).fetchone()
        if row is not None:
            choice = json.loads(row['selection'])
        else:
            # Existing teams predate the separate model-picker selection.
            team = self.teams.get_for_chat(chat_id)
            choice = copy.deepcopy(team['settings'].get('team_config', {'mode': 'auto'})) if team else None
        assist = choice == ASSIST_CHOICE
        return {'team_assist': assist, 'team_selection': None if assist else choice}

    def team_selection(self, chat_id):
        return self.team_choice(chat_id)['team_selection']

    def save_team_assist(self, chat_id, enabled):
        if type(enabled) is not bool:
            raise ValueError('项目组开关须为布尔值。')
        self._save_team_selection(chat_id, ASSIST_CHOICE if enabled else None)

    def _save_team_selection(self, chat_id, selection):
        with self.teams._db(True) as db:
            db.execute('INSERT OR REPLACE INTO team_chat_selection VALUES(?,?)',
                       (chat_id, json.dumps(selection, ensure_ascii=False)))

    def _team_effective_settings(self, team):
        bound = team['settings']
        if bound.get('team_config', {}).get('mode', 'auto') != 'auto':
            return copy.deepcopy(bound)
        settings = self.team_routes.settings(team['project_id'])
        for key in ('workspace', 'source_message_id', 'current_request', 'retry_sources',
                    'coordinator_source_fingerprint', 'coordinator_effort', 'team_config'):
            if key in bound:
                settings[key] = copy.deepcopy(bound[key])
        return settings

    def _resolve_team_selection(self, chat, selection):
        # Remote clients can refer to a saved chat choice without copying a
        # potentially large configuration. Never fall back to a different mode.
        if selection == {'mode': 'chat'}:
            selection = self.team_selection(chat['id'])
            if (not isinstance(selection, dict) or selection.get('mode') != 'chat'
                    or not isinstance(selection.get('settings'), dict)):
                raise ValueError('此聊天没有已保存的本聊天配置，请重新选择项目组配置。')
        return self.team_presets.resolve(selection, chat['project_id'])

    def prepare_team_request(self, body):
        """Resolve a virtual team choice before validating a real execution route."""
        import reasoning_effort
        from team_routes import catalog_priority, resolve_effort, route_id
        chat = self.store.chat_header(body.get('chat_id'))
        selection = body['team_config'] if 'team_config' in body else self.team_selection(chat['id']) or {'mode': 'auto'}
        settings = self._resolve_team_selection(chat, selection)
        coordinator = settings.get('coordinator') or {}
        fixed = coordinator.get('route_id')
        identity = fixed
        if not identity and body.get('provider') and body.get('model'):
            identity = route_id(body['provider'], body['model'])
        if not identity and chat.get('provider') and chat.get('model'):
            identity = route_id(chat['provider'], chat['model'])
        allowed = set(settings.get('allowed_routes') or ([identity] if identity else []))
        # A pinned owner or a one-model team requires no ranking unless the
        # prompt also needs the display names of other assigned models.
        single = fixed or allowed <= {identity}
        only = identity if single and not self._team_needs_other_labels(settings, identity) else None
        routes = self.team_routes.catalog(chat['project_id'], settings=settings, only_route_id=only)
        row = next((r for r in routes if r['route_id'] == identity), None)
        task = {'role': 'coordinator', 'goal': body.get('text', '')}
        if hasattr(self,'economy'):  # standalone catalog clients have no dispatch ledger
            from economy import account_project,task_type
            self.economy.annotate(account_project(self.store,chat['project_id']),task_type(task),routes)
        pool = [r for r in routes if r['route_id'] in allowed and r['available']]
        if not fixed:
            # A working hand-entered model can be absent from the regular picker.
            # Only an explicit negative health signal displaces that current choice.
            replace = identity not in allowed or (row is not None and not row['available'])
            if row is None and pool:
                replace = True  # e.g. a saved provider was removed from the directory
            if replace:
                candidates = self.team_routes.recommend(task, pool)
                if not candidates:
                    raise ValueError('自动配置没有可用的负责人模型，请在项目组设置中调整模型与来源。')
                row = candidates[0]
            elif row and catalog_priority(row) == 2:
                better = self.team_routes.recommend(task, [r for r in pool if catalog_priority(r) < 2])
                if better:
                    row = better[0]
        if row is None and not only and identity:
            # A directly entered exact model need not appear in cached catalogs.
            row = next(iter(self.team_routes.catalog(chat['project_id'], settings=settings, only_route_id=identity)), None)
        if row is None or not row['available']:
            raise ValueError('项目组负责人来源不可用或已停用，请在设置中调整配置。')
        # An explicit blank resets a single turn. Historical entries snapshot
        # that actual choice, while a preset's blank inherits its route profile.
        mode = settings.get('team_config', {}).get('mode')
        configured = coordinator.get('effort') or row.get('effort') or ''
        if mode == 'history' and 'effort' in coordinator:
            configured = coordinator['effort']
        requested = body.get('team_effort', configured)
        if not isinstance(requested, str) or (requested != 'auto' and not reasoning_effort.valid_value(requested)):
            raise ValueError('项目组负责人推理强度无效。')
        effort = requested
        # A saved level can disappear after the provider changes its catalog.
        # Keep the chosen model and report the fallback, but reject an invalid
        # explicit one-turn level on a fixed model before accepting the message.
        if requested == 'auto' or (requested and (not fixed or 'team_effort' not in body)):
            def resolve(candidate):
                cap = self.effort_capability(candidate['provider'], candidate['model'])
                return resolve_effort(requested, cap, task, settings.get('strategy', 'balanced')), cap
            effort, capability = resolve(row)
            # A route-specific profile belongs only to that exact model.
            # For an independent level, prefer an allowed model that can honour it.
            if not effort and not fixed and ('team_effort' in body or coordinator.get('effort')):
                # Filter by the local catalog first. Avoid querying each CLI's
                # model list when that route cannot offer the requested level.
                priority = catalog_priority(row)
                alternatives = [r for r in pool if r['route_id'] != row['route_id']
                                and catalog_priority(r) <= priority
                                and resolve_effort(requested, r.get('effort_capability'), task, settings.get('strategy', 'balanced'))]
                for candidate in self.team_routes.recommend(task, alternatives):
                    level, alternative_capability = resolve(candidate)
                    if level:
                        row, effort, capability = candidate, level, alternative_capability
                        break
            # Trusted, send-local values consumed by send() and bind_team_request.
            # In particular, a failed alternative must not replace the final model's capability.
            settings['_coordinator_capability'] = capability
            if not effort:
                reason = ('负责人模型没有适合自动选择的推理档位' if requested == 'auto' else
                          '负责人模型不支持思考强度「' + reasoning_effort.label(requested) + '」')
                settings['coordinator_effort_notice'] = reason + '，本轮使用来源默认。'
        resolved = {**body, 'provider': row['provider'], 'model': row['model']}
        # Preserve old clients' ordinary chat-level choice only when an
        # automatic selection truly keeps that model with no team override.
        if ('team_effort' in body or fixed or requested or mode != 'auto'
                or (row['provider'], row['model']) != (body.get('provider'), body.get('model'))):
            resolved['effort'] = effort
        settings['_team_prompt_bindings'] = self._team_prompt_bindings(settings, routes)
        return resolved, settings

    @staticmethod
    def _team_needs_other_labels(settings, identity):
        return any(b and b.get('route_id') and b['route_id'] != identity
                   for b in settings.get('role_bindings', {}).values())

    @staticmethod
    def _team_prompt_bindings(settings, catalog):
        import reasoning_effort
        bindings = settings.get('role_bindings', {})
        routes = {r['route_id']: r.get('label', r['route_id']) for r in catalog} if bindings else {}
        result = {}
        for role, binding in bindings.items():
            if not binding:
                continue
            identity = binding.get('route_id')
            label = routes.get(identity, identity) if identity else '自动选模'
            if 'effort' in binding:
                level = binding['effort']
                label += '（推理强度' + ('按任务调整' if level == 'auto' else reasoning_effort.label(level)) + '）'
            result[role] = label
        return result

    @staticmethod
    def _bind_team_prompt(request, settings):
        """Only public enums travel to the worker, never the whole route profile."""
        from team_routes import route_id
        identity = route_id(request['provider'], request['model'])
        profile = settings.get('route_profiles', {}).get(identity, {})
        request['team_delivery_policy'] = settings.get('delivery_policy', 'classic')
        request['team_prompt_style'] = profile.get('prompt_style', 'auto')

    def _team_acknowledged_inputs(self, run, request, items):
        """Record human steering once, after delivery. Never copy command approvals."""
        context = request.get('team_context') or {}
        if (not items or context.get('role') != 'coordinator' or context.get('task_id')
                or request.get('team_delivery_policy') not in ('wish', 'verified')):
            return
        from project_team import now
        from context_state import safe_text
        source = request.get('source_message_id')
        changed = False
        with self.teams._db(True) as db:
            team = self.teams._team(db, context['team_id'])
            if (not source or team['settings'].get('source_message_id') != source
                    or team['settings'].get('delivery_policy') not in ('wish', 'verified')
                    or team['coordinator'].get('run_id') != run['id']
                    or team['chat_id'] != run['chat_id'] or team['status'] in ('cancelled', 'cancelling')):
                return
            for item in items:
                if item.get('kind') == 'note':
                    reference = 'note-' + item['id']
                    body = '用户已送达的文字补充'
                    if item.get('attachments'):
                        body += '（另有附件，未转发文件内容，须由负责人核对）'
                    body += '\n' + safe_text(item['text'])
                elif item.get('kind') == 'answer':
                    reference = item.get('question_id')
                    question = next((t for t in run['tools'] if t.get('name') == 'ask_user'
                                     and t.get('call_id') == reference), None)
                    args = question.get('arguments') if question else None
                    if (not reference or not isinstance(args, dict) or not args.get('question')
                            or args.get('interaction_kind', 'question') != 'question'):
                        continue
                    # The answer can be private or meaningless without the question.
                    body = '用户已回答问题。负责人请用 evidence 核对问答，只将相关要求写入任务和验收标准。'
                else:
                    continue
                message_id = source + '.' + item['id']
                text = f"主对话 message_id={run['message_id']} call_id={reference}\n{body}"
                row = db.execute('INSERT OR IGNORE INTO team_messages VALUES(?,?,?,?,?,?,?,?)',
                    (message_id, team['id'], '', '', 'user_update', text, run['id'], now()))
                if not row.rowcount:
                    continue  # Journal replay or a repeated ack.
                reopened = db.execute("UPDATE teams SET status='active' WHERE id=? AND status='completed'",
                                      (team['id'],)).rowcount
                self.teams._event(db, team['id'], 'user_update', {'message_id': message_id,
                                  'reopened': bool(reopened)})
                changed = True
        if changed:
            self.teams._notify()

    def _team_current_route(self, request):
        from team_routes import route_id
        identity = route_id(request['provider'], request['model'])
        context = request.get('team_context')
        settings = (self._team_effective_settings(self.teams.get(context['team_id'])) if context
                    else request.get('team_settings') or self.team_routes.settings(request['project_id']))
        settings = copy.deepcopy(settings)
        profile = settings.get('route_profiles', {}).get(identity, {})
        if profile.get('effort', '') != request.get('effort', ''):
            # Cost and capability observations describe the route actually sent.
            settings.setdefault('route_profiles', {})[identity] = {**profile, 'effort': request.get('effort', '')}
        routes = self.team_routes.catalog(request['project_id'], settings=settings, only_route_id=identity)
        if not routes or not routes[0]['available']:
            raise ValueError('负责人模型或来源已不可用，请在模型选择中调整后继续。')
        return routes[0]

    def _team_route_catalog(self, team, *, only_route_id=None, settings=None):
        from team_routes import route_id
        if settings is None:
            settings = self._team_effective_settings(team)
        coordinator = team['coordinator']
        selected = route_id(coordinator['provider'], coordinator['model'])
        allowed = set(settings.get('allowed_routes') or [selected])
        if settings.get('coordinator', {}).get('route_id') == selected:
            allowed.add(selected)  # An explicitly chosen coordinator is an authorized participant.
        if only_route_id and only_route_id not in allowed:
            return []
        routes = self.team_routes.catalog(team['project_id'], settings=settings, only_route_id=only_route_id)
        # A user-entered exact model may not have appeared in the cached catalog.
        if not only_route_id and selected in allowed and not any(r['route_id'] == selected for r in routes):
            routes.extend(self.team_routes.catalog(team['project_id'], settings=settings, only_route_id=selected))
        for row in routes:
            row['allowed'] = row['route_id'] in allowed
        available = [r for r in routes if r['allowed'] and r['available']]
        # Dispatch resolves explicit task/role bindings from this same pool.
        # The automatic branch filters it before preferring a past collaborator.
        return available if only_route_id else self.team_routes.recommend({}, available, include_explicit=True)

    def _team_retry_notice(self, team, settings, text):
        """Recover a failed team directive for a bare retry, without replaying a turn."""
        def retry(value):
            return value.strip().rstrip('。.!！').casefold() in ('重试', '请重试', '再试一次', 'retry')
        if not team or not retry(text) or team['status'] in ('cancelled', 'cancelling', 'completed'):
            return ''
        from context_state import excerpt
        source = settings['source_message_id']
        bound = team['settings'].get('source_message_id')
        # Older versions persisted only "retry" as current_request. Check the
        # contiguous failed turns against the host's first message for each
        # coordinator run. The directive itself always comes from human history.
        first = {}
        for m in team['messages']:
            if not m['from_task_id'] and m['run_id']:
                first.setdefault(m['run_id'], m['text'].split('\n', 1)[0])
        headers = set(first.values())
        sources = []
        with self.store._connection() as db:
            rows = db.execute("""SELECT id,role,status,origin,content FROM messages
                    WHERE chat_id=? AND sequence < (SELECT sequence FROM messages WHERE id=? AND chat_id=?)
                    ORDER BY sequence DESC""", (team['chat_id'], source, team['chat_id']))
            while True:
                answer = rows.fetchone()
                if not answer or answer['role'] != 'assistant' or answer['status'] != 'error':
                    return ''
                # A manual continuation adds an assistant message only.
                user = rows.fetchone()
                while user and user['role'] == 'assistant' and user['status'] == 'error':
                    user = rows.fetchone()
                if (not user or user['role'] != 'user' or user['origin'] != 'human'
                        or user['status'] != 'complete'
                        or '用户本轮要求，原文message_id=' + user['id'] + '：' not in headers):
                    return ''
                if not sources and source != bound and (user['id'] != bound
                        or answer['id'] != team['coordinator'].get('message_id')):
                    return ''
                sources.append(user['id'])
                if not retry(user['content']):
                    break
        if not user['content'].strip() or user['content'].startswith('/'):
            return ''
        target = excerpt(user['content'], 1200)
        check_updates = ''
        if settings.get('delivery_policy') in ('wish', 'verified'):
            settings.update(current_request=target, retry_sources=sources)
            check_updates = '通过 overview 的 updates_read_args 核对补充。'
        return ('本轮重试此前失败的项目组要求。先核对已有成果、已送达补充和工具回执，只接续未完成部分，'
                '不重复派工或重放有副作用的操作。可用 project_team evidence 读取原文，message_id='
                + user['id'] + '。' + check_updates + '原要求摘录如下。\n'
                + json.dumps(target, ensure_ascii=False))

    def bind_team_request(self, run, request, goal):
        # Keep the previous coordinator's durable handle available until its
        # ledger state is reconciled; ensure() below binds the new human turn.
        previous_team = self.teams.get_for_chat(run['chat_id'])
        if previous_team is not None:
            self._reconcile_team_cost(previous_team)
        settings = copy.deepcopy(request.pop('team_settings', None) or self.team_routes.settings(request['project_id']))
        settings.pop('_coordinator_capability', None)
        prompt_bindings = settings.pop('_team_prompt_bindings', None)
        effort_notice = settings.pop('coordinator_effort_notice', None)
        if effort_notice:
            self.emit(run, {'type': 'status', 'text': effort_notice})
        settings.setdefault('team_config', {'mode': 'auto'})
        settings['workspace'] = request['workspace']
        settings['source_message_id'] = request['source_message_id']
        settings['coordinator_source_fingerprint'] = request.get('source_fingerprint', '')
        settings['coordinator_effort'] = request.get('effort', '')
        coordinator = {'run_id': run['id'], 'chat_id': run['chat_id'], 'message_id': run['message_id'],
                       'provider': request['provider'], 'model': request['model']}
        summary = goal if len(goal) <= 46000 else goal[:46000] + '\n（目标摘要截短；通过 evidence 读取主对话原始用户消息。）'
        if settings.get('delivery_policy') in ('wish', 'verified'):
            from context_state import safe_text
            settings['current_request'] = safe_text(summary)
        retry_notice = self._team_retry_notice(previous_team, settings, goal)
        if retry_notice:
            # Native workers consume turn_context. CLI adapters see only
            # workspace_context and the current user message, even on resume.
            for key in ('turn_context', 'workspace_context'):
                request[key] = request.get(key, '') + '\n' + retry_notice
        self._bind_team_prompt(request, settings)
        schedule = ('按依赖批量派发独立任务。成员执行中优先做其他工作，无需反复 overview。'
                    '用 wait(after_event=上次 last_event) 等待新进展。成果可独立复核时先派发已授权审查，再并行自查，合并反馈。'
                    '费用按项目预留，实际与预估分开，超预算时调整分工，勿反复重派。')
        for key in ('turn_context','workspace_context'):
            request[key] = request.get(key,'') + '\n' + schedule
        team = self.teams.ensure(run['chat_id'], request['project_id'], summary, settings, coordinator)
        context = self.teams.context_for_chat(run['chat_id'], run['id'])
        self.teams.reopen_for_user(context)
        request['team_context'] = context
        if prompt_bindings is None and settings.get('role_bindings'):
            prompt_bindings = self._team_prompt_bindings(settings, self._team_route_catalog(team))
        request['team_role_bindings'] = prompt_bindings or {}
        request['delegation_enabled'] = False
        request['max_steps'] = None  # Only explicit project/task budgets impose a step limit.
        run['team_context'] = context
        run['team_id'] = team['id']
        run['team_request'] = request
        run['team_route'] = self._team_current_route(request)
        check = self.team_budget.check(team['id'], settings)
        if check['stop']:
            self.teams.call(context, 'pause', {})
            raise ValueError(check['reason'])
        self.team_budget.start(team['id'], run['id'], run['team_route'], settings, 'coordinator')
        self._save_team_selection(run['chat_id'], settings['team_config'])
        self.team_presets.record_history(settings, {**coordinator, 'effort': request.get('effort', '')}, request['project_id'])
        self._watch_team_budget(team['id'])
        # A newly sent human turn is a new instruction in the same shared project.
        self.teams.call(context, 'message', {'text': '用户本轮要求，原文message_id=' + request['source_message_id'] + '：\n' + summary, 'kind': 'message'})
        with self.teams._db(True) as db:
            db.execute('INSERT OR REPLACE INTO team_runtime_cursor VALUES(?,?)',
                (team['id'], self.teams.get(team['id'])['last_event']))
        self.emit(run, {'type': 'status', 'text': '项目组模式：按任务分工与来源选型，不设固定并行上限。', 'team_id': team['id']})

    def _team_dispatch_guard(self, team):
        """Check again before reserving each member of a multi-task dispatch."""
        if team['settings'].get('pause_on_unknown_cost') is not True:
            return ''
        return self.team_budget.snapshot(team['id'], team['settings'])['dispatch_pause_reason']

    def _start_team_task(self, team, task, route, package):
        from team_routes import resolve_effort, route_with_effort
        # Re-resolve at the actual launch boundary; configuration and allowlist can change.
        selected = route
        candidates = self._team_route_catalog(team, only_route_id=selected.get('route_id'))
        route = next((r for r in candidates if r['route_id'] == route.get('route_id')), None)
        if route is None:
            raise ValueError('派发时路线已不可用或不在本项目允许集合。')
        if team['settings'].get('review_policy') == 'upstream':
            from team_routes import upstream_key
            if upstream_key(selected) != upstream_key(route):
                raise ValueError('派发时模型上游已变化，请重新核对审查独立性后再派发。')
        provider, model = route['provider'], route['model']
        # Dispatch has already resolved automatic effort for this task. Verify
        # again against the exact live model before creating its worker chat.
        # An explicit blank on a role must reset even a non-empty profile.
        requested = selected.get('role_effort', route.get('effort', ''))
        if requested:
            capability = self.effort_capability(provider, model)  # Also validates provider and model.
        else:
            self.provider(provider, model)
            capability = None
        effort = resolve_effort(requested, capability, task, team['settings'].get('strategy', 'balanced'))
        route = route_with_effort(route, effort)
        fallback = requested not in ('', 'auto') and not effort
        if fallback:
            from project_team import build_task_package
            route['effort_capability'] = capability
            package = build_task_package(team, task, route)
        project = next((p for p in self.store.projects() if p['id'] == team['project_id']), None)
        if project is None or not Path(project['path']).is_dir():
            raise ValueError('项目目录不存在，未派发成员。')
        from economy import task_type
        run_id = uuid.uuid4().hex
        with self.economy.launch(run_id):
            self.economy.reserve(project.get('parent_project_id') or team['project_id'],run_id,
                provider,model,effort,task_type(task),route=route,team_id=team['id'],
                team_cap=team['settings'].get('max_cash'),currency=team['settings'].get('cash_currency','CNY'))
            return self._launch_team_member(team,task,route,package,project,run_id,fallback)

    def _launch_team_member(self,team,task,route,package,project,run_id,fallback):
        from team_member_chat import prepare_member_chat
        provider,model = route['provider'],route['model']
        fingerprint = self._source_fingerprint(provider, model)
        chat, package, history, binding, continuation = prepare_member_chat(
            self, team, task, route, project['path'], fingerprint, package)
        if chat is None:
            chat = self.store.create_chat(team['project_id'], provider, model,
                title='项目组 · ' + task['title'][:70], origin='delegation')
        user = self.store.add_message(chat['id'], 'user', package, provider, model)
        answer = self.store.add_message(chat['id'], 'assistant', '', provider, model, status='pending')
        self.economy.bind(run_id,answer['id'])
        run = {'id': run_id, 'chat_id': chat['id'], 'message_id': answer['id'], 'status': 'running',
               'events': [], 'process': None, 'group': None, 'text': '', 'cancel': False, 'agent': True,
               'tools': [], 'inputs': [], 'waiting': None, 'mode': 'full', 'project_id': team['project_id'],
               'provider': provider, 'team_id': team['id'], 'team_task_id': task['id']}
        handle = {'run_id': run['id'], 'chat_id': chat['id'], 'message_id': answer['id']}
        self.teams.bind_attempt(team['id'], task['id'], task['attempt_id'], handle,
                                effort_fallback=route if fallback else None, member_binding=binding,
                                continuation=continuation)
        context = self.teams.context_for_chat(chat['id'], run['id'])
        request = {'kind': 'agent', 'provider': provider, 'model': model,
                   'messages': history.get('messages', []) + [{'role': 'user', 'content': package}],
                   'system': '你是当前项目组的成员。按分配目标自主工作，通过项目组工具交流和提交产物。',
                   'max_tokens': self._output_budget(provider, model), 'max_steps': task.get('max_steps'),
                   'workspace': project['path'], 'mode': 'full', 'workspace_mode': 'shared',
                   'data_dir': str(self.data_dir), 'run_id': run['id'], 'chat_id': chat['id'],
                   'project_id': team['project_id'], 'source_message_id': user['id'], 'assistant_message_id': answer['id'],
                   'interactive': True, 'delegation_depth': 1, 'delegation_enabled': False,
                   'delegation_scope': task.get('write_scope', []), 'team_context': context,
                   'source_fingerprint': fingerprint,
                   'turn_context': '共享项目目录，修改即时落盘；只处理分配范围。版本冲突先重读和协商，保留他人改动。'
                     '无整项目副本。读写范围和运行资源须与其他成员协调。' }
        if history.get('native_turns'):
            request['native_turns'] = history['native_turns']
        self._bind_team_prompt(request, team['settings'])
        if route.get('effort'):
            request['effort'] = route['effort']
        if self.httpd:
            request['plugin_broker'] = {'port': self.httpd.server_port, 'token': self.token}
        run.update(team_context=context, team_request=request, team_route=route)
        self.team_budget.start(team['id'], run['id'], route, team['settings'], task.get('role') or 'executor')
        with self.lock:
            self.runs[run['id']] = run
        (self.inbox_root / run['id']).mkdir(parents=True, exist_ok=True)
        # Team scheduling has no count semaphore. Real write/resource dependencies live in ProjectTeam.
        threading.Thread(target=self.execute, args=(run, request), daemon=True, name='team-' + task['id'][:16]).start()
        return handle

    def _inspect_team_run(self, handle):
        run = self.runs.get(handle.get('run_id'))
        if run is None:
            with self.store._connection() as db:
                row = db.execute('SELECT status,content FROM messages WHERE id=? AND chat_id=?',
                    (handle.get('message_id'), handle.get('chat_id'))).fetchone()
            if row and row['status'] in ('complete', 'error', 'cancelled'):
                return {'status': row['status'], 'text': row['content'], 'usage': None,
                        **self.team_budget.evaluation_metrics(self.teams.context_for_chat(handle['chat_id'], handle['run_id'])['team_id'], handle['run_id'])}
            return {'status': 'interrupted', 'unknown_effect': True,
                    'text': '没有可接管的在途执行；已有文件和回执保留，核对后再续做。'}
        if run['status'] == 'running' or run.get('process') and run['process'].poll() is None:
            return {'status': 'running'}
        if run['status'] == 'complete':
            from team_member_chat import record_cli_session
            record_cli_session(self, run)
        return {**self.team_budget.evaluation_metrics(run['team_id'], run['id']),
                'status': run['status'], 'text': run.get('final_content', run.get('text', '')),
                'steps': run.get('steps'), 'usage': run.get('usage'),
                'evidence': [{'message_id': run['message_id'], 'call_id': r.get('call_id'), 'name': r.get('name')}
                             for r in run.get('tools', []) if r.get('call_id') and r.get('status') in ('complete', 'error')],
                'stop_reason': run.get('termination_code', ''),
                'error_code': run.get('error_code'), 'error_stage': run.get('error_stage'),
                'error_http_status': run.get('error_http_status')}

    def _team_message_owner(self, context, message_id):
        team = self.teams.get(context['team_id'])
        chats = {team['chat_id']}
        chats.update(a['handle'].get('chat_id') for t in team['tasks'] for a in t['attempts'])
        with self.store._connection() as db:
            row = db.execute('SELECT chat_id,provider,model FROM messages WHERE id=?', (message_id,)).fetchone()
        if row is None or row['chat_id'] not in chats:
            raise ValueError('该证据不属于当前项目组的公开工作记录。')
        return dict(row)

    def _team_evidence(self, context, evidence, target):
        from delegation import NON_EVIDENCE_TOOLS
        from team_collection import is_coordination_receipt, successful_tool_receipt
        found = []
        if context.get('task_id'):
            with self.teams._db() as db:
                attempt = db.execute('SELECT handle FROM team_attempts WHERE id=? AND task_id=? AND team_id=?',
                    (context.get('attempt_id'), context['task_id'], context['team_id'])).fetchone()
            handle = json.loads(attempt['handle']) if attempt else {}
            if handle.get('run_id') != context.get('run_id') or handle.get('chat_id') != context.get('chat_id'):
                raise ValueError('验证证据的成员执行身份已变化。')
        for reference in evidence:
            if not isinstance(reference, dict) or not reference.get('message_id') or not reference.get('call_id'):
                raise ValueError('验证证据需要真实 message_id 与 call_id。')
            owner = self._team_message_owner(context, reference['message_id'])
            if (context.get('task_id') and owner['chat_id'] == context['chat_id']
                    and reference['message_id'] != handle.get('message_id')):
                raise ValueError('历史对话仅供查阅，不能作为本次任务尝试的验证回执。')
            if isinstance(target, dict) and target.get('id') and target.get('team_id'):
                with self.teams._db() as db:
                    prior = db.execute('''SELECT 1 FROM team_attempts a WHERE a.team_id=? AND a.task_id=?
                        AND json_extract(a.handle,'$.message_id')=? AND EXISTS (
                        SELECT 1 FROM team_attempts b WHERE b.task_id=a.task_id AND b.number>a.number)''',
                        (context['team_id'], target['id'], reference['message_id'])).fetchone()
                if prior:
                    raise ValueError('不能用同一任务较早尝试的回执证明最近一次执行。')
            # CLI public receipts may have arrived before the final turn settles.
            live = next((r for r in self.runs.values() if r['message_id'] == reference['message_id']), None)
            if live and live.get('tools'):
                self.store.save_tools(live['message_id'], live['tools'])
            with self.store._connection() as db:
                _, text, ledger = self.store._history_evidence_data(db, owner['chat_id'], owner['provider'], owner['model'],
                    reference['message_id'], reference['call_id'])
            row = next((r for r in ledger if r.get('call_id') == reference['call_id']), None)
            if row is None:
                raise ValueError('证据回执未保存。')
            name = row.get('name', '')
            payload = row.get('result')
            if isinstance(payload, str):
                try: payload = json.loads(payload)
                except ValueError: payload = {'text': payload}
            if isinstance(payload, dict) and payload.get('full_result_evidence'):
                # Store has validated and read the bound archive. Preview flags are
                # not a substitute for the actual verification result.
                try: payload = json.loads(text)
                except ValueError: payload = {'ok': False, 'error': '归档回执不是有效JSON。'}
            output = payload.get('result') if isinstance(payload, dict) else None
            if name == 'toolbox_call' and isinstance(output, dict):
                name, output = output.get('tool'), output.get('result')
            if (name in NON_EVIDENCE_TOOLS or name in ('project_team', 'user_followup')
                    or is_coordination_receipt({**row, 'result': payload}, ledger)):
                raise ValueError('协作、计划或报告回执不能当成验证证据。')
            successful = row.get('status') == 'complete' and successful_tool_receipt(name, payload, output)
            found.append({'message_id': reference['message_id'], 'call_id': reference['call_id'],
                'name': name, 'receipt_sha256': hashlib.sha256(text.encode()).hexdigest(), 'successful': bool(successful)})
        return found

    def _team_artifacts(self, context, artifacts, target):
        team = self.teams.get(context['team_id'])
        root = Path(team['settings']['workspace']).resolve()
        found = []
        for item in artifacts:
            if not isinstance(item, dict) or not isinstance(item.get('path'), str):
                raise ValueError('成果须有本项目内的文件路径。')
            path = Path(item['path'])
            path = (root / path).resolve() if not path.is_absolute() else path.resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError('成果须为当前项目内实际存在的文件。')
            hasher = hashlib.sha256()
            before = path.stat()
            with path.open('rb') as source:
                for block in iter(lambda: source.read(1024 * 1024), b''): hasher.update(block)
            after = path.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError('读取成果时文件已变化，请在写入结束后再发布。')
            found.append({'path': str(path.relative_to(root)), 'label': str(item.get('label', path.name))[:200],
                          'sha256': hasher.hexdigest(), 'size': after.st_size})
        return found

    def handle_team_event(self, run, request, event, replay=False):
        from team_client import reply_path, fingerprint
        identity, arguments = event.get('call_id'), event.get('arguments')
        if not isinstance(identity, str) or not 1 <= len(identity) <= 300 or not isinstance(arguments, dict):
            raise ValueError('项目组工具事件格式无效。')
        target = reply_path(request, identity)
        expected = fingerprint(request, identity, arguments)
        if target.exists():
            return  # Immutable call-bound receipt: a replay never dispatches twice.
        with self.lock:
            pending = run.setdefault('team_calls', set())
            if identity in pending: return
            pending.add(identity)
        def execute():
            envelope = {'call_id': identity, 'request_sha256': expected}
            try:
                if replay:
                    raise ValueError('重启时此调用结果不明，未自动重放；先查看项目状态与现有产物。')
                if not request.get('team_context') or run.get('cancel'):
                    raise ValueError('当前运行没有项目组权限或已经停止。')
                context = self.teams.context_for_chat(run['chat_id'], run['id'])
                if context != request['team_context']:
                    raise ValueError('当前项目组运行归属已变化。')
                if event.get('request_sha256') != expected:
                    raise ValueError('项目组调用参数绑定不匹配。')
                action, args = arguments.get('action'), arguments.get('args', {})
                if action == 'evidence':
                    self.teams.authorize(context, 'overview')
                    owner = self._team_message_owner(context, args.get('message_id'))
                    include_question = (request.get('team_delivery_policy') in ('wish', 'verified')
                        and not context.get('task_id') and owner['chat_id'] == context['chat_id'])
                    if include_question and args.get('message_id') == run['message_id'] and any(
                            t.get('name') == 'ask_user' and t.get('call_id') == args.get('call_id')
                            and t.get('status') == 'complete' for t in run['tools']):
                        self.store.save_tools(run['message_id'], run['tools'])
                    envelope['result'] = self.store.get_history_evidence(owner['chat_id'], owner['provider'], owner['model'],
                        args.get('message_id'), args.get('call_id', ''), args.get('offset', 0), args.get('limit', 8000),
                        expected_sha256=args.get('sha256', ''), include_question=include_question)
                else:
                    if action in ('assign', 'dispatch'):
                        state = self.teams.get(context['team_id'])
                        settings = self._team_effective_settings(state)
                        self.teams.ensure(state['chat_id'], state['project_id'], settings=settings)
                        check = self.team_budget.check(state['id'], settings)
                        if check['stop']: raise ValueError(check['reason'])
                        if check['dispatch_paused']: raise ValueError(check['dispatch_pause_reason'])
                        self._watch_team_budget(state['id'])
                    if action in ('pause', 'resume', 'cancel'):
                        with self.lock:
                            envelope['result'] = self.teams.call(context, action, args)
                    else:
                        envelope['result'] = self.teams.call(context, action, args)
                    if action == 'overview':
                        state = self.teams.get(context['team_id'])
                        settings = self._team_effective_settings(state)
                        envelope['result']['policy'] = {k: settings.get(k) for k in (
                            'strategy', 'review_policy', 'delivery_policy', 'workspace_policy', 'max_cash', 'cash_currency',
                            'max_runtime', 'max_steps', 'use_role_scores', 'pause_on_unknown_cost')}
                        original = state['settings'].get('retry_sources') or [state['settings'].get('source_message_id')]
                        envelope['result']['original_request'] = {'message_id': original[-1],
                            'read_tool': 'project_team', 'action': 'evidence'}
                        costs = self.team_budget.snapshot(state['id'], settings)
                        envelope['result']['cost'] = {k: costs.get(k) for k in (
                            'cash', 'subscriptions', 'wall_seconds', 'steps', 'known_steps', 'unknown_requests', 'run_count',
                            'metered_unknown_requests', 'metered_runs_without_usage', 'dispatch_paused', 'dispatch_pause_reason')}
                        if not context.get('task_id'):
                            from economy import account_project
                            totals = self.economy.snapshot(account_project(self.store,state['project_id']))['totals']
                            envelope['result']['cost']['project_budget'] = totals
            except Exception as error:
                envelope['error'] = str(error)[:1600]
            try:
                if not run.get('cancel'):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    temporary = target.with_suffix('.tmp')
                    temporary.write_text(json.dumps(envelope, ensure_ascii=False), encoding='utf-8')
                    os.replace(temporary, target)
                    if ('error' not in envelope and arguments.get('action') == 'message'
                            and request['team_context'].get('task_id')
                            and not (arguments.get('args') or {}).get('to_task_id')):
                        try:
                            self._resume_team_coordinator(request['team_context']['team_id'])
                        except Exception as error:
                            self.emit(run, {'type': 'status', 'text': '消息已保存，负责人接续待处理：' + str(error)[:180]})
            finally:
                with self.lock: pending.discard(identity)
        threading.Thread(target=execute, daemon=True, name='team-call-' + identity[:20]).start()

    def team_after_settle(self, run, request):
        if not request.get('team_context'): return
        try:
            self.team_budget.observe(request['team_context']['team_id'], run['id'], steps=run.get('steps'), status=run['status'])
            self.teams.tick(request['team_context']['team_id'])
            from team_routes import route_id
            from team_scores import failure_kind
            success = run['status'] == 'complete'
            route = run.get('team_route') or {}
            if not route:
                # An adopted worker has the durable launch record, not the
                # original run object. Today's profile may use another level.
                with self.team_budget.connection() as db:
                    saved = db.execute('SELECT route_json FROM budget_runs WHERE team_id=? AND run_id=?',
                                       (request['team_context']['team_id'], run['id'])).fetchone()
                if saved:
                    route = json.loads(saved['route_json'])
            self.team_routes.record_observation(route_id(request['provider'], request['model']), 'agent_execution',
                'success' if success else 'cancelled' if run['status'] == 'cancelled' else 'failure',
                {'message_id': run['message_id'], 'summary': '本次运行已返回；交付验收另列。',
                 'failure_kind': failure_kind({**run, 'text': run.get('final_content', run.get('text', '')),
                                               'stop_reason': run.get('termination_code', '')}) if not success else 'model'}, run_id=run['id'],
                config_fingerprint=route.get('config_fingerprint', request.get('source_fingerprint', '')))
            if success and any(isinstance(m.get('content'), list) and any(b.get('type') == 'image' for b in m['content']) for m in request.get('messages', [])):
                self.team_routes.record_observation(route_id(request['provider'], request['model']), 'image_input', 'success',
                    {'message_id': run['message_id'], 'summary': '实际带图请求完成；不证明图像判断正确。'}, run_id=run['id'],
                    config_fingerprint=route.get('config_fingerprint', request.get('source_fingerprint', '')))
        except Exception as error:
            self.emit(run, {'type': 'status', 'text': '项目组记录待核对：' + str(error)[:180]})
        try:
            self._resume_team_coordinator(request['team_context']['team_id'])
        except Exception as error:
            self.emit(run, {'type': 'status', 'text': '项目组尚未交付，接续待处理：' + str(error)[:180]})

    def _team_bound_user(self, state):
        with self.store._connection() as db:
            user = db.execute("SELECT id,content FROM messages WHERE chat_id=? AND role='user' ORDER BY sequence DESC LIMIT 1",
                              (state['chat_id'],)).fetchone()
        if not user or user['id'] != state['settings'].get('source_message_id'):
            raise ValueError('主对话已有新的用户消息，请在项目组模式发送新要求后继续。')
        return user

    def _resume_team_coordinator(self, team_id, explicit=False, *, activate=None):
        """One event-driven continuation, never a synthetic human message or timer model poll."""
        with self.lock:
            if getattr(self, '_team_shutting_down', False): return None
            state = self.teams.get(team_id)
            if state['status'] != 'active' and activate is None: return None
            chat_id = state['chat_id']
            if not explicit and self.team_selection(chat_id) is None: return None
            if any(r['chat_id'] == chat_id and r['status'] == 'running' for r in self.runs.values()): return None
            previous = self.runs.get(state['coordinator'].get('run_id'))
            if previous and previous['status'] != 'complete' and not explicit: return None
            if previous is None and not explicit:
                with self.store._connection() as db:
                    saved = db.execute('SELECT status FROM messages WHERE id=? AND chat_id=?',
                        (state['coordinator'].get('message_id'), chat_id)).fetchone()
                if not saved or saved['status'] != 'complete': return None
            with self.teams._db() as db:
                row = db.execute('SELECT event_id FROM team_runtime_cursor WHERE team_id=?', (team_id,)).fetchone()
                cursor = row['event_id'] if row else state['last_event']
                events = [dict(r) for r in db.execute("SELECT * FROM team_events WHERE team_id=? AND id>? AND id<=? AND kind IN ('attempt_settled','message','proposal','user_update') ORDER BY id",
                                                       (team_id, cursor, state['last_event']))]
            def needs_review(event):
                if event['kind'] == 'attempt_settled':
                    return True
                payload = json.loads(event['payload'])
                if event['kind'] == 'user_update':
                    return payload.get('reopened') is True
                return bool(payload.get('from_task_id') and not payload.get('to_task_id'))
            if not explicit and not any(needs_review(e) for e in events): return None
            # Check the last human message before consulting any model source.
            # An ordinary turn cannot authorize a full-access team continuation.
            self._team_bound_user(state)
            self._reconcile_team_cost(state)
            settings = self._team_effective_settings(state)
            check = self.team_budget.check(team_id, settings)
            if check['stop']:
                if activate is not None:
                    raise ValueError(check['reason'])
                return None
            provider, model = state['coordinator']['provider'], state['coordinator']['model']
            from team_routes import route_id
            identity = route_id(provider, model)
            only = None if self._team_needs_other_labels(settings, identity) else identity
            catalog = self._team_route_catalog(state, only_route_id=only, settings=settings)
            route = next((r for r in catalog if r['route_id'] == identity), None)
            if route is None: raise ValueError('负责人模型或来源已不可用，请在模型选择中调整后继续。')
            fingerprint = self._source_fingerprint(provider, model)
            prior_request = (previous or {}).get('team_request') or {}
            previous_fingerprint = prior_request.get('source_fingerprint') or state['settings'].get('coordinator_source_fingerprint')
            if (previous_fingerprint and previous_fingerprint != fingerprint) or (not previous_fingerprint and not explicit):
                raise ValueError('负责人来源配置已变化，请在主入口核对后继续。')
            # Continue the same human turn at the actual bound level, including
            # an explicit source default, even when the auto settings changed.
            # Pre-effort snapshots can only recover the configured preference.
            bound_effort = state['settings'].get('coordinator_effort', prior_request.get('effort',
                (state['settings'].get('coordinator') or {}).get('effort') or route.get('effort') or ''))
            effort = bound_effort
            if bound_effort:
                from team_routes import resolve_effort
                capability = self.effort_capability(provider, model)
                effort = resolve_effort(bound_effort, capability, {'role': 'coordinator', 'goal': state.get('goal', '')},
                                        settings.get('strategy', 'balanced'))
            else:
                self.provider(provider, model)
            context = self.store.build_context(chat_id, provider, model, **self._context_options(provider, model), handoff_fingerprint=fingerprint)
            # Replay only through the actual last human turn. Subsequent work is read
            # from the versioned team state and evidence, not disguised as a new user.
            end = max(i for i, m in enumerate(context['messages']) if m['role'] == 'user') + 1
            user = self._team_bound_user(state)  # A context rebuild can take time.
            retry_notice = self._team_retry_notice(state, settings, user['content'])
            current = self.teams.get(team_id)
            if (current['status'] != state['status'] or current['coordinator'] != state['coordinator']
                    or getattr(self, '_team_shutting_down', False)):
                return None
            if activate is not None:
                activate()  # Only now is it safe to commit the UI's resume action.
            answer = self.store.add_message(chat_id, 'assistant', '', provider, model, status='pending')
            run = {'id': uuid.uuid4().hex, 'chat_id': chat_id, 'message_id': answer['id'], 'status': 'running',
                'events': [], 'process': None, 'group': None, 'text': '', 'cancel': False, 'agent': True,
                'tools': [], 'inputs': [], 'waiting': None, 'mode': 'full', 'project_id': state['project_id'],
                'provider': provider, 'team_id': team_id}
            notice = ('宿主事件接续；没有新增用户授权。继续原目标，按下方进度处理当前任务和成员成果，'
                '核对证据、处理局部返工并完成集成交付。已有任务不要重复派发。先完成不依赖用户决定的部分，仅余关键取舍时才pause，说明问题和建议。'
                '前次负责人回复message_id=' + str(state['coordinator'].get('message_id', '')))
            from team_collaboration import continuation_notice
            notice += continuation_notice(state)
            if retry_notice:
                notice += '\n' + retry_notice
            if settings.get('delivery_policy') in ('wish', 'verified'):
                updates = [m for m in state['messages'] if m['kind'] == 'user_update'
                           and m['id'].startswith(user['id'] + '.')]
                if updates:
                    notice += (f" 本轮有 {len(updates)} 条已送达补充或问答。先用 overview 的 section=messages"
                               f" 核对本轮 user_update 及问答回执，最新 message_id={updates[-1]['id']}。"
                               '仅复核变动影响的部分，不要再向用户索取已经给出的答案。')
            request = {**prior_request, 'kind': 'agent', 'provider': provider, 'model': model,
                'messages': context['messages'][:end], 'system': context['system'],
                'native_turns': [t for t in context.get('native_turns', []) if t['index'] < end],
                'turn_context': context.get('turn_context', '') + '\n' + notice,
                'max_tokens': self._output_budget(provider, model), 'max_steps': None, 'mode': 'full',
                'workspace': state['settings']['workspace'], 'workspace_mode': 'shared', 'data_dir': str(self.data_dir),
                'run_id': run['id'], 'chat_id': chat_id, 'project_id': state['project_id'],
                'source_message_id': user['id'], 'assistant_message_id': answer['id'],
                'source_fingerprint': fingerprint, 'interactive': True, 'delegation_depth': 0,
                'delegation_enabled': False, 'auto_handoff_enabled': False, 'team_continuation': True,
                'team_continuation_note': notice, 'cli_input': self._accepts_cli_input(provider)}
            self._bind_team_prompt(request, settings)
            if retry_notice and request.get('workspace_context', '').endswith('\n' + retry_notice):
                request['workspace_context'] = request['workspace_context'].removesuffix('\n' + retry_notice)
            request.pop('team_bridge', None)
            request.pop('cli_command', None)  # Never replay a one-shot CLI command on a team event.
            request['effort'] = effort
            if self.httpd: request['plugin_broker'] = {'port': self.httpd.server_port, 'token': self.token}
            try:
                from economy import task_type,account_project
                self.economy.reserve(account_project(self.store,state['project_id']),run['id'],provider,model,
                    effort,task_type(user['content']),route=route,team_id=team_id,message_id=answer['id'],
                    team_cap=settings.get('max_cash'),currency=settings.get('cash_currency','CNY'))
                settings.update(workspace=request['workspace'], source_message_id=user['id'])
                settings['coordinator_source_fingerprint'] = fingerprint
                settings['coordinator_effort'] = effort
                self.teams.ensure(chat_id, state['project_id'], settings=settings, coordinator={
                    'run_id': run['id'], 'chat_id': chat_id, 'message_id': answer['id'], 'provider': provider, 'model': model})
                request['team_context'] = self.teams.context_for_chat(chat_id, run['id'])
                request['team_role_bindings'] = self._team_prompt_bindings(settings, catalog)
                if route.get('effort', '') != effort:
                    route = self._team_current_route(request)
                run.update(team_context=request['team_context'], team_request=request, team_route=route)
                self.team_budget.start(team_id, run['id'], route, settings, 'coordinator')
                with self.teams._db(True) as db:
                    db.execute('INSERT OR REPLACE INTO team_runtime_cursor VALUES(?,?)', (team_id, state['last_event']))
                self.runs[run['id']] = run
                (self.inbox_root / run['id']).mkdir(parents=True, exist_ok=True)
                status = f'负责人继续使用 {model}（{provider}）接续项目。'
                if bound_effort and not effort:
                    status += '原思考档位已不可用，本次接续使用来源默认。'
                self.emit(run, {'type': 'status', 'text': status, 'team_id': team_id})
                self._watch_team_budget(team_id)
                threading.Thread(target=self.execute, args=(run, request), daemon=True, name='team-resume-' + team_id[:12]).start()
                return run['id']
            except Exception:
                self.economy.abort(run['id'])
                run['status'] = 'error'
                self.store.update_message(answer['id'], status='error', content='项目组接续未能启动；已有产物保留。')
                raise

    def team_usage_event(self, run, request, event):
        if not request.get('team_context'): return
        try:
            kind = event.get('type')
            if kind in ('usage', 'compaction_usage'):
                if kind == 'usage': run['team_usage_seen'] = True
                self.team_budget.observe(request['team_context']['team_id'], run['id'], usage=event,
                    steps=event.get('step') if kind == 'usage' and type(event.get('step')) is int else None)
            elif kind == 'result' and event.get('usage') and not run.get('team_usage_seen'):
                self.team_budget.observe(request['team_context']['team_id'], run['id'],
                    usage={'event_id': 'result-usage', 'raw': event['usage'], 'protocol': 'unknown'})
        except Exception as error:
            self.emit(run, {'type': 'status', 'text': '部分项目组用量未知：' + str(error)[:100]})

    def _watch_team_budget(self, team_id):
        settings = self.teams.get(team_id)['settings']
        if not any(settings.get(k) is not None for k in ('max_cash', 'max_runtime', 'max_steps')): return
        with self.lock:
            if team_id in self._team_budget_watchers: return
            self._team_budget_watchers.add(team_id)
        def watch():
            try:
                while True:
                    time.sleep(1)
                    state = self.teams.get(team_id)
                    live = [r for r in list(self.runs.values()) if r.get('team_id') == team_id and r['status'] == 'running']
                    if not live or state['status'] in ('completed', 'cancelled', 'cancelling'): return
                    settings = self._team_effective_settings(state)
                    check = self.team_budget.check(team_id, settings)
                    if not check['stop']: continue
                    context = self.teams.context_for_chat(state['chat_id'])
                    with self.lock:
                        self.teams.call(context, 'pause', {})
                        self.teams.call(context, 'message', {'text': check['reason'], 'kind': 'message'})
                    for run in live:
                        run['team_budget_stop'] = True
                        self.emit(run, {'type': 'status', 'text': check['reason']})
                        self.cancel(run['id'])
                    return
            finally:
                with self.lock: self._team_budget_watchers.discard(team_id)
        threading.Thread(target=watch, daemon=True, name='team-budget-' + team_id[:12]).start()

    def _reconcile_team_cost(self, team):
        """Recover missed settlement from known handles, never infer usage or exits.

        This runs on reads/new turns, not during initialization before adoption.
        An unadopted journal or an alive/unknown process keeps its ledger open.
        """
        if team is None: return
        from team_budget import TERMINAL
        import run_journal
        handles = [team.get('coordinator') or {}]
        handles.extend(a.get('handle') or {} for task in team.get('tasks', []) for a in task.get('attempts', []))
        with self.lock:
            with self.team_budget.connection() as db:
                pending = {row['run_id'] for row in db.execute(
                    'SELECT run_id,status FROM budget_runs WHERE team_id=?', (team['id'],))
                    if row['status'] not in TERMINAL}
            for handle in handles:
                run_id, chat_id, message_id = (handle.get(k) for k in ('run_id', 'chat_id', 'message_id'))
                if run_id not in pending or not chat_id or not message_id: continue
                run = self.runs.get(run_id)
                if run is not None:
                    process = run.get('process')
                    if process is not None:
                        try:
                            if process.poll() is None: continue
                        except Exception:
                            continue  # An unobservable process is not confirmed stopped.
                    elif run.get('status') == 'running':
                        continue  # A launch may be reserved but not yet have a PID.
                else:
                    # Adoption owns checking PID + creation time. Do not read a
                    # stale terminal row as permission to pre-empt that decision.
                    try:
                        if run_journal.paths(self.data_dir, run_id)[0].exists(): continue
                    except (OSError, ValueError):
                        continue
                with self.store._connection() as db:
                    row = db.execute("SELECT status FROM messages WHERE id=? AND chat_id=? AND role='assistant'",
                        (message_id, chat_id)).fetchone()
                if row is None or row['status'] not in ('complete', 'error', 'cancelled'): continue
                self.team_budget.observe(team['id'], run_id, status=row['status'])
                pending.discard(run_id)

    def _team_with_cost(self, team):
        if team is None: return None
        self._reconcile_team_cost(team)
        settings = self._team_effective_settings(team)
        team['cost'] = {**team.get('cost', {}), **self.team_budget.snapshot(team['id'], settings)}
        return team

    def team_http_get(self, path, query):
        project_id = query.get('project_id') or None
        if project_id and project_id not in {p['id'] for p in self.store.projects()}:
            raise ValueError('项目不存在。')
        if path == '/api/team/settings':
            from team_routes import budget_unlimited
            settings = self.team_routes.settings(project_id)
            return {'settings': settings, 'routes': self.team_routes.catalog(project_id),
                    'budget_unlimited': budget_unlimited(settings)}
        if path == '/api/team/scores':
            settings = self.team_routes.settings(project_id)
            routes = self.team_routes.catalog(project_id)
            return self.teams.scores(project_id, settings=settings,
                                     labels={r['route_id']: r['label'] for r in routes})
        if path == '/api/team/routes':
            return {'routes': self.team_routes.catalog(project_id)}
        if path == '/api/team/presets':
            return self.team_presets.listing(project_id)
        self.store.chat_header(query.get('chat_id'))
        team = self.teams.get_for_chat(query['chat_id'])
        return {'team': self._team_with_cost(self.teams.tick(team['id'])) if team else None}

    def _resume_team_from_ui(self, context, args):
        """Resume the bound turn without replacing a different next-turn choice."""
        team_id, chat_id = context['team_id'], context['chat_id']
        state = self.teams.get(team_id)
        if isinstance(args, dict) and 'retry_run_id' in args:
            owner = state['coordinator']
            if (state['status'] != 'active' or not owner.get('run_id')
                    or owner['run_id'] != args['retry_run_id']
                    or self._inspect_team_run(owner)['status'] != 'error'):
                raise ValueError('负责人状态已变化，请刷新后再决定是否重试。')
        if state['status'] in ('cancelling', 'cancelled'):
            raise ValueError('项目组已停止，请在项目组模式发送新要求。')
        live = next((r for r in self.runs.values() if r['chat_id'] == chat_id and r['status'] == 'running'), None)
        if live is not None:
            if live['id'] != state['coordinator'].get('run_id'):
                raise ValueError('此聊天正在处理新的用户消息，请在项目组模式发送新要求后继续。')
            # Pausing dispatch leaves an existing coordinator running.
            return self.teams.call(context, 'resume', args)

        choice = self.team_choice(chat_id)
        selection = choice['team_selection']
        result = None
        def activate():
            nonlocal result
            result = self.teams.call(context, 'resume', args)
        try:
            run_id = self._resume_team_coordinator(team_id, explicit=True, activate=activate)
            if not run_id:
                raise ValueError('项目组状态已变化，请刷新后继续。')
        except Exception:
            if result is not None and state['status'] == 'paused' and self.teams.get(team_id)['status'] == 'active':
                self.teams.call(self.teams.context_for_chat(chat_id), 'pause', {})
            raise
        bound = state['settings'].get('team_config', {'mode': 'auto'})
        if selection is None and not choice['team_assist']:
            self._save_team_selection(chat_id, bound)
        elif selection != bound:
            self.emit(self.runs[run_id], {'type': 'status', 'text': '继续本轮原配置，新选择将在下次发送时使用。'})
        return result

    def team_http_post(self, path, body):
        if path == '/api/team/rate':
            chat = self.store.chat_header(body.get('chat_id'))
            if chat.get('origin') == 'delegation':
                raise ValueError('请从项目组主入口评分。')
            team = self.teams.get_for_chat(chat['id'])
            if not team:
                raise ValueError('此对话还没有项目组。')
            rating = self.teams.rate(team['id'], body.get('stars'), body.get('tags', []), body.get('note', ''), body.get('task_id'))
            return {'rating': rating, 'team': self._team_with_cost(self.teams.get(team['id']))}
        if path == '/api/team/presets':
            project_id = body.get('project_id') or None
            if project_id and project_id not in {p['id'] for p in self.store.projects()}:
                raise ValueError('项目不存在。')
            action = body.get('action')
            if action == 'save':
                saved = self.team_presets.save(body.get('name'), body.get('settings'), body.get('revision'), body.get('id'))
            elif action == 'remove':
                self.team_presets.remove(body.get('id'), body.get('revision'))
            else:
                raise ValueError('预设操作须为保存或移除。')
            result = self.team_presets.listing(project_id)
            if action == 'save': result['saved_id'] = saved['preset']['id']
            return result
        if path == '/api/team/selection':
            chat = self.store.chat_header(body.get('chat_id'))
            if chat.get('origin') == 'delegation':
                raise ValueError('请从项目组主入口选择配置。')
            if 'selection' not in body:
                raise ValueError('请选择项目组配置或普通模型。')
            selection = body['selection']
            with self.lock:
                if any(r['chat_id'] == chat['id'] and r['status'] == 'running' for r in self.runs.values()):
                    raise ValueError('当前对话正在生成，请等待完成后选择。')
                if selection is not None:
                    settings = self._resolve_team_selection(chat, selection)
                    selection = settings.get('team_config', {'mode': 'auto'})
                self._save_team_selection(chat['id'], selection)
            return {'selection': selection}
        if path == '/api/team/settings':
            project_id = body.get('project_id') or None
            if project_id and project_id not in {p['id'] for p in self.store.projects()}:
                raise ValueError('项目不存在。')
            settings = self.team_routes.save_settings(body.get('settings', {}), project_id)
            for identity in {r['team_id'] for r in list(self.runs.values()) if r.get('team_id') and r['status'] == 'running'
                             and (project_id is None or r.get('project_id') == project_id)}:
                state = self.teams.get(identity)
                if state['settings'].get('team_config', {}).get('mode', 'auto') != 'auto':
                    continue
                effective = self._team_effective_settings(state)
                self.teams.ensure(state['chat_id'], state['project_id'], settings=effective)
                self._watch_team_budget(identity)
            from team_routes import budget_unlimited
            return {'settings': settings, 'routes': self.team_routes.catalog(project_id),
                    'budget_unlimited': budget_unlimited(settings)}
        chat = self.store.chat_header(body.get('chat_id'))
        if chat.get('origin') == 'delegation': raise ValueError('请从项目组主入口调整工作。')
        context = self.teams.context_for_chat(chat['id'])
        if not context: raise ValueError('此对话还没有项目组，请先在模型列表选择项目组并发送目标。')
        action = body.get('action')
        if action not in ('pause', 'resume', 'cancel', 'message'):
            raise ValueError('界面只接受暂停、继续、停止或补充；验收通过工作记录完成。')
        with self.lock:
            # A concurrent event continuation may have rebound the coordinator
            # while this HTTP request waited for the launch lock.
            context = self.teams.context_for_chat(chat['id'])
            if action == 'resume':
                result = self._resume_team_from_ui(context, body.get('args', {}))
            else:
                result = self.teams.call(context, action, body.get('args', {}))
            if action == 'cancel':
                for run in list(self.runs.values()):
                    if run.get('team_id') == context['team_id'] and run['status'] == 'running':
                        self.cancel(run['id'], defer_stop=True)
        return {'result': result, 'team': self._team_with_cost(self.teams.get_for_chat(chat['id']))}
