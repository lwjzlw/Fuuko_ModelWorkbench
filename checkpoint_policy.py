"""Model-token checkpoint pressure, with explicit unknown-model history fallback."""
SOFT_PERCENT = 85
MIN_GAIN_CHARS = 4096
MIN_GAIN_TOKENS = 1024
MIN_GAIN_PERCENT = 10


def should_consider(metrics, item, output_tokens, char_limit=None, last_considered=0, *, policy=None):
    if policy is None:
        from providers import context_policy
        policy = context_policy(item, output_tokens=output_tokens)
    if policy['budget_mode'] == 'tokens':
        current = metrics['input_token_estimate']
        available = policy['available_input_tokens']
        near = available <= 0 or current * 100 >= available * SOFT_PERCENT
        growth = max(MIN_GAIN_TOKENS, available // 10)
    else:
        current = metrics['request_chars']
        available = char_limit if char_limit is not None else policy['context_chars']
        near = current * 100 >= available * SOFT_PERCENT
        growth = max(MIN_GAIN_CHARS, available // 10)
    return near and (not last_considered or current >= last_considered + growth)


def worth_replacing(before, after, *, budget_mode='tokens'):
    field = 'input_token_estimate' if budget_mode == 'tokens' else 'request_chars'
    minimum = MIN_GAIN_TOKENS if budget_mode == 'tokens' else MIN_GAIN_CHARS
    gain = before[field] - after[field]
    return gain >= minimum and gain * 100 >= before[field] * MIN_GAIN_PERCENT


def summary(before, after, reason, *, budget_mode='tokens'):
    chars = max(0, before['request_chars'] - after['request_chars'])
    tokens = max(0, before['input_token_estimate'] - after['input_token_estimate'])
    field = 'input_token_estimate' if budget_mode == 'tokens' else 'request_chars'
    gain = tokens if budget_mode == 'tokens' else chars
    return {'reason': reason, 'request_chars_before': before['request_chars'],
            'request_chars_after': after['request_chars'], 'gain_chars': chars,
            'input_tokens_before': before['input_token_estimate'],
            'input_tokens_after': after['input_token_estimate'], 'gain_tokens': tokens,
            'gain_percent': gain * 100 // max(1, before[field])}
