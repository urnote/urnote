"""Urnote ↔ Anki note type and ID mapping."""

import hashlib

# Stable model/deck IDs derived once; do not change after first export.
URNOTE_MODEL_ID = 1607392319
URNOTE_DECK_ID = 2059400110

FIELD_URNOTE_ID = 'UrnoteId'
FIELD_FRONT = 'Front'
FIELD_BACK = 'Back'
FIELD_DETAIL = 'Detail'
FIELD_SOURCE = 'Source'


def urnote_guid(urnote_id: int) -> str:
    """Stable Anki note GUID keyed by urnote ReviewRecord id."""
    digest = hashlib.sha1(
        'urnote:{}'.format(urnote_id).encode('utf-8')
    ).hexdigest()
    return digest[:10]


def build_model():
    import genanki
    return genanki.Model(
        URNOTE_MODEL_ID,
        'Urnote QA',
        fields=[
            {'name': FIELD_FRONT},
            {'name': FIELD_BACK},
            {'name': FIELD_DETAIL},
            {'name': FIELD_URNOTE_ID},
            {'name': FIELD_SOURCE},
        ],
        templates=[
            {
                'name': 'Card 1',
                'qfmt': (
                    '<div class="front">{{Front}}</div>'
                    '<div class="meta">#{{UrnoteId}}</div>'
                ),
                'afmt': (
                    '{{FrontSide}}<hr id="answer">'
                    '<div class="back">{{Back}}</div>'
                    '{{#Detail}}'
                    '<hr><div class="detail">{{Detail}}</div>'
                    '{{/Detail}}'
                    '<div class="meta">{{Source}} · #{{UrnoteId}}</div>'
                ),
            },
        ],
        css=(
            '.card { font-family: -apple-system, BlinkMacSystemFont, '
            '"Segoe UI", sans-serif; font-size: 18px; '
            'text-align: left; color: #222; background: #fafafa; '
            'padding: 16px; line-height: 1.5; white-space: pre-wrap; }'
            '.front { font-weight: 600; font-size: 20px; }'
            '.back { margin-top: 8px; }'
            '.detail { color: #555; font-size: 15px; }'
            '.meta { margin-top: 12px; color: #888; font-size: 12px; }'
        ),
    )
