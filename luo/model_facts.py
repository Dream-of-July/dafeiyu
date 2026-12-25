"""Development model limits and per-million USD rates. Catalog values take precedence."""
import math
import re

_ANTHROPIC = 'https://platform.claude.com/docs/en/about-claude/pricing'
_OPENAI = 'https://developers.openai.com/api/docs/pricing'
# The day the two price pages above were read.
_CHECKED = '2026-12-25'
_UNKNOWN = (None, None, None, None)


def _gpt(name, rates):
    # Above 272,000 input tokens the whole request costs twice the input rates and 1.5 times the output rate.
    read, write, output = rates[1:]
    return (name, 1050000, 240000, rates, (272000, (rates[0]*2, read*2, write*2, output*1.5)), True, _OPENAI, _CHECKED)


# Pattern, context, compact at, (input, read, write, output), long tier, images, source, date.
MODELS = (
    (r'(?:claude-)?opus-5-[56]', 1000000, 367000, (4, .20, 5, 20), None, True, _ANTHROPIC, _CHECKED),
    (r'(?:claude-)?sonnet-5-[56]', 1000000, 367000, (2, .10, 2.5, 10), None, True, _ANTHROPIC, _CHECKED),
    (r'(?:claude-)?haiku-5-5', 1000000, 90000, (.10, .01, .125, .50),
     (100000, (.50, .05, .625, 2.50)), True, _ANTHROPIC, _CHECKED),
    _gpt(r'gpt-6\.[23]-astra', (8, .40, 10, 40)),
    _gpt(r'gpt-6-astra', (10, 1, 12.5, 50)),
    _gpt(r'gpt-6\.[12]-sol', (2, .10, 2.5, 10)),
    _gpt(r'gpt-6-sol', (2, .20, 2.5, 10)),
    _gpt(r'gpt-6\.1-terra', (1, .05, 1.25, 5)),
    _gpt(r'gpt-6-luna', (.10, .01, .125, .50)),
    (r'gpt-6(?:[.-][a-z0-9-]+)?', 1050000, 240000, _UNKNOWN, None, True, _OPENAI, _CHECKED),
    (r'deepseek[-\w.]*', None, None, _UNKNOWN, None, None, 'https://api-docs.deepseek.com/quick_start/pricing', _CHECKED),
    (r'openrouter[-\w.]*', None, None, _UNKNOWN, None, None, 'https://openrouter.ai/docs/api-reference/models/get-models', _CHECKED),
    (r'gemini[-\w.]*', None, None, _UNKNOWN, None, None, 'https://ai.google.dev/gemini-api/docs/models', _CHECKED),
)


def _positive(row, *keys):
    for key in keys:
        value = row.get(key)
        if type(value) is int and 0 < value <= 10**9:
            return value


def _rate(value):
    if type(value) not in (int, float, str):
        return None
    try:
        price = float(value) * 1e6  # OpenRouter publishes USD per token.
        if math.isfinite(price) and 0 <= price <= 1e9:
            return price
    except (ValueError, OverflowError):
        pass


def catalog_entry(row):
    """Keep only model limits, capabilities and unit prices, never arbitrary provider metadata."""
    if not isinstance(row, dict):
        return {}
    limits = dict(context=_positive(row, 'max_input_tokens', 'context_window', 'context_length',
                                    'inputTokenLimit', 'max_context_window', 'context'),
                  compact_at=_positive(row, 'auto_compact_token_limit', 'compact_at'))
    architecture = row.get('architecture')
    modalities = (architecture if isinstance(architecture, dict) else row).get('input_modalities')
    if isinstance(modalities, list):
        limits['images'] = 'image' in modalities
    capabilities = row.get('capabilities')
    image = capabilities.get('image_input') if isinstance(capabilities, dict) else None
    supported = image.get('supported') if isinstance(image, dict) else row.get('images')
    if type(supported) is bool:
        limits['images'] = supported
    pricing = row.get('pricing')
    if isinstance(pricing, dict):
        limits['pricing'] = {k: float(pricing[k]) for k in ('prompt','input_cache_read','input_cache_write','completion')
                             if _rate(pricing.get(k)) is not None}
    return {k: v for k, v in limits.items() if v is not None}


def _lookup(name, entry, prompt=0):
    context, compact, rates, images = None, None, _UNKNOWN, None
    for pattern, size, threshold, prices, tier, vision, _, _ in MODELS:
        if re.fullmatch(pattern + r'(?:-\d{4}-?\d{2}-?\d{2})?', name):
            context, compact, images = size, threshold, vision
            rates = tier[1] if tier and prompt > tier[0] else prices
            break
    row = catalog_entry(entry)
    context = row.get('context') or context or 128000
    compact = row.get('compact_at') or compact
    if not compact or compact >= context:
        compact = max(1, min(context * 4 // 5, 240000))
    if isinstance(row.get('images'), bool):
        images = row['images']
    pricing = row.get('pricing')
    if isinstance(pricing, dict) and pricing:
        rates = tuple(_rate(pricing.get(k)) for k in ('prompt','input_cache_read','input_cache_write','completion'))
    return context, compact, images, rates


def output_price(name):
    """Base output USD per million tokens, from the local table only."""
    return _lookup(name, None)[3][3]


def facts(name, entry=None):
    context, compact, images, rates = _lookup(name, entry)
    return dict(context=context, compact_at=compact, images=images,
                priced=rates[0] is not None and rates[3] is not None)


def cost(name, prompt, cached, cache_write, output, entry=None):
    """Prompt includes reads and writes. Price only categories actually consumed."""
    if not prompt or cached + cache_write > prompt:
        return None
    rates = _lookup(name, entry, prompt)[3]
    total = 0.
    for count, rate in zip((prompt-cached-cache_write, cached, cache_write, output), rates):
        if count:
            if rate is None:
                return None
            total += count * rate
    return total / 1e6
