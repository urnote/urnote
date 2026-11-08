"""Collect QA items from TASK/ or workspace markdown files."""

import os
from dataclasses import dataclass
from typing import Iterable, List, Optional

from note.module.element import QA, QAState
from note.module.markdown.qa import MarkdownQA


@dataclass
class AnkiCardPayload:
    urnote_id: int
    front: str
    back: str
    detail: str
    source: str
    state: str


def _clean_question(question: str) -> str:
    return question.lstrip('# \t\r\f\v　').strip()


def _clean_block(text: Optional[str]) -> str:
    if not text:
        return ''
    return text.strip('\n')


def qa_to_payload(qa: QA, source: str) -> Optional[AnkiCardPayload]:
    if qa.id is None:
        return None
    front = _clean_question(qa.question)
    if not front:
        return None
    return AnkiCardPayload(
        urnote_id=int(qa.id),
        front=front,
        back=_clean_block(qa.answer),
        detail=_clean_block(qa.body),
        source=source,
        state=qa.state.name if qa.state else '',
    )


class AnkiCardCollector:
    def __init__(self, workspace_manger, get_content_handler):
        self._workspace_manger = workspace_manger
        self._get_content_handler = get_content_handler

    def collect(
            self,
            *,
            from_task: bool = True,
            pattern: Optional[str] = None,
            states: Optional[Iterable[QAState]] = None,
            limit: Optional[int] = None,
            prefer_with_detail: bool = True,
    ) -> List[AnkiCardPayload]:
        state_set = set(states) if states is not None else None
        if from_task:
            paths = self._workspace_manger.get_paths_in_taskdir(pattern)
            task_prefix = 'TASK' + os.sep
        else:
            paths = self._workspace_manger.get_paths(pattern)
            task_prefix = None

        cards: List[AnkiCardPayload] = []
        seen_ids = set()

        for abspath in paths:
            if not str(abspath).lower().endswith('.md'):
                continue
            relpath = self._workspace_manger.get_relpath(abspath)
            if task_prefix and relpath.startswith(task_prefix):
                source = relpath[len(task_prefix):]
            else:
                source = relpath

            try:
                handler = self._get_content_handler(abspath, relpath)
                qas = list(handler.get_qas())
            except Exception:
                continue
            for qa in qas:
                if not isinstance(qa, (QA, MarkdownQA)):
                    continue
                if state_set is not None and qa.state not in state_set:
                    continue
                payload = qa_to_payload(qa, source)
                if payload is None or payload.urnote_id in seen_ids:
                    continue
                seen_ids.add(payload.urnote_id)
                cards.append(payload)

        cards.sort(
            key=lambda c: (
                0 if (prefer_with_detail and c.detail) else 1,
                -c.urnote_id,
            )
        )
        if limit is not None:
            cards = cards[:limit]
        return cards
