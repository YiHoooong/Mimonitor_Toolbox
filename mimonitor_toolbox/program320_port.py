"""只允许向配对的 DP 源写入双模档位。恢复记录独立于用户设置。"""
import json
import os
import shlex
import time
import threading
import uuid
from pathlib import Path

from .adb import adb_run, build_tvservice_app_process_command
from .core import get_settings_path
from .program320_core import DESKTOP, DP_KEY, raw_mode, recovery, validate


class Cancelled(Exception):
    pass


class Journal:
    def __init__(self, path=None):
        self.path = Path(path) if path else Path(get_settings_path()).with_name('program320_state.json')
        self.lock = threading.RLock()
        self.record = None
        self.corrupt = False
        try:
            self.record = validate(json.loads(self.path.read_text(encoding='utf-8')))
        except FileNotFoundError:
            pass
        except (ValueError, OSError, RecursionError):
            self.corrupt = True

    def replace(self, expected, value):
        # 人工接管可发生在远端命令飞行期间。旧操作不能覆盖它的标记。
        with self.lock:
            if self.corrupt or self.record is not expected:
                raise Cancelled()
            if value is None:
                self.path.unlink(missing_ok=True)
            else:
                value = validate(dict(value, revision=(expected or {}).get('revision', 0) + 1))
                self.path.parent.mkdir(parents=True, exist_ok=True)
                # Windows 上 tempfile 会把目录拒绝写入当作重名反复尝试。
                temp = self.path.with_name(f'.{self.path.name}.{uuid.uuid4().hex}.tmp')
                stream = temp.open('x', encoding='utf-8')
                try:
                    with stream:
                        json.dump(value, stream)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temp, self.path)
                finally:
                    temp.unlink(missing_ok=True)
            self.record = value
            return value


_FIELDS = ('serialno', 'model', 'source')
_READ = ('getprop ro.serialno', 'getprop ro.product.model',
         'settings get global mitv.tvplayer.hdmi.last.source', 'settings get global power_picture_off')


def identity(adb):
    fields = adb.shell('; '.join(_READ), check=True).strip().splitlines()
    if (len(fields) != 4 or fields[2] not in ('29', '30') or fields[3] != '1'
            or any(x.strip().lower() in ('', 'null', 'unknown') for x in fields[:2])):
        raise ValueError('请确认显示器亮屏并使用 DP 输入')
    return dict(zip(_FIELDS, fields))


def write_script(device, target):
    expected = [device[k] for k in _FIELDS] + ['1']
    checks = ' && '.join(f'[ "$({cmd})" = {shlex.quote(value)} ]' for cmd, value in zip(_READ, expected))
    setter = build_tvservice_app_process_command('/data/data/mitv.service/cache/MtkDirectTool.jar',
                                                 ['MtkDirectTool', 'set', DP_KEY, raw_mode(target), 3])
    return (f'{checks} || {{ echo SKIP_SOURCE; exit 0; }}; {setter} && '
            'am broadcast -a com.xiaomi.mitv.action.PIC_MODE_CHANGED --ei picmode 7 && echo PROGRAM320_SENT')


class ModePort:
    def __init__(self, adb, journal):
        self.adb = adb
        self.journal = journal

    def _read(self, device, guard):
        guard()
        if identity(self.adb) != {key: device[key] for key in _FIELDS}:
            raise ValueError('等待已配对的显示器和输入源')
        raw = raw_mode(self.adb.jni_batch_get([DP_KEY], check=True).get(DP_KEY))
        guard()
        return raw

    def switch(self, config, playing, mode, guard, explicit=False, manual=False):
        """返回 (结果, Windows 目标模式)。guard 在持有 ADB 锁时检查请求是否仍有效。"""
        journal = self.journal
        with self.adb.transaction():
            record = journal.record
            device = record or config
            raw = self._read(device, guard)
            if record:
                action = recovery(record, raw, playing)
                if explicit and raw == 3:
                    action = 'restore'
                if action in ('clear', 'manual') or (explicit and raw == 2):
                    journal.replace(record, None)
                    if manual or action == 'manual':
                        return 'hold', None
                    if not playing:
                        return 'idle', None
                    record = None
                elif action == 'ask' or manual:
                    return 'ask', None
                elif action == 'observe':
                    return 'active', None
            if playing:
                if not mode:
                    raise ValueError('等待唯一的 XMI27B3 显示器')
                if raw == 3 and not config['force_restore']:
                    return 'active', None
                before = mode if raw == 2 else DESKTOP
                with journal.lock:
                    guard()
                    record = journal.replace(None, dict(
                        **{k: config[k] for k in _FIELDS}, before_raw=raw, restore_raw=2,
                        before_width=before[0], before_height=before[1], before_hz=before[2],
                        phase='prepared' if raw == 2 else 'owned', dispatch_ack=False,
                        op_id=uuid.uuid4().hex, manual_target_raw=None, restore_attempts=0))
                if raw == 3:
                    return 'active', None
                target = 3
            else:
                if not record:
                    return 'idle', None
                before = tuple(record[k] for k in ('before_width', 'before_height', 'before_hz'))
                guard()
                record = journal.replace(record, dict(record, phase='restoring',
                                         restore_attempts=min(2, record['restore_attempts'] + 1)))
                target = 2
            script = write_script(record, target)
            guard()
            deadline = time.monotonic() + 12
            output = adb_run(['-s', self.adb.serial, 'shell', script], timeout=8, check=True)
            if output == 'SKIP_SOURCE':
                if playing:
                    journal.replace(record, None)
                raise ValueError('等待已配对的显示器亮屏')
            if not output.endswith('PROGRAM320_SENT'):
                raise ValueError('切换回执未确认')
            if playing:
                record = journal.replace(record, dict(record, phase='sent', dispatch_ack=True))
        # EDID 握手期间 JNI 可能短暂返回无效值。每次只重读，不重发写入。
        while True:
            with self.adb.transaction():
                guard()
                if journal.record is not record:
                    raise Cancelled()
                if identity(self.adb) != {key: record[key] for key in _FIELDS}:
                    raise ValueError('等待已配对的显示器和输入源')
                guard()
                try:
                    actual = raw_mode(self.adb.jni_batch_get([DP_KEY], check=True).get(DP_KEY))
                except (RuntimeError, ValueError):
                    actual = None
                guard()
                if actual == target:
                    journal.replace(record, dict(record, phase='owned') if playing else None)
                    break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError('等待显示器确认档位')
            time.sleep(min(0.35, remaining))
        return ('active', None) if playing else ('idle', before)
