"""One-shot bidirectional sync: MD text → Anki, Anki schedule → note.db/MD state."""

import datetime
import json
import os
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from note.module.anki.collector import AnkiCardCollector
from note.module.anki.exporter import AnkiConnectClient
from note.module.anki.model import FIELD_URNOTE_ID
from note.module.element import QAState


DEFAULT_DECK = 'Urnote'
# 历史验证牌组；sync 时并入 DEFAULT_DECK，避免父牌组看起来“又多了 5 张”
LEGACY_DECKS = ('Urnote::Sample',)
SYNC_STATE_NAME = 'anki_sync.json'


@dataclass
class SyncOptions:
    deck_name: str = DEFAULT_DECK
    host: str = 'http://127.0.0.1:8765'
    pattern: Optional[str] = None
    limit: Optional[int] = None
    # 文本冲突：永远 MD 覆盖 Anki；不把 Anki 正文写回 MD
    md_wins_text: bool = True
    new_per_day: Optional[int] = None


@dataclass
class SyncReport:
    pushed: int = 0
    updated: int = 0
    created: int = 0
    pulled: int = 0
    paused: int = 0
    resumed: int = 0
    md_state_updated: int = 0
    skipped_pull: int = 0
    push_errors: List[str] = field(default_factory=list)
    push_ids: List[int] = field(default_factory=list)
    pull_ids: List[int] = field(default_factory=list)
    messages: List[str] = field(default_factory=list)


class AnkiSyncState:
    def __init__(self, path: str):
        self.path = path
        self.last_revlog_id = 0
        self.last_sync_at = None
        # 上次 sync 结束时 Anki 侧已挂起的 UrnoteId。
        # 只有「曾经挂起 → 现在不挂起」才把 MD 从 📕 恢复，避免首次对接时
        # 把「MD 早已暂停、Anki 从未挂起」误判成取消暂停。
        self.last_suspended_ids = set()
        self._load()

    def _load(self):
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, 'r', encoding='utf-8') as fo:
                data = json.load(fo)
            self.last_revlog_id = int(data.get('last_revlog_id') or 0)
            self.last_sync_at = data.get('last_sync_at')
            raw_ids = data.get('last_suspended_ids') or []
            self.last_suspended_ids = {
                int(x) for x in raw_ids if x is not None
            }
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass

    def save(self):
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(self.path, 'w', encoding='utf-8') as fo:
            json.dump(
                {
                    'last_revlog_id': self.last_revlog_id,
                    'last_sync_at': self.last_sync_at,
                    'last_suspended_ids': sorted(self.last_suspended_ids),
                },
                fo,
                ensure_ascii=False,
                indent=2,
            )


def _schedule_from_anki_card(
        card: dict,
        review_ts_ms: Optional[int] = None,
) -> Tuple[int, float, datetime.date, datetime.date]:
    """Map Anki card (+ optional last review time) to note.db FD/EF/LT/NT."""
    today = datetime.date.today()
    if review_ts_ms:
        lt = datetime.datetime.fromtimestamp(review_ts_ms / 1000.0).date()
    else:
        lt = today

    interval = int(card.get('interval') or 0)
    factor = int(card.get('factor') or 0)
    card_type = int(card.get('type') or 0)
    due = int(card.get('due') or 0)

    # EF: SM-2 factor/1000；FSRS 或其他异常值时保底
    if factor >= 1300:
        ef = factor / 1000.0
    elif 100 <= factor <= 1100:
        # FSRS 百分比语义，映射到 urnote 可用范围
        ef = max(1.3, 1.3 + (factor - 100) / 1000.0)
    else:
        ef = 1.7

    if interval > 0:
        fd = interval
        nt = lt + datetime.timedelta(days=interval)
    elif interval < 0:
        # 学习步骤：秒
        fd = 1
        secs = abs(interval)
        # learning 时 due 常为 unix 时间戳
        if card_type in (1, 3) and due > 10_000_000:
            nt = datetime.datetime.fromtimestamp(due).date()
        else:
            nt = today if secs < 86400 else lt + datetime.timedelta(days=1)
    else:
        # new / 尚未给出天间隔
        fd = 1
        if card_type in (1, 3) and due > 10_000_000:
            nt = datetime.datetime.fromtimestamp(due).date()
        else:
            nt = today

    if ef < 1.3:
        ef = 1.3
    if fd < 1:
        fd = 1
    return fd, ef, lt, nt


class AnkiSync:
    def __init__(
            self,
            workspace_manger,
            get_content_handler,
            db,
            sync_state_path: str,
    ):
        self._workspace = workspace_manger
        self._get_content_handler = get_content_handler
        self._collector = AnkiCardCollector(
            workspace_manger, get_content_handler
        )
        self._db = db
        self._state = AnkiSyncState(sync_state_path)

    def sync(self, options: SyncOptions) -> SyncReport:
        report = SyncReport()
        client = AnkiConnectClient(options.host)
        client.ensure_deck(options.deck_name)
        client.ensure_model()
        self._merge_legacy_decks(client, options.deck_name)
        note_map = client.load_urnote_note_map()

        # 0) Anki 挂起变迁 → MD（仅「曾挂起→现取消」才恢复 📕，见 _pull_suspend_state）
        try:
            self._pull_suspend_state(
                client, options.deck_name, note_map, report
            )
        except RuntimeError as exc:
            report.messages.append('挂起状态同步跳过: {}'.format(exc))

        # 1) Push：MD → Anki（正文以 MD 为准；MD 📕 会挂起 Anki）
        cards = self._collector.collect(
            from_task=False,
            pattern=options.pattern,
            states=None,
            limit=options.limit,
            prefer_with_detail=False,
        )
        cards = [c for c in cards if c.urnote_id]
        updated, created, errors = client.upsert_notes_bulk(
            options.deck_name, cards, note_map=note_map
        )
        report.updated = updated
        report.created = created
        report.pushed = updated + created
        report.push_errors = errors
        report.push_ids = [c.urnote_id for c in cards]
        try:
            msg = client.apply_deck_study_defaults(
                options.deck_name,
                new_per_day=options.new_per_day,
            )
            if msg:
                report.messages.append(msg)
        except RuntimeError as exc:
            report.messages.append('牌组选项调整跳过: {}'.format(exc))

        # 到期复习卡：默认按 UrnoteId 降序（最近创建的先复习）
        try:
            n_due = client.apply_due_review_priority(
                options.deck_name, note_map
            )
            if n_due:
                report.messages.append(
                    '到期复习已按创建时间重排：{} 张（UrnoteId 大→小）'.format(
                        n_due
                    )
                )
        except RuntimeError as exc:
            report.messages.append('到期优先级调整跳过: {}'.format(exc))

        # 新卡也默认按 UrnoteId 重排（当前牌组几乎全是新卡时必须）
        try:
            client.apply_review_priority(options.deck_name, note_map)
            report.messages.append(
                '新卡已按创建时间重排（UrnoteId 大→小，due 位置 1 起）'
            )
        except RuntimeError as exc:
            report.messages.append(
                '新卡优先级调整跳过: {}'.format(exc)
            )

        # 2) Pull：批量拉复习日志，只处理水位之后有新复习的卡
        max_revlog = self._pull_progress(client, note_map, report)

        # 3) 记录本轮结束后 Anki 实际挂起集合，供下次判断「取消挂起」
        try:
            self._state.last_suspended_ids = client.list_suspended_urnote_ids(
                options.deck_name, note_map
            )
        except RuntimeError as exc:
            report.messages.append(
                '挂起水位保存跳过: {}'.format(exc)
            )

        self._state.last_revlog_id = max_revlog
        self._state.last_sync_at = datetime.datetime.now().isoformat(
            timespec='seconds'
        )
        self._state.save()
        report.messages.append(
            '文本冲突策略：Anki 正文被 MD 覆盖；进度以 Anki 调度写回 note.db'
        )
        if report.push_errors:
            report.messages.append(
                '有 {} 条推送错误（已跳过，其余继续）'.format(
                    len(report.push_errors)
                )
            )
        return report

    def _pull_suspend_state(self, client, deck_name, note_map, report):
        """Anki 挂起 → MD 📕；仅当 Anki「曾挂起现已取消」才恢复 MD。

        不能把「Anki 当前未挂起」直接当成取消暂停：首次对接时大量 MD 📕
        在 Anki 里从未挂起，否则会误恢复成 🔔/❓。
        """
        suspended_ids = client.list_suspended_urnote_ids(deck_name, note_map)
        previous = set(self._state.last_suspended_ids)

        for uid in suspended_ids:
            if self._update_md_state(uid, QAState.PAUSED):
                report.paused += 1
                report.md_state_updated += 1

        # 只有水位里有记录、且本轮 Anki 已不挂起 → 视为用户取消暂停
        resume_ids = previous - suspended_ids
        for uid in resume_ids:
            if uid not in note_map:
                continue
            if self._resume_md_from_pause(uid):
                report.resumed += 1
                report.md_state_updated += 1

        if report.paused or report.resumed:
            report.messages.append(
                '挂起同步：暂停 {}，恢复 {}'.format(
                    report.paused, report.resumed
                )
            )

    def _resume_md_from_pause(self, urnote_id: int) -> bool:
        """把仍为 📕 的 QA 按 note.db 到期情况恢复为 🔔 或 ❓。"""
        for abspath in self._workspace.get_paths(None):
            if not str(abspath).lower().endswith('.md'):
                continue
            relpath = self._workspace.get_relpath(abspath)
            try:
                handler = self._get_content_handler(abspath, relpath)
                qas = list(handler.get_qas())
            except Exception:
                continue
            changed = False
            for qa in qas:
                if qa.id != urnote_id or qa.state != QAState.PAUSED:
                    continue
                try:
                    if self._db.need_review(qa.id):
                        qa.state = QAState.NEED_REVIEWED
                    else:
                        qa.state = QAState.OLD
                except Exception:
                    qa.state = QAState.OLD
                qa.command = None
                changed = True
            if changed:
                handler.save_qas(qas)
                return True
        return False

    def _pull_progress(self, client, note_map, report):
        max_revlog = self._state.last_revlog_id
        if not note_map:
            report.skipped_pull = 0
            return max_revlog

        # 牌组内所有卡一次找齐
        all_cards = client.invoke(
            'findCards', query='deck:"Urnote" or tag:urnote'
        ) or []
        if not all_cards:
            return max_revlog

        # 批量 getReviewsOfCards：必须传 int 卡 id（传 str 会得到空列表）
        rev_by_card = {}
        for i in range(0, len(all_cards), 200):
            chunk = [int(c) for c in all_cards[i:i + 200]]
            part = client.invoke('getReviewsOfCards', cards=chunk) or {}
            rev_by_card.update(part)

        # 找出水位之后有复习的 cardId；水位取全局最大 revlog id
        # （不能在「首条新复习」处 break，否则会漏掉同卡后续复习的 id）
        dirty_cards = []
        for cid_str, revs in rev_by_card.items():
            has_new = False
            for rev in revs or []:
                rid = int(rev.get('id') or 0)
                if rid > max_revlog:
                    max_revlog = rid
                if rid > self._state.last_revlog_id:
                    has_new = True
            if has_new:
                dirty_cards.append(int(cid_str))

        if not dirty_cards:
            report.skipped_pull = len(all_cards)
            return max_revlog

        # cardsInfo + note 反查 UrnoteId
        id_by_note = {nid: uid for uid, nid in note_map.items()}
        for i in range(0, len(dirty_cards), 100):
            chunk = dirty_cards[i:i + 100]
            infos = client.invoke('cardsInfo', cards=chunk) or []
            for card in infos:
                note_id = card.get('note')
                urnote_id = id_by_note.get(note_id)
                if urnote_id is None:
                    report.skipped_pull += 1
                    continue
                cid = card.get('cardId')
                new_reviews = [
                    rev for rev in (rev_by_card.get(str(cid), []) or [])
                    if int(rev.get('id') or 0) > self._state.last_revlog_id
                ]
                if not new_reviews:
                    report.skipped_pull += 1
                    continue

                last = max(new_reviews, key=lambda r: int(r.get('id') or 0))
                last_rev_ms = int(last.get('id') or 0)
                patch = dict(card)
                rev_ivl = int(last.get('ivl') or 0)
                if rev_ivl != 0:
                    patch['interval'] = rev_ivl
                rev_factor = int(last.get('factor') or 0)
                if rev_factor:
                    patch['factor'] = rev_factor

                fd, ef, lt, nt = _schedule_from_anki_card(
                    patch, review_ts_ms=last_rev_ms
                )
                try:
                    self._db.update(urnote_id, fd, ef, lt, nt)
                except Exception:
                    report.skipped_pull += 1
                    continue
                report.pulled += 1
                report.pull_ids.append(urnote_id)

                queue = int(card.get('queue') or 0)
                target_state = QAState.OLD
                if queue < 0:
                    target_state = QAState.PAUSED
                elif nt <= datetime.date.today():
                    target_state = QAState.NEED_REVIEWED
                if self._update_md_state(urnote_id, target_state):
                    report.md_state_updated += 1

        return max_revlog

    @staticmethod
    def _merge_legacy_decks(client: AnkiConnectClient, deck_name: str):
        for legacy in LEGACY_DECKS:
            if legacy == deck_name:
                continue
            card_ids = client.invoke(
                'findCards', query='deck:"{}"'.format(legacy)
            ) or []
            if card_ids:
                client.invoke(
                    'changeDeck', cards=card_ids, deck=deck_name
                )

    def _update_md_state(self, urnote_id: int, target_state: QAState) -> bool:
        """Update only the QA state marker in the source markdown file."""
        for abspath in self._workspace.get_paths(None):
            if not str(abspath).lower().endswith('.md'):
                continue
            relpath = self._workspace.get_relpath(abspath)
            try:
                handler = self._get_content_handler(abspath, relpath)
                qas = list(handler.get_qas())
            except Exception:
                continue
            changed = False
            for qa in qas:
                if qa.id != urnote_id:
                    continue
                if qa.state == target_state and qa.command is None:
                    return False
                qa.state = target_state
                qa.command = None
                changed = True
            if changed:
                handler.save_qas(qas)
                return True
        return False
