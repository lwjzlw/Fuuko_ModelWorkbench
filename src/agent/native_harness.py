"""Local-only working methods for an ordinary MW native turn.

Profiles change advice and timing, never who may run a tool, its permissions,
the budget, user rules or the upstream provider's wire options.
"""
DEFAULTS = {'style': 'balanced', 'steering': 'immediate',
            'verification': 'targeted', 'readback': 'adaptive'}
CLASSIC = {'style': 'classic', 'steering': 'next_step',
           'verification': 'classic', 'readback': 'classic'}
CHOICES = {'style': ('balanced', 'autonomous', 'guided', 'classic'),
           'steering': ('immediate', 'next_step'),
           'verification': ('targeted', 'off', 'classic'),
           'readback': ('adaptive', 'advisory', 'classic')}


def policy_for(request):
    if request.get('team_context') or request.get('delegation_depth'):
        return CLASSIC.copy()
    raw = request.get('native_harness')
    if not isinstance(raw, dict):
        return DEFAULTS.copy()
    return {key: raw[key] if raw.get(key) in allowed else DEFAULTS[key]
            for key, allowed in CHOICES.items()}


def method_for(request):
    style = policy_for(request)['style']
    if request.get('mode') not in ('read', 'full') or style == 'classic':
        return ''
    if style == 'autonomous':
        return '\n围绕用户最终用途自主安排步骤。沿用已确认的选择，纠正后保留未变要求，按实际成果核验。'
    text = ('\n先判断用户要拿成果做什么。区分明确要求和临时假设，先查已有决定，低代价、可逆的细节自行推进。'
            '收到补充时只替换冲突项，保留已满足的要求。交付前从实际使用入口核对关键结果和未变要求，说明仍未验证的部分。')
    if style == 'guided':
        text += ('\n多步工作把目标拆为可检查的结果，每步先看实际工具输出，再决定下一步。'
                 '检查容易漏掉的条件和失败反例，遇到失败先定位原因，换方法后复查受影响部分。'
                 '只有动作完成且证据支持时才报告成功。简单任务直接完成。')
    return text


def question_hint(request):
    """Only the interactive schema can grant an ask_user entry point."""
    style = policy_for(request)['style']
    if request.get('mode') not in ('read', 'full') or style == 'classic':
        return ''
    if style == 'autonomous':
        return '\n仅在缺少关键决定或授权时用 ask_user。'
    return ('\nask_user 会暂停本轮。需要授权、缺少无法查明的关键信息或选错将导致大幅返工时，'
            '先做不依赖答案的工作，再集中说明取舍和建议。已回答的选择连同原问题核对，避免重复询问。')
