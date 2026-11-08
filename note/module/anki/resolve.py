"""Resolve Anki UrnoteId back to markdown location / review record."""

import os
import re
from dataclasses import dataclass
from typing import List, Optional

from note.module.element import QAState


_TITLE_ID_PAT = re.compile(
    r'\[(?::question:|❓|:notification:|🔔|:closed_book:|📕)\]'
    r'\((?:SOH)?(?P<id>\d{1,7})(?:EOT)?\)'
)


@dataclass
class ResolvedNote:
    urnote_id: int
    path: str
    question: str
    state: Optional[str]
    answer: str
    detail: str


def find_markdown_by_urnote_id(
        workspace_manger,
        get_content_handler,
        urnote_id: int,
        *,
        from_task: bool = False,
) -> List[ResolvedNote]:
    """Scan workspace (or TASK/) and return QAs matching urnote_id."""
    paths = (
        workspace_manger.get_paths_in_taskdir(None)
        if from_task
        else workspace_manger.get_paths(None)
    )
    found: List[ResolvedNote] = []
    for abspath in paths:
        if not str(abspath).lower().endswith('.md'):
            continue
        relpath = workspace_manger.get_relpath(abspath)
        try:
            handler = get_content_handler(abspath, relpath)
            qas = list(handler.get_qas())
        except Exception:
            continue
        for qa in qas:
            if qa.id != urnote_id:
                continue
            found.append(
                ResolvedNote(
                    urnote_id=int(qa.id),
                    path=relpath,
                    question=qa.question.lstrip('# \t\r\f\v　').strip(),
                    state=qa.state.name if qa.state else None,
                    answer=(qa.answer or '').strip('\n'),
                    detail=(qa.body or '').strip('\n'),
                )
            )
    return found


def grep_paths_for_id(root_dir: str, urnote_id: int) -> List[str]:
    """Fast text scan: files containing the marker with this id."""
    needle = '({})'.format(urnote_id)
    hits = []
    for dirpath, dirnames, filenames in os.walk(root_dir):
        # skip heavy/irrelevant dirs
        dirnames[:] = [
            d for d in dirnames
            if d not in ('.git', '.NOTE', 'TASK', 'node_modules', '.venv')
        ]
        for name in filenames:
            if not name.endswith('.md'):
                continue
            path = os.path.join(dirpath, name)
            try:
                with open(path, 'r', encoding='utf-8') as fo:
                    text = fo.read()
            except (OSError, UnicodeDecodeError):
                continue
            if needle not in text:
                continue
            if _TITLE_ID_PAT.search(text) and re.search(
                    r'\[(?:❓|🔔|📕|:question:|:notification:|:closed_book:)\]'
                    r'\((?:SOH)?%d(?:EOT)?\)' % urnote_id,
                    text,
            ):
                hits.append(os.path.relpath(path, root_dir))
    return hits


def schedule_from_db(db, urnote_id: int):
    """Return (fd, ef, lt, nt) for ReviewRecord id, or None."""
    try:
        return db.query(urnote_id)
    except Exception:
        return None
