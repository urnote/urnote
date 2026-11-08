import argparse
import gettext

from note.controller import Controller
from note.infrastructure import config
from note.infrastructure.db import DB
from note.infrastructure.error import CMDError
from note.infrastructure.logging import LoggerFactory
from note.module.anki.exporter import AnkiExporter, ExportOptions
from note.module.app import Initializer, StatusCMDHandler, Purger
from note.module.argparser import CustomArgumentParser
from note.module.filehandler import WorkspaceManager
from note.module.markdown.filehandler import MarkdownFileContentHandler
from note.module.pathhelper import PathHelper
from note.module.qahandler.purgeqahandler import PurgeQAHandler
from note.module.qahandler.reviewqahandler import ReviewQAHandler
from note.module.reviewer import Reviewer
from note.module.visitor import StatusResultVisitor, CommitResultVisitor
from note.view import View


def get_logger():
    workspace_manger = get_workspace_manager()
    if config.DEBUG:
        return LoggerFactory.create_debug_logger(config.APP_NAME)
    else:
        # 如果还没有工作空间,创建一个stream_logger,并且在init之后应该更改为
        # file_logger;如果有工作空间,直接创建file_logger
        if workspace_manger.have_workspace():
            return LoggerFactory.create_prod_logger(
                config.APP_NAME, workspace_manger.path_helper.log_path)
        else:
            return LoggerFactory.create_prod_logger_stream(config.APP_NAME)


def get_path_helper():
    return PathHelper()


def get_content_handler(path, relpath):
    return MarkdownFileContentHandler(path, relpath)


def get_parser(view):
    translation = gettext.translation('argparse', config.LOCALES, ('zh_CN',))
    argparse._ = translation.gettext

    parser = CustomArgumentParser(description='', prog="", view=view)
    parser.add_argument('--doc', help='帮助文档', action='store_true')
    parser.add_argument(
        '-v', '--version', help='查看版本号', action='store_true')

    sp = parser.add_subparsers(help='子命令', dest='cmd')

    sp.add_parser('init', help="在当前目录创建工作空间", view=view)

    status_parser = sp.add_parser('status', help="显示工作空间状态信息", view=view)
    status_parser.add_argument(
        '-nl', '--not-link',
        help='待复习的文件不使用链接方式创建', action='store_true')
    status_parser.add_argument(
        '-s', '--short',
        help='生成单一任务文件，且仅包含QA部分,此选项默认会打开--not-link选项', action='store_true')
    status_parser.add_argument(
        '-p', '--pattern',
        help='仅提交符合文件名符合pattern的笔记', nargs='?', type=str)
    status_parser.add_argument(
        '-ds', '--default-score',
        help='仅提交符合文件名符合pattern的笔记', type=str, choices=list('?vxpc？VXPC'), default=None)
    status_parser.add_argument('-l', '--limit', help='最多输出多少个QA', type=int)

    commit_parser = sp.add_parser('commit', help="提交", view=view)
    commit_parser.add_argument(
        '-t', '--time',
        help='模拟本次提交为time天前提交', nargs='?', type=int)  # nargs写成1,p的值是列表
    commit_parser.add_argument(
        '-nl', '--not-link',
        help='待复习的文件不使用链接方式创建', action='store_true')
    commit_parser.add_argument(
        '-s', '--short',
        help='任务文件仅包含QA部分,此选项默认会打开--not-link选项', action='store_true')
    commit_parser.add_argument(
        '-p', '--pattern',
        help='仅提交符合文件名符合pattern的笔记', nargs='?', type=str)
    commit_parser.add_argument(
        '-ds', '--default-score',
        help='仅提交符合文件名符合pattern的笔记', type=str, choices=['v', 'x', 'p', 'c'], default=None)

    purger = sp.add_parser(
        'purge', help='指定一个目录,将其中所有章节还原为普通章节', view=view)
    purger.add_argument(
        'path', help='需要处理的目录,可以使用相对路径和绝对路径')

    anki_parser = sp.add_parser(
        'anki-export',
        help='导出 QA 到 Anki（.apkg，可用 UrnoteId 关联）',
        view=view)
    anki_parser.add_argument(
        '-o', '--output',
        help='输出 .apkg 路径', default='urnote-sample.apkg')
    anki_parser.add_argument(
        '-l', '--limit', help='最多导出多少张', type=int, default=10)
    anki_parser.add_argument(
        '-p', '--pattern',
        help='仅导出文件名符合 pattern 的笔记', nargs='?', type=str)
    anki_parser.add_argument(
        '--deck', help='牌组名', default='Urnote::Sample')
    anki_parser.add_argument(
        '--all-states',
        help='导出 TASK 中所有带 id 的 QA，不仅限 🔔',
        action='store_true')
    anki_parser.add_argument(
        '--from-workspace',
        help='从工作区原笔记扫描，而不是 TASK/',
        action='store_true')

    anki_push = sp.add_parser(
        'anki-push',
        help='通过 AnkiConnect 写入卡片（需本机 Anki + 插件）',
        view=view)
    anki_push.add_argument(
        '-l', '--limit', help='最多推送多少张', type=int, default=10)
    anki_push.add_argument(
        '-p', '--pattern',
        help='仅推送文件名符合 pattern 的笔记', nargs='?', type=str)
    anki_push.add_argument(
        '--deck', help='牌组名', default='Urnote::Sample')
    anki_push.add_argument(
        '--all-states',
        help='推送 TASK 中所有带 id 的 QA，不仅限 🔔',
        action='store_true')
    anki_push.add_argument(
        '--from-workspace',
        help='从工作区原笔记扫描，而不是 TASK/',
        action='store_true')
    anki_push.add_argument(
        '--host',
        help='AnkiConnect 地址', default='http://127.0.0.1:8765')

    anki_resolve = sp.add_parser(
        'anki-resolve',
        help='用 UrnoteId 反查 MD 位置与 note.db 进度',
        view=view)
    anki_resolve.add_argument(
        'ids', nargs='+', type=int, help='一个或多个 UrnoteId')
    anki_resolve.add_argument(
        '--from-task',
        help='只在 TASK/ 里查',
        action='store_true')
    anki_resolve.add_argument(
        '--host',
        help='若给出则同时从 AnkiConnect 读该卡字段',
        default=None)

    anki_sync = sp.add_parser(
        'anki-sync',
        help='一键双向同步：MD→Anki（文本以MD为准），Anki复习进度→note.db',
        view=view)
    anki_sync.add_argument(
        '--deck', help='牌组名', default='Urnote')
    anki_sync.add_argument(
        '-p', '--pattern',
        help='仅同步文件名符合 pattern 的笔记', nargs='?', type=str)
    anki_sync.add_argument(
        '-l', '--limit',
        help='最多推送多少张（调试用；默认全部带 id 的 QA）',
        type=int, default=None)
    anki_sync.add_argument(
        '--host',
        help='AnkiConnect 地址', default='http://127.0.0.1:8765')
    anki_sync.add_argument(
        '--new-per-day',
        help='设置牌组「每天新卡」上限（主界面蓝字常等于该值，不是总卡数）',
        type=int, default=None)
    # 日常别名：与 anki-sync 相同
    anki_daily = sp.add_parser(
        'anki',
        help='每日一键同步（同 anki-sync）',
        view=view)
    anki_daily.add_argument('--deck', help='牌组名', default='Urnote')
    anki_daily.add_argument(
        '-p', '--pattern', nargs='?', type=str, default=None)
    anki_daily.add_argument('-l', '--limit', type=int, default=None)
    anki_daily.add_argument(
        '--host', default='http://127.0.0.1:8765')
    anki_daily.add_argument('--new-per-day', type=int, default=None)

    return parser


def get_workspace_manager():
    return WorkspaceManager(path_helper=get_path_helper())


def get_initializer():
    initializer = Initializer(get_workspace_manager())
    return initializer


_db = None


def get_runner():
    global _db
    try:
        _db = DB(get_path_helper().db_path)
    except FileNotFoundError:
        raise CMDError.uninitialized()
    r = Reviewer(_review_record_db=_db)
    title_handler = ReviewQAHandler(reviewer=r)
    runner = StatusCMDHandler(
        qa_handler=title_handler,
        workspace_manger=get_workspace_manager(),
        get_content_handler=get_content_handler
    )
    return runner


def get_purger():
    p = PurgeQAHandler()
    purger = Purger(
        p, workspace_manger=get_workspace_manager(),
        get_content_handler=get_content_handler
    )
    return purger


def get_anki_exporter():
    return AnkiExporter(
        workspace_manger=get_workspace_manager(),
        get_content_handler=get_content_handler,
    )


def get_anki_sync():
    global _db
    try:
        _db = DB(get_path_helper().db_path)
    except FileNotFoundError:
        raise CMDError.uninitialized()
    from note.module.anki.sync import AnkiSync
    return AnkiSync(
        workspace_manger=get_workspace_manager(),
        get_content_handler=get_content_handler,
        db=_db,
        sync_state_path=get_path_helper().anki_sync_state_path,
    )


def get_status_result_visitor():
    return StatusResultVisitor()


def get_commit_result_visitor():
    return CommitResultVisitor()


def get_controller():
    view = View()
    controller = Controller(
        view=view, logger=get_logger(), parser=get_parser(view),
        get_purger=get_purger, get_runner=get_runner,
        get_initializer=get_initializer,
        get_status_result_visitor=get_status_result_visitor,
        get_commit_result_visitor=get_commit_result_visitor,
        get_anki_exporter=get_anki_exporter,
        get_anki_sync=get_anki_sync,
    )
    return controller


def release():
    if _db:
        _db.close()


if __name__ == '__main__':
    assert get_content_handler(__file__, None) == \
           MarkdownFileContentHandler(__file__, None)
