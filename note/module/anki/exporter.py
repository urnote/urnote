"""Export Urnote QAs to Anki .apkg or push via AnkiConnect."""

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from note.module.anki.collector import AnkiCardCollector, AnkiCardPayload
from note.module.anki.model import (
    FIELD_BACK,
    FIELD_DETAIL,
    FIELD_FRONT,
    FIELD_SOURCE,
    FIELD_URNOTE_ID,
    URNOTE_DECK_ID,
    build_model,
    urnote_guid,
)
from note.module.element import QAState


@dataclass
class ExportOptions:
    output: str = 'urnote-sample.apkg'
    deck_name: str = 'Urnote::Sample'
    limit: int = 10
    pattern: Optional[str] = None
    from_task: bool = True
    only_due: bool = True
    prefer_with_detail: bool = True


@dataclass
class ExportResult:
    count: int
    path: Optional[str]
    cards: List[AnkiCardPayload]
    mode: str  # 'apkg' | 'anki_connect'


class AnkiExporter:
    def __init__(self, workspace_manger, get_content_handler):
        self._collector = AnkiCardCollector(
            workspace_manger, get_content_handler
        )

    def collect(self, options: ExportOptions) -> List[AnkiCardPayload]:
        states = None
        if options.only_due:
            states = (QAState.NEED_REVIEWED,)
        return self._collector.collect(
            from_task=options.from_task,
            pattern=options.pattern,
            states=states,
            limit=options.limit,
            prefer_with_detail=options.prefer_with_detail,
        )

    def export_apkg(
            self, options: ExportOptions
    ) -> ExportResult:
        try:
            import genanki
        except ImportError as exc:
            raise RuntimeError(
                '缺少 genanki，请用仓库 .venv 运行，或 pip install genanki'
            ) from exc
        cards = self.collect(options)
        model = build_model()
        deck = genanki.Deck(URNOTE_DECK_ID, options.deck_name)

        for card in cards:
            note = genanki.Note(
                model=model,
                fields=[
                    card.front,
                    card.back,
                    card.detail,
                    str(card.urnote_id),
                    card.source,
                ],
                guid=urnote_guid(card.urnote_id),
                tags=['urnote', 'sample'],
            )
            deck.add_note(note)

        output = os.path.abspath(options.output)
        parent = os.path.dirname(output)
        if parent:
            os.makedirs(parent, exist_ok=True)
        genanki.Package(deck).write_to_file(output)
        return ExportResult(
            count=len(cards), path=output, cards=cards, mode='apkg'
        )

    def push_anki_connect(
            self,
            options: ExportOptions,
            host: str = 'http://127.0.0.1:8765',
    ) -> ExportResult:
        cards = self.collect(options)
        client = AnkiConnectClient(host)
        client.ensure_deck(options.deck_name)
        client.ensure_model()
        client.upsert_notes_bulk(options.deck_name, cards)
        return ExportResult(
            count=len(cards), path=None, cards=cards, mode='anki_connect'
        )


class AnkiConnectClient:
    def __init__(self, host: str = 'http://127.0.0.1:8765', timeout=120):
        self.host = host.rstrip('/')
        self.timeout = timeout

    def invoke(self, action, **params):
        payload = json.dumps(
            {'action': action, 'version': 6, 'params': params}
        ).encode('utf-8')
        req = urllib.request.Request(
            self.host,
            data=payload,
            headers={'Content-Type': 'application/json'},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode('utf-8'))
        except urllib.error.URLError as exc:
            raise RuntimeError(
                '无法连接 AnkiConnect（{}）: {}。'
                '请先打开 Anki 并安装 AnkiConnect 插件。'.format(
                    self.host, exc
                )
            ) from exc
        if data.get('error'):
            raise RuntimeError('AnkiConnect error: {}'.format(data['error']))
        return data.get('result')

    def ensure_deck(self, deck_name: str):
        self.invoke('createDeck', deck=deck_name)

    def ensure_model(self):
        names = self.invoke('modelNames') or []
        if 'Urnote QA' in names:
            return
        self.invoke(
            'createModel',
            modelName='Urnote QA',
            inOrderFields=[
                FIELD_FRONT,
                FIELD_BACK,
                FIELD_DETAIL,
                FIELD_URNOTE_ID,
                FIELD_SOURCE,
            ],
            css=(
                '.card { font-family: -apple-system, BlinkMacSystemFont, '
                '"Segoe UI", sans-serif; font-size: 18px; '
                'text-align: left; color: #222; background: #fafafa; '
                'padding: 16px; line-height: 1.5; white-space: pre-wrap; }'
                '.front { font-weight: 600; font-size: 20px; }'
                '.detail { color: #555; font-size: 15px; }'
                '.meta { margin-top: 12px; color: #888; font-size: 12px; }'
            ),
            cardTemplates=[
                {
                    'Name': 'Card 1',
                    'Front': (
                        '<div class="front">{{Front}}</div>'
                        '<div class="meta">#{{UrnoteId}}</div>'
                    ),
                    'Back': (
                        '{{FrontSide}}<hr id="answer">'
                        '<div class="back">{{Back}}</div>'
                        '{{#Detail}}'
                        '<hr><div class="detail">{{Detail}}</div>'
                        '{{/Detail}}'
                        '<div class="meta">{{Source}} · #{{UrnoteId}}</div>'
                    ),
                }
            ],
        )

    def load_urnote_note_map(self) -> Dict[int, int]:
        """UrnoteId -> Anki noteId."""
        note_ids = self.invoke(
            'findNotes', query='{}:*'.format(FIELD_URNOTE_ID)
        ) or []
        mapping = {}
        for i in range(0, len(note_ids), 100):
            batch = note_ids[i:i + 100]
            infos = self.invoke('notesInfo', notes=batch) or []
            for info in infos:
                raw = ((info.get('fields') or {}).get(FIELD_URNOTE_ID) or
                       {}).get('value')
                if raw and str(raw).isdigit():
                    mapping[int(raw)] = info['noteId']
        return mapping

    @staticmethod
    def _fields_from_card(card: AnkiCardPayload) -> dict:
        return {
            FIELD_FRONT: card.front,
            FIELD_BACK: card.back,
            FIELD_DETAIL: card.detail,
            FIELD_URNOTE_ID: str(card.urnote_id),
            FIELD_SOURCE: card.source,
        }

    def upsert_note(self, deck_name: str, card: AnkiCardPayload,
                    note_map: Optional[Dict[int, int]] = None):
        self.upsert_notes_bulk(deck_name, [card], note_map=note_map)

    def upsert_notes_bulk(
            self,
            deck_name: str,
            cards: List[AnkiCardPayload],
            note_map: Optional[Dict[int, int]] = None,
    ) -> Tuple[int, int, List[str]]:
        """
        Fast upsert. Returns (updated, created, errors).
        - 先拉齐 UrnoteId 映射，避免每张卡 findNotes
        - 允许 Front 重复（不同 id 可能同题干）；关联键永远是 UrnoteId
        """
        if note_map is None:
            note_map = self.load_urnote_note_map()

        updated = 0
        created = 0
        errors = []
        to_add = []
        touch_note_ids = []

        for card in cards:
            fields = self._fields_from_card(card)
            note_id = note_map.get(card.urnote_id)
            if note_id:
                try:
                    self.invoke(
                        'updateNoteFields',
                        note={'id': note_id, 'fields': fields},
                    )
                    updated += 1
                    touch_note_ids.append(note_id)
                except RuntimeError as exc:
                    errors.append('#{} update: {}'.format(
                        card.urnote_id, exc
                    ))
            else:
                to_add.append((card, fields))

        # 批量新增；允许 duplicate Front
        for i in range(0, len(to_add), 50):
            batch = to_add[i:i + 50]
            notes = [
                {
                    'deckName': deck_name,
                    'modelName': 'Urnote QA',
                    'fields': fields,
                    'tags': ['urnote'],
                    'options': {
                        'allowDuplicate': True,
                        'duplicateScope': 'collection',
                    },
                }
                for _, fields in batch
            ]
            try:
                result = self.invoke('addNotes', notes=notes) or []
            except RuntimeError as exc:
                # 整批失败则逐条兜底
                result = []
                for card, fields in batch:
                    try:
                        nid = self.invoke(
                            'addNote',
                            note={
                                'deckName': deck_name,
                                'modelName': 'Urnote QA',
                                'fields': fields,
                                'tags': ['urnote'],
                                'options': {
                                    'allowDuplicate': True,
                                    'duplicateScope': 'collection',
                                },
                            },
                        )
                        result.append(nid)
                    except RuntimeError as one_exc:
                        # 仍失败：按 Front 找已有卡再 update（旧重复策略残留）
                        try:
                            found = self.invoke(
                                'findNotes',
                                query='deck:"{}" Front:"{}"'.format(
                                    deck_name,
                                    fields[FIELD_FRONT].replace('"', '\\"')[:80],
                                ),
                            ) or []
                            if not found:
                                found = self.invoke(
                                    'findNotes',
                                    query='{}:{}'.format(
                                        FIELD_URNOTE_ID, card.urnote_id
                                    ),
                                ) or []
                            if found:
                                self.invoke(
                                    'updateNoteFields',
                                    note={
                                        'id': found[0],
                                        'fields': fields,
                                    },
                                )
                                # 记成已存在，下面统一按 update 统计
                                note_map[card.urnote_id] = found[0]
                                result.append(('update', found[0]))
                            else:
                                errors.append('#{} add: {}'.format(
                                    card.urnote_id, one_exc
                                ))
                                result.append(None)
                        except RuntimeError as exc2:
                            errors.append('#{} add: {}'.format(
                                card.urnote_id, exc2
                            ))
                            result.append(None)

            for (card, _), note_id in zip(batch, result):
                if note_id is None:
                    continue
                if isinstance(note_id, tuple):
                    _, real_id = note_id
                    note_map[card.urnote_id] = real_id
                    updated += 1
                    touch_note_ids.append(real_id)
                else:
                    note_map[card.urnote_id] = note_id
                    created += 1
                    touch_note_ids.append(note_id)

        # 统一挪到目标牌组
        if touch_note_ids:
            card_ids = []
            for i in range(0, len(touch_note_ids), 100):
                batch = touch_note_ids[i:i + 100]
                query = ' or '.join('nid:{}'.format(n) for n in batch)
                card_ids.extend(
                    self.invoke('findCards', query=query) or []
                )
            if card_ids:
                self.invoke(
                    'changeDeck', cards=card_ids, deck=deck_name
                )

        # MD 📕 ↔ Anki 挂起
        self.sync_suspend_flags(cards, note_map)

        return updated, created, errors

    def sync_suspend_flags(
            self,
            cards: List[AnkiCardPayload],
            note_map: Dict[int, int],
    ):
        """PAUSED → suspend；其它状态 → unsuspend。"""
        want_pause = {}
        for card in cards:
            note_id = note_map.get(card.urnote_id)
            if not note_id:
                continue
            want_pause[note_id] = (card.state == 'PAUSED')
        if not want_pause:
            return
        # 一次取出相关卡片
        note_ids = list(want_pause.keys())
        card_ids = []
        for i in range(0, len(note_ids), 80):
            batch = note_ids[i:i + 80]
            query = ' or '.join('nid:{}'.format(n) for n in batch)
            card_ids.extend(self.invoke('findCards', query=query) or [])
        if not card_ids:
            return
        suspend_ids = []
        unsuspend_ids = []
        for i in range(0, len(card_ids), 100):
            infos = self.invoke(
                'cardsInfo', cards=card_ids[i:i + 100]
            ) or []
            for info in infos:
                note_id = info.get('note')
                cid = info.get('cardId')
                if note_id not in want_pause:
                    continue
                if want_pause[note_id]:
                    suspend_ids.append(cid)
                else:
                    unsuspend_ids.append(cid)
        if suspend_ids:
            self.invoke('suspend', cards=suspend_ids)
        if unsuspend_ids:
            self.invoke('unsuspend', cards=unsuspend_ids)

    def list_suspended_urnote_ids(
            self, deck_name: str, note_map: Dict[int, int]
    ) -> set:
        """牌组内已挂起卡片对应的 UrnoteId 集合。"""
        card_ids = self.invoke(
            'findCards',
            query='deck:"{}" is:suspended'.format(deck_name),
        ) or []
        if not card_ids:
            return set()
        id_by_note = {nid: uid for uid, nid in note_map.items()}
        found = set()
        for i in range(0, len(card_ids), 100):
            infos = self.invoke(
                'cardsInfo', cards=card_ids[i:i + 100]
            ) or []
            for info in infos:
                uid = id_by_note.get(info.get('note'))
                if uid is not None:
                    found.add(uid)
                else:
                    # note_map 可能尚未包含：从字段读
                    note_id = info.get('note')
                    ninfo = self.invoke(
                        'notesInfo', notes=[note_id]
                    ) or []
                    if not ninfo:
                        continue
                    raw = ((ninfo[0].get('fields') or {})
                           .get(FIELD_URNOTE_ID) or {}).get('value')
                    if raw and str(raw).isdigit():
                        found.add(int(raw))
        return found

    def apply_deck_study_defaults(
            self,
            deck_name: str,
            new_per_day: Optional[int] = None,
    ) -> str:
        """
        调整牌组学习选项：先复习再新卡；新卡顺序出且按 due 升序抓取。
        若仍挂在「系统默认」上，会克隆专用选项组，避免被其它牌组/手机同步改乱。
        """
        cfg = self.invoke('getDeckConfig', deck=deck_name)
        if not isinstance(cfg, dict):
            return ''
        changed = []
        # 不要和「系统默认」共用：否则 UI/AnkiDroid 一改默认就变成随机/降序
        conf_name = (cfg.get('name') or '')
        if conf_name in ('Default', '系统默认') or cfg.get('id') == 1:
            try:
                new_id = self.invoke(
                    'cloneDeckConfigId',
                    name=deck_name,
                    cloneFrom=cfg['id'],
                )
                self.invoke(
                    'setDeckConfigId',
                    decks=[deck_name],
                    configId=new_id,
                )
                cfg = self.invoke('getDeckConfig', deck=deck_name)
                changed.append('独立选项组={}'.format(cfg.get('name')))
            except RuntimeError:
                pass

        new_cfg = dict(cfg.get('new') or {})
        if cfg.get('newMix') != 0:
            changed.append('newMix=先复习')
        cfg['newMix'] = 0
        if new_cfg.get('order') != 0:
            changed.append('new.order=顺序(原={})'.format(new_cfg.get('order')))
        new_cfg['order'] = 0
        if new_per_day is not None:
            if new_cfg.get('perDay') != new_per_day:
                changed.append('new.perDay={}'.format(new_per_day))
            new_cfg['perDay'] = int(new_per_day)
        cfg['new'] = new_cfg
        if cfg.get('newGatherPriority') != 1:
            changed.append(
                'newGatherPriority=升序(原={})'.format(
                    cfg.get('newGatherPriority')
                )
            )
        cfg['newGatherPriority'] = 1
        cfg['newSortOrder'] = 0
        self.invoke('saveDeckConfig', config=cfg)
        if not changed:
            return '牌组选项: 已确认顺序+升序抓取'
        return '牌组选项: {}'.format(', '.join(changed))

    def _set_cards_due(self, assignments):
        """assignments: list of (card_id, due_value). Uses AnkiConnect multi."""
        if not assignments:
            return
        for i in range(0, len(assignments), 40):
            chunk = assignments[i:i + 40]
            actions = [
                {
                    'action': 'setSpecificValueOfCard',
                    'params': {
                        'card': cid,
                        'keys': ['due'],
                        'newValues': [due],
                    },
                }
                for cid, due in chunk
            ]
            self.invoke('multi', actions=actions)

    def apply_due_review_priority(
            self, deck_name: str, note_map: Dict[int, int]
    ) -> int:
        """
        到期复习卡：按 UrnoteId 降序出题（越大越新越先复习）。

        Anki 对复习卡按 due（日程天数）升序抓取（更「过期」的更先）。
        官方不能按创建时间排序，因此在「今天仍算到期」的前提下，
        把较新卡的 due 调得更小，使其排到队前。
        答完后 Anki 会按间隔重算真正的下次到期日。
        """
        if not note_map:
            return 0
        card_ids = self.invoke(
            'findCards',
            query='deck:"{}" is:due -is:new -is:learn'.format(deck_name),
        ) or []
        if not card_ids:
            # 兼容：有的版本 is:due 已含 learn
            card_ids = self.invoke(
                'findCards',
                query='deck:"{}" is:due'.format(deck_name),
            ) or []
        if not card_ids:
            return 0

        infos = []
        for i in range(0, len(card_ids), 100):
            infos.extend(
                self.invoke('cardsInfo', cards=card_ids[i:i + 100]) or []
            )
        id_by_note = {nid: uid for uid, nid in note_map.items()}
        scored = []
        due_values = []
        for info in infos:
            # type 2 = review；学习中的分钟队列不动
            if int(info.get('type') or 0) != 2:
                continue
            uid = id_by_note.get(info.get('note'))
            if uid is None:
                continue
            scored.append((uid, info['cardId']))
            due_values.append(int(info.get('due') or 0))
        if not scored:
            return 0

        today_day = max(due_values) if due_values else 0
        # UrnoteId 大 → 新 → 赋更小的 due → 升序抓取时更靠前
        scored.sort(key=lambda x: -x[0])
        n = len(scored)
        assignments = [
            (cid, today_day - (n - 1 - i))
            for i, (_, cid) in enumerate(scored)
        ]
        # i=0 最新 → due = today_day - (n-1)；i=n-1 最旧 → due = today_day
        self._set_cards_due(assignments)
        return n

    def apply_review_priority(self, deck_name: str, note_map: Dict[int, int]):
        """新卡队列：按 UrnoteId 降序写入位置 due（仅 is:new）。"""
        if not note_map:
            return
        card_ids = self.invoke(
            'findCards',
            query='deck:"{}" is:new'.format(deck_name),
        ) or []
        if not card_ids:
            return
        infos = []
        for i in range(0, len(card_ids), 100):
            infos.extend(
                self.invoke('cardsInfo', cards=card_ids[i:i + 100]) or []
            )
        id_by_note = {nid: uid for uid, nid in note_map.items()}
        scored = []
        for info in infos:
            uid = id_by_note.get(info.get('note'))
            if uid is None:
                continue
            scored.append((uid, info['cardId']))
        scored.sort(key=lambda x: -x[0])
        assignments = [
            (cid, pos) for pos, (_, cid) in enumerate(scored, start=1)
        ]
        try:
            self._set_cards_due(assignments)
        except RuntimeError:
            pass
