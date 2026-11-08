import sys

import note
from note.infrastructure import config
from note.infrastructure.error import UserError
from note.utils.pattern import Singleton


class Controller(metaclass=Singleton):
    def __init__(self, view, logger, parser, get_runner, get_initializer,
                 get_purger, get_status_result_visitor,
                 get_commit_result_visitor, get_anki_exporter=None,
                 get_anki_sync=None):

        self.view = view
        self.logger = logger
        self.parser = parser

        self.get_runner = get_runner
        self.get_initializer = get_initializer
        self.get_purger = get_purger
        self.get_commit_result_visitor = get_commit_result_visitor
        self.get_status_result_visitor = get_status_result_visitor
        self.get_anki_exporter = get_anki_exporter
        self.get_anki_sync = get_anki_sync

    def run(self, args=None):
        try:
            self._run(args)
        except UserError as err:
            self.view.show_error(exc=err)
        except SystemExit:
            raise
        except:
            self.logger.critical('', exc_info=True)
            self.view.show_error(msg='sorry,程序发生了内部错误')
            raise SystemExit

    def _run(self, args):
        # 如果是--help，会在此处会向stdout输出信息并且抛出exit程序
        args = self.parser.parse_args(args or sys.argv[1:])

        if args.doc:
            self._show_doc()
        elif args.version:
            self.view.show(note.__version__)
        elif args.cmd:
            self._handle_sub_command(args)
        else:
            self.view.show(
                "see '{} --help'".format(config.APP_NAME))

    @staticmethod
    def _show_doc():
        import webbrowser
        webbrowser.open(config.DOC_URL)

    def _handle_sub_command(self, args):
        if args.cmd == 'init':
            initializer = self.get_initializer()
            initializer.init()
        elif args.cmd == 'status':
            runner = self.get_runner()
            result = runner.run(commit=False, use_link=not args.not_link, short=args.short,
                                pattern=args.pattern, default=args.default_score, limit=args.limit)
            report = result.accept(self.get_status_result_visitor())
            self.view.show_report_after_status(report)
        elif args.cmd == 'commit':
            runner = self.get_runner()
            result = runner.run(commit=True, time=args.time, use_link=not args.not_link,
                                short=args.short, pattern=args.pattern, default=args.default_score)
            report = result.accept(self.get_commit_result_visitor())
            self.view.show_report_after_commit(report)
        elif args.cmd == 'purge':
            purger = self.get_purger()
            path = args.path
            purger.purge(path)
        elif args.cmd in ('anki-export', 'anki-push'):
            self._handle_anki(args)
        elif args.cmd == 'anki-resolve':
            self._handle_anki_resolve(args)
        elif args.cmd in ('anki-sync', 'anki'):
            self._handle_anki_sync(args)
        else:
            raise RuntimeError

    def _handle_anki(self, args):
        from note.module.anki.exporter import ExportOptions
        from note.infrastructure.error import CMDError

        if self.get_anki_exporter is None:
            raise RuntimeError('anki exporter is not configured')
        exporter = self.get_anki_exporter()
        options = ExportOptions(
            output=getattr(args, 'output', 'urnote-sample.apkg'),
            deck_name=args.deck,
            limit=args.limit,
            pattern=args.pattern,
            from_task=not args.from_workspace,
            only_due=not args.all_states,
            prefer_with_detail=True,
        )
        try:
            if args.cmd == 'anki-export':
                result = exporter.export_apkg(options)
                self.view.show(
                    '已导出 {} 张到 {}'.format(result.count, result.path)
                )
            else:
                result = exporter.push_anki_connect(
                    options, host=args.host
                )
                self.view.show(
                    '已通过 AnkiConnect 写入/更新 {} 张（牌组 {}）'.format(
                        result.count, options.deck_name
                    )
                )
        except FileNotFoundError:
            raise CMDError.uninitialized()
        except RuntimeError as exc:
            self.view.show_error(msg=str(exc))
            return
        for card in result.cards:
            detail_mark = ' +Detail' if card.detail else ''
            self.view.show(
                '  #{} [{}] {}{}'.format(
                    card.urnote_id, card.state, card.front[:60], detail_mark
                )
            )

    def _handle_anki_resolve(self, args):
        from note.infrastructure.db import DB
        from note.module.anki.exporter import AnkiConnectClient
        from note.module.anki.model import FIELD_URNOTE_ID
        from note.module.anki.resolve import find_markdown_by_urnote_id
        from note.objects import (
            get_content_handler,
            get_path_helper,
            get_workspace_manager,
        )

        workspace = get_workspace_manager()
        db = None
        try:
            db = DB(get_path_helper().db_path)
        except FileNotFoundError:
            self.view.show('未初始化工作区，跳过 note.db 进度查询')

        anki = None
        if args.host:
            anki = AnkiConnectClient(args.host)

        for urnote_id in args.ids:
            self.view.show('---- UrnoteId={} ----'.format(urnote_id))
            hits = find_markdown_by_urnote_id(
                workspace,
                get_content_handler,
                urnote_id,
                from_task=args.from_task,
            )
            if not hits:
                self.view.show('  MD: 未找到')
            for hit in hits:
                self.view.show(
                    '  MD: {} | [{}] {}'.format(
                        hit.path, hit.state, hit.question[:80]
                    )
                )
            if db is not None:
                try:
                    fd, ef, lt, nt = db.query(urnote_id)
                    self.view.show(
                        '  DB: FD={} EF={} LT={} NT={}'.format(
                            fd, ef, lt, nt
                        )
                    )
                except Exception:
                    self.view.show('  DB: 无 ReviewRecord')
            if anki is not None:
                try:
                    note_ids = anki.invoke(
                        'findNotes',
                        query='{}:{}'.format(FIELD_URNOTE_ID, urnote_id),
                    ) or []
                    if not note_ids:
                        self.view.show('  Anki: 无对应笔记')
                    else:
                        info = anki.invoke(
                            'notesInfo', notes=note_ids[:1]
                        )[0]
                        fields = info.get('fields', {})
                        front = fields.get('Front', {}).get('value', '')
                        source = fields.get('Source', {}).get('value', '')
                        self.view.show(
                            '  Anki noteId={} Front={} Source={}'.format(
                                note_ids[0], front[:60], source
                            )
                        )
                except RuntimeError as exc:
                    self.view.show('  Anki: {}'.format(exc))

        if db is not None:
            db.close()

    def _handle_anki_sync(self, args):
        from note.infrastructure.error import CMDError
        from note.module.anki.sync import SyncOptions

        if self.get_anki_sync is None:
            raise RuntimeError('anki sync is not configured')
        try:
            syncer = self.get_anki_sync()
            report = syncer.sync(
                SyncOptions(
                    deck_name=args.deck,
                    host=args.host,
                    pattern=args.pattern,
                    limit=args.limit,
                    new_per_day=getattr(args, 'new_per_day', None),
                )
            )
        except FileNotFoundError:
            raise CMDError.uninitialized()
        except RuntimeError as exc:
            self.view.show_error(msg=str(exc))
            return

        self.view.show(
            '同步完成：推送 {}（更新 {} / 新建 {}），回写进度 {}，'
            '暂停 {}，恢复 {}，MD状态更新 {}，跳过pull {}，错误 {}'.format(
                report.pushed,
                report.updated,
                report.created,
                report.pulled,
                report.paused,
                report.resumed,
                report.md_state_updated,
                report.skipped_pull,
                len(report.push_errors),
            )
        )
        for msg in report.messages:
            self.view.show(msg)
        for err in report.push_errors[:10]:
            self.view.show('  ! {}'.format(err))
        if report.pull_ids:
            self.view.show(
                '进度已回写 id: {}'.format(
                    ', '.join(str(i) for i in report.pull_ids[:20])
                )
            )
