"""Model limits and per-million USD rates. Catalog values take precedence."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import math
import re

_ANTHROPIC = 'https://platform.claude.com/docs/en/about-claude/pricing'
_OPENAI = 'https://developers.openai.com/api/docs/pricing'
_DEEPSEEK = 'https://api-docs.deepseek.com/quick_start/pricing'
# 国办发明电〔2026〕10号, checked 2026-12-29. Weekends always off, including makeup days.
_HOLIDAYS = {2026: set(), 2027: {101, 205, *range(208, 213), 405, 503, 504, 505, 609,
                                 915, 1001, *range(1004, 1008)}}
_BEIJING = timezone(timedelta(hours=8))
# The day the original two price pages above were read.
_CHECKED = '2026-12-25'
_UNKNOWN = (None, None, None, None)


def _gpt(name, rates):
    # Above 272,000 input tokens the whole request costs twice the input rates and 1.5 times the output rate.
    read, write, output = rates[1:]
    return (name, 1050000, 240000, rates, (272000, (rates[0]*2, read*2, write*2, round(output*1.5, 8))), True, _OPENAI,
            '2026-12-29' if name.startswith('gpt-5') else _CHECKED)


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
    _gpt(r'gpt-5\.6-sol', (5, .5, 5, 30)),
    _gpt(r'gpt-5\.6-terra', (2, .2, 2, 12)),
    _gpt(r'gpt-5\.6-luna', (.2, .02, .2, 1.2)),
    _gpt(r'gpt-5\.4', (2.5, .25, 2.5, 15)),
    *((re.escape(name), None, None, (price, read, price, out), None, None, _OPENAI, '2026-12-29')
      for name, price, read, out in (
          ('gpt-5.4-mini', .75, .075, 4.5), ('gpt-5.4-nano', .2, .02, 1.25),
          ('gpt-5.2', 1.75, .175, 14), ('gpt-5.1', 1.25, .125, 10),
          ('gpt-4.1', 2, .5, 8), ('gpt-4.1-mini', .4, .1, 1.6),
          ('gpt-4o', 2.5, 1.25, 10), ('gpt-4o-mini', .15, .075, .6))),
    (r'deepseek-(?:flash|v4-flash(?:-vision-exp)?)', 1000000, None, (.15, .003, 0, .6),
     None, None, _DEEPSEEK, '2026-12-29'),
    (r'deepseek-v4-pro', 1000000, None, (.66, .022, 0, 1.98), None, None, _DEEPSEEK, '2026-12-29'),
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


def _period(at):
    if at.weekday() >= 5:
        return 'off'
    if at.year not in _HOLIDAYS or at.year == 2026 and at.month * 100 + at.day < 1229:
        return 'peak'
    if at.month * 100 + at.day in _HOLIDAYS[at.year]:
        return 'off'
    return 'peak' if 9 <= at.hour < 12 or 14 <= at.hour < 18 else 'off'


def rate(name, start, end=None):
    """UTC seconds in and out. Visit every transition, including peaks between two off times."""
    if not name.startswith('deepseek-') or output_price(name) is None:
        return None
    at = datetime.fromtimestamp(start, _BEIJING)
    period = _period(at)
    day = at.replace(hour=0, minute=0, second=0, microsecond=0)
    while True:
        for hour in (0, 9, 12, 14, 18):
            edge = day.replace(hour=hour)
            if edge > at and _period(edge) != period:
                until = int(edge.timestamp())
                if end is not None and end >= until:
                    period = 'peak'
                return dict(model=name, period=period, until=until)
        day += timedelta(days=1)


def cache_price_estimated(name, prompt, cached, cache_write, entry=None):
    rates = _lookup(name, entry, prompt)[3]
    return bool(cached and rates[1] is None or cache_write and rates[2] is None)


def micro_cost(name, prompt, cached, cache_write, output, entry=None, *, start=None, end=None,
               ttl='5m', hour_write=None):
    """Exact microdollars before rounding. Prompt includes reads and writes."""
    if not prompt or cached + cache_write > prompt or min(cached, cache_write, output) < 0:
        return None
    rates = _lookup(name, entry, prompt)[3]
    # A catalog may omit cache prices while providing both ordinary rates.
    rates = (rates[0], rates[0] if rates[1] is None else rates[1],
             rates[0] if rates[2] is None else rates[2], rates[3])
    catalog = catalog_entry(entry).get('pricing')
    factor = 1
    if not catalog and name.startswith('deepseek-'):
        if start is None or not (band := rate(name, start, end)):
            return None
        factor = 2 if band['period'] == 'peak' else 1
    total = Decimal(0)
    for count, price in zip((prompt-cached-cache_write, cached, cache_write, output), rates):
        if count:
            if price is None:
                return None
            total += count * Decimal(str(price))
    if cache_write and not catalog and not name.startswith(('gpt-', 'deepseek-')):
        hours = (cache_write if ttl == '1h' else 0) if hour_write is None else hour_write
        if not 0 <= hours <= cache_write:
            return None
        total += hours * (2 * Decimal(str(rates[0])) - Decimal(str(rates[2])))
    return total * factor


def cost(name, prompt, cached, cache_write, output, entry=None, **options):
    if not options and (catalog_entry(entry).get('pricing') or not name.startswith(('gpt-4', 'gpt-5'))):
        return development_cost(name, prompt, cached, cache_write, output, entry)
    total = micro_cost(name, prompt, cached, cache_write, output, entry, **options)
    return None if total is None else float(total / 1000000)


def development_cost(name, prompt, cached, cache_write, output, entry=None):
    """Keep the original development ledger rates, eligibility and float arithmetic."""
    if not catalog_entry(entry).get('pricing') and name.startswith(('deepseek-', 'gpt-4', 'gpt-5')):
        return None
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
