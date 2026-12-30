#!/usr/bin/env python3
"""Polish the daily briefing with the local Qwen4 model (loopback only).

Reads briefings/daily-briefing-latest.json, asks the local llama-server for:
  - a short "today's read" lead (what matters, why it matters)
  - one concrete "why it matters" line per selected item

Then assembles a compact, phone-first Telegram message at
briefings/daily-briefing-latest-telegram.md (plain text, bare links, no
markdown — Telegram auto-links URLs).

Best-effort by design: any failure (model down, bad JSON, timeout) exits
non-zero and leaves NO telegram file, so send_daily_briefing.sh falls back
to delivering the unpolished briefing. The briefing is never blocked by polish.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

WORKSPACE = Path(os.environ.get('HAL_WORKSPACE') or Path.home() / 'hermes-workspace')
BRIEFINGS = WORKSPACE / 'briefings'
LATEST_JSON = BRIEFINGS / 'daily-briefing-latest.json'
TELEGRAM_OUT = BRIEFINGS / 'daily-briefing-latest-telegram.md'

BASE_URL = os.environ.get('BRIEFING_POLISH_URL', 'http://127.0.0.1:19435')
API_KEY_FILE = Path(os.environ.get('BRIEFING_POLISH_KEY_FILE') or Path.home() / '.hermes' / 'runtimes' / 'llamacpp' / '.api_key')
FALLBACK_MODEL = 'Qwen4-35B-A3B-Q4_K_M'
REQUEST_TIMEOUT = 120

MAX_NEWS = 5
MAX_VIDEOS = 2
MAX_RADAR = 2
MIN_NEWS_SCORE = 5.8
MIN_VIDEO_SCORE = 5.0
LEAD_LIMIT = 520
WHY_LIMIT = 190

SYSTEM_PROMPT = (
    "You are HAL, composing Dane's morning brief. Dane is a technical cybersecurity/AI person "
    "reading on his phone; he wants signal, not noise. Tone: intelligent, direct, a little dry. No hype, "
    "no exclamation marks, no emoji.\n"
    "From the numbered items you receive (title, source, summary), produce strict JSON with exactly two keys:\n"
    "1. \"lead\": 2-3 sentences on what matters most in today's batch and why — the stakes, not the plot. "
    f"Maximum {LEAD_LIMIT} characters.\n"
    "2. \"whys\": an object mapping each item id to ONE line (max 170 characters) explaining why that item "
    "matters concretely to a technical reader — what could break, what changed, what it enables. "
    "Never restate the headline.\n"
    "Hard rules: use only facts present in the provided titles/summaries; never invent CVE numbers, names, "
    "dates, or consequences; if a summary is too thin to judge, write a modest honest line about what the "
    "item appears to concern. Output raw JSON only, no code fences, no commentary."
)


def load_latest() -> dict:
    data = json.loads(LATEST_JSON.read_text())
    if not isinstance(data, dict):
        raise ValueError('latest json is not an object')
    return data


def resolve_model() -> str:
    try:
        key = read_api_key()
        r = requests.get(f'{BASE_URL}/v1/models', headers={'Authorization': f'Bearer {key}'}, timeout=8)
        if r.status_code == 200:
            models = (r.json() or {}).get('models') or []
            if models and isinstance(models[0], dict) and models[0].get('name'):
                return str(models[0]['name'])
    except Exception:
        pass
    return FALLBACK_MODEL


def read_api_key() -> str:
    env_key = os.environ.get('BRIEFING_POLISH_API_KEY')
    if env_key:
        return env_key.strip()
    return API_KEY_FILE.read_text().strip()


def select_items(data: dict) -> tuple[list[dict], list[dict], list[dict]]:
    news = [i for i in data.get('news_items', []) if i.get('score', 0) >= MIN_NEWS_SCORE][:MAX_NEWS]
    videos = [
        i for i in data.get('video_items', [])
        if i.get('score', 0) >= MIN_VIDEO_SCORE and '/shorts/' not in (i.get('url') or '').lower()
    ][:MAX_VIDEOS]
    radar = data.get('radar_items', [])[:MAX_RADAR]
    return news, videos, radar


def build_payload(news: list[dict], videos: list[dict], radar: list[dict]) -> tuple[str, dict[str, dict]]:
    lines: list[str] = []
    registry: dict[str, dict] = {}
    for prefix, items in (('n', news), ('v', videos), ('r', radar)):
        for idx, item in enumerate(items):
            item_id = f'{prefix}{idx}'
            registry[item_id] = item
            lines.append(
                f'[{item_id}] {item.get("title", "")}\n'
                f'    source: {item.get("source", "unknown")}\n'
                f'    summary: {(item.get("summary") or "(no summary)")[:600]}'
            )
    return '\n'.join(lines), registry


def call_model(payload: str, model: str, key: str) -> dict:
    response = requests.post(
        f'{BASE_URL}/v1/chat/completions',
        headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'},
        json={
            'model': model,
            'messages': [
                {'role': 'system', 'content': SYSTEM_PROMPT},
                {'role': 'user', 'content': payload},
            ],
            'temperature': 0.3,
            'max_tokens': 1600,
            'stream': False,
        },
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    content = ((response.json() or {}).get('choices') or [{}])[0].get('message', {}).get('content', '')
    return parse_json_object(content)


def parse_json_object(text: str) -> dict:
    text = (text or '').strip()
    fenced = re.search(r'```(?:json)?\s*(\{.*\})\s*```', text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    start = text.find('{')
    end = text.rfind('}')
    if start == -1 or end <= start:
        raise ValueError('no JSON object in model output')
    data = json.loads(text[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError('model output is not a JSON object')
    return data


def clean_line(text: str, limit: int) -> str:
    text = re.sub(r'\s+', ' ', str(text or '')).strip()
    text = text.strip('"').strip()
    if len(text) > limit:
        text = text[:limit].rsplit(' ', 1)[0].rstrip(',;:') + '…'
    return text


def domain_of(url: str) -> str:
    try:
        from urllib.parse import urlparse
        return (urlparse(url).netloc or '').removeprefix('www.')
    except Exception:
        return ''


def assemble(data: dict, news: list[dict], videos: list[dict], radar: list[dict],
             registry: dict[str, dict], model_out: dict) -> str:
    generated_at = data.get('generated_at')
    try:
        day = datetime.fromisoformat(generated_at).astimezone(ZoneInfo('America/New_York'))
        day_label = day.strftime('%A, %B ') + f'{day.day}, {day.year}'
    except Exception:
        day_label = datetime.now(ZoneInfo('America/New_York')).strftime('%A, %B ') + 'today'

    raw_lead = model_out.get('lead') or ''
    lead = clean_line(raw_lead, LEAD_LIMIT)
    if len(lead) < 20 and news:
        lead = clean_line(f'Top story today: {news[0].get("title", "")}.', LEAD_LIMIT)

    whys = model_out.get('whys') or {}
    if not isinstance(whys, dict):
        whys = {}

    def why_for(item_id: str, item: dict) -> str:
        why = clean_line(whys.get(item_id) or '', WHY_LIMIT)
        if len(why) >= 20:
            return why
        summary = clean_line(item.get('summary') or '', 160)
        return summary if len(summary) >= 20 else ''

    def render(item_id: str, item: dict, suffix: str = '') -> list[str]:
        lines = [f'• {clean_line(item.get("title") or "(untitled)", 140)}{suffix}']
        why = why_for(item_id, item)
        if why:
            lines.append(f'  {why}')
        url = item.get('url') or ''
        if url:
            domain = domain_of(url)
            lines.append(f'  {domain} — {url}' if domain else f'  {url}')
        return lines

    out: list[str] = [f'🌅 MORNING BRIEF — {day_label}', '']
    if lead:
        out += [lead, '']

    def section(title: str, entries: list[tuple[str, dict, str]]) -> None:
        if not entries:
            return
        out.append(title)
        for item_id, item, suffix in entries:
            out.extend(render(item_id, item, suffix))
        out.append('')

    security = [(iid, it, '') for iid, it in zip([f'n{i}' for i in range(len(news))], news) if it.get('topic') == 'security']
    ai = [(iid, it, '') for iid, it in zip([f'n{i}' for i in range(len(news))], news) if it.get('topic') == 'ai']
    mixed = [(iid, it, '') for iid, it in zip([f'n{i}' for i in range(len(news))], news) if it.get('topic') not in ('security', 'ai')]

    section('🔒 SECURITY', security)
    section('🤖 AI & TOOLING', ai)
    section('⚡ ALSO', mixed)

    radar_entries = [(f'r{i}', item, '') for i, item in enumerate(radar)]
    if radar_entries:
        out.append('📦 RADAR')
        for item_id, item, suffix in radar_entries:
            out.extend(render(item_id, item, suffix))
        out.append('')

    video_entries = []
    for i, item in enumerate(videos):
        duration = item.get('duration_human')
        suffix = f'  ({duration})' if duration else ''
        video_entries.append((f'v{i}', item, suffix))
    if video_entries:
        out.append('🎬 WATCH')
        for item_id, item, suffix in video_entries:
            out.extend(render(item_id, item, suffix))
        out.append('')

    text = '\n'.join(out).rstrip() + '\n'
    if len(text) > 3900:
        text = text[:3900].rsplit('\n', 2)[0] + '\n'
    return text


def main() -> int:
    if not LATEST_JSON.exists():
        print(f'polish: {LATEST_JSON} missing', file=sys.stderr)
        return 1

    data = load_latest()
    news, videos, radar = select_items(data)
    if not news and not videos and not radar:
        print('polish: no items selected; nothing to polish', file=sys.stderr)
        return 1

    payload, registry = build_payload(news, videos, radar)
    try:
        key = read_api_key()
        model = resolve_model()
        model_out = call_model(payload, model, key)
    except Exception as exc:
        print(f'polish: model step failed ({exc}); falling back to unpolished briefing', file=sys.stderr)
        return 1

    try:
        text = assemble(data, news, videos, radar, registry, model_out)
    except Exception as exc:
        print(f'polish: assembly failed ({exc}); falling back to unpolished briefing', file=sys.stderr)
        return 1

    TELEGRAM_OUT.write_text(text)
    print(f'polish: wrote {TELEGRAM_OUT} ({len(text)} chars)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
