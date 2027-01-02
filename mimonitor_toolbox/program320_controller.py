"""主线程管理联动状态；进程观察和 ADB 事务在各自的后台线程运行。"""
import math
import os
import subprocess
import threading
from time import monotonic

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal

from . import win_processes
from .core import load_settings, update_settings
from .program320_core import DESKTOP, GAME, Presence, matches, normalize_config, raw_mode
from .program320_port import Cancelled, Journal, ModePort, identity


class Program320Controller(QObject):
    status_changed = pyqtSignal(str, bool, bool)
    wait_changed = pyqtSignal(str)
    sampled = pyqtSignal(int, object)
    switching = pyqtSignal(object, object, object)
    finished = pyqtSignal(object, object)

    def __init__(self, window, journal=None):
        super().__init__(window)
        self.window = window
        self.config = normalize_config(load_settings().get('program_320'))
        self.journal = journal or Journal()
        self.port = ModePort(window.adb, self.journal)
        self.generation = self.watch_id = self.failures = 0
        self.failed_writes = 0
        self.stop = threading.Event()
        self.presence = Presence()
        self.active = self.hold = self.busy = self.suspended = False
        self.verify_after = 0
        self.closed = self.ask = self.manual_check = self.explicit = False
        self.retry_at = self.grace = 0
        self._pair_auto = False
        self._pair_retry_at = 0
        self.wait_text = self.launch_id = self.exit_title = self.operation_title = self.verify_title = ''
        self.wait_ended = False
        self.last_enter = -10
        self.launch = self.verifying = self.fix_target = self.quit_callback = None
        self.last_status = None
        self.endpoint = None
        self._hud = self._countdown = self._approved = None
        self._skip_until = {}
        self._launch_start = 0
        self._notify = self._verify_notify = True
        self._switching_visible = False
        self._result_timer = QTimer(self)
        self._result_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._result_timer.setSingleShot(True)
        self._result_timer.timeout.connect(self._show_result)
        self.timer = QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.tick)
        self.sampled.connect(self._sample)
        self.switching.connect(self._show_switching)
        self.finished.connect(self._done)
        self._protect()
        card = getattr(window, '_program320_card', None)
        if card:
            card.bind(self)
        self._observe()

    def _status(self, text):
        status = (text, self.ask, bool(self.fix_target))
        if status != self.last_status:
            self.last_status = status
            self.status_changed.emit(*status)

    def _refresh_idle_status(self):
        # 只清理连接/检测过程中的临时文字，不覆盖“已进入/已恢复”等操作结果提示。
        if self.last_status is None or self.last_status[0] in (
                '等待显示器连接', '正在检测游戏', '正在自动识别已连接的显示器',
                '已启用，等待程序状态', '已连接，等待游戏启动'):
            self._status('已连接，等待游戏启动')

    def _protect(self):
        record = self.journal.record
        w = self.window
        w._pl_lease_gen = getattr(w, '_pl_lease_gen', 0) + 1
        w._pl_before_mode = raw_mode(record['before_raw']) - 2 if record else None

    def _enabled(self):
        return self.config['enabled'] and not self.config['paused']

    def _observe(self):
        self._clear_prompts()
        self.stop.set()
        self.watch_id += 1
        self.presence = Presence()
        self.exit_title = ''
        self.wait_ended = False
        if self.journal.corrupt:
            self._status('恢复记录损坏，已暂停联动并保留原文件')
            return
        if not self._enabled() and not self.journal.record and not self.busy:
            self.timer.stop()
            self._status('已暂停' if self.config['paused'] else '未启用')
            return
        self.timer.start()
        if self.config['paused']:
            self._status('已暂停，保留当前档位')
            return
        if not self.config['rules']:
            self.presence.sample(set(), monotonic())
            self._status('请添加游戏程序')
            return
        self.stop = stop = threading.Event()
        version = self.watch_id
        config = self.config

        def emit(ids):
            if not stop.is_set():
                self.sampled.emit(version, ids)

        def watch():
            while not stop.is_set():
                try:
                    win_processes.watch(config['rules'], config['poll_ms'], stop, emit)
                except (OSError, ValueError, RuntimeError):
                    emit(None)
                stop.wait(2)

        self._status('正在检测游戏')
        threading.Thread(target=watch, daemon=True, name='program320-watch').start()

    def _sample(self, version, ids):
        if version != self.watch_id or self.closed:
            return
        if self._skip_until and ids is not None:
            # 取消预切仍启动游戏。等待真正见到它，再在它退出后恢复监测。
            ids = set(ids)
            for rid, deadline in list(self._skip_until.items()):
                if rid in ids:
                    ids.remove(rid)
                    self._skip_until[rid] = 0
                elif monotonic() >= deadline:
                    del self._skip_until[rid]
        was_present = bool(self.presence.hits)
        was_empty = self.presence.empty is not None
        if ids:
            self.exit_title = self._event_title(ids, '退出')
            self.wait_ended = False
        self.presence.sample(ids, monotonic())
        if self._countdown:
            kind, rid, _ = self._countdown
            if ((kind == 'enter' and rid not in self.presence.hits)
                    or (kind == 'exit' and ids != set())):
                self._clear_prompts()
                self._status('已撤销本次切换')
        if not self.launch and not self.grace and ((was_empty and ids != set()) or (was_present and not ids)):
            # 等锁期间最后一个游戏退出，或新游戏取消了恢复。
            if self.busy and self.operation in ('enter', 'restore'):
                self.generation += 1
                self._stop_switching()
        if self.grace and ids and self.launch_id in ids:
            self._clear_wait()
            self._status(self._event_title({self.launch_id}, '运行中'))
        self.tick()

    def _event_title(self, ids, event):
        names = list(dict.fromkeys(r['exe'] for r in self.config['rules'] if r['id'] in ids))
        if not names:
            return ''
        name = names[0]
        if len(name) > 20:
            name = name[:11] + '…' + name[-7:]
        return name + (f' 等{len(names)}个程序' if len(names) > 1 else '') + ' · ' + event

    def _wait_status(self, text):
        if text != self.wait_text:
            self.wait_text = text
            self.wait_changed.emit(text)

    def _clear_wait(self):
        self.grace = 0
        self._wait_status('')

    def _end_wait(self, reason):
        if not self.presence.hits:
            self.exit_title = self._event_title({self.launch_id}, reason)
            self._notify = next((r.get('exit_popup', True) for r in self.config['rules']
                                 if r['id'] == self.launch_id), False)
            self.wait_ended = True
        self._clear_wait()
        self._status(reason)

    def cancel_wait(self):
        if self.grace:
            self._end_wait('取消等待')
            self.tick()

    def configure(self, config):
        new = normalize_config(config)
        if (self.launch or self.grace) and new['enabled'] and not new['paused']:
            self._status('正在预切或等待游戏启动，请结束等待后再保存')
            return False
        if self.journal.record and any(self.config[k] != new[k] for k in ('source', 'model', 'serialno')):
            self._status('请先处理上次切换，再更改配对')
            return False
        if update_settings({'program_320': new}) is False:
            self._status('无法保存程序联动设置，已保留原配置')
            return False
        self.config = new
        self.generation += 1
        self.launch = None
        self._clear_wait()
        if not self.busy:
            self._release()
            self.active = False
            self.last_enter = -10
        self.retry_at = self.failures = 0
        self._observe()
        if getattr(self.window, '_auto_task_active_id', None):
            self._status('时间段任务的 320Hz 规则将在当前任务链结束后切换')
        return True

    def toggle_pause(self):
        self.configure(dict(self.config, paused=not self.config['paused']))

    def _endpoint(self):
        adb = self.window.adb
        return (self.window.adb_connected, adb.ip, getattr(adb, 'endpoint_generation', 0),
                getattr(self.window, '_connection_intent_generation', 0))

    def pair(self):
        if self.busy or self.journal.record or self.suspended or self.closed or self.quit_callback:
            return self._status('切换或恢复完成后才能配对')
        if not self.window.adb_connected:
            return self._status('请先连接显示器')
        self._pair_auto = False
        self._dispatch('pair')

    def _maybe_auto_pair(self, now):
        # 复用主程序已经自动建立的 ADB 连接，只读识别序列号与输入源。
        if (self.config.get('serialno') or not self.window.adb_connected or self.busy
                or self.journal.record or self.suspended or self.closed or self.quit_callback
                or self.ask or self.hold or now < self._pair_retry_at):
            return False
        self._pair_retry_at = now + 15
        self._pair_auto = True
        self._dispatch('pair')
        return True

    def begin_manual(self, on):
        self._clear_prompts()
        w = self.window
        self.generation += 1
        self.launch = None
        self._clear_wait()
        self._release()
        with self.journal.lock:
            record = self.journal.record
            if record:
                self.journal.replace(record, dict(record, phase='manual_pending', manual_target_raw=3 if on else 2))
        w._mode_320_intent_seq = getattr(w, '_mode_320_intent_seq', 0) + 1
        w._manual_320_pending = True
        self.hold = bool(record or self.active or self.presence.hits)
        return w._mode_320_intent_seq

    def end_manual(self, token):
        if token != self.window._mode_320_intent_seq:
            return
        self.window._manual_320_pending = False
        self.manual_check = bool(self.journal.record)
        self.retry_at = 0
        if self.manual_check:
            self.timer.start()
        self.tick()

    def resolve(self, restore):
        if not self.ask or self.busy or self.closed:
            return
        if restore:
            self.explicit = True
        else:
            self.ask = False
            self.journal.replace(self.journal.record, None)
            self._protect()
            self.active = False
            self.hold = True
            self._status('保留当前模式')
        self.ask = False
        self.retry_at = 0
        self.tick()

    def _resolve_launch(self, rule):
        custom = rule.get('launch_target') or ''
        if custom:
            return ('exe' if custom.lower().endswith('.exe') else 'url'), custom
        known = rule.get('exe_path') or rule.get('path') or ''
        if known:
            return 'exe', known
        found = win_processes.find_exe_location(rule.get('exe', ''))
        if found:
            rule['exe_path'] = found
            try:
                update_settings({'program_320': self.config})
            except Exception:
                pass
            return 'exe', found
        return None, ''

    def run_pre_switch_launch(self, rule_id):
        rule = next((r for r in self.config['rules'] if r['id'] == rule_id), None)
        if not rule or not self._enabled() or self.hold or self.ask or self.quit_callback or self.closed:
            self._status('请启用联动并添加有效的游戏程序')
            return False
        if self.launch or self.grace or (self.busy and self.operation in ('enter', 'restore')):
            self._status('正在切换或等待游戏启动，请稍后再试')
            return False
        kind, target = self._resolve_launch(rule)
        if not kind:
            self._status(f"自动查找没找到 {rule['exe']}，请在预切启动里选择一次程序文件")
            return False
        if (kind == 'exe' or target.lower().endswith('.lnk')) and not os.path.isfile(target):
            self._status(f'找不到程序文件：{target}')
            return False
        self._clear_prompts()
        self._skip_until.pop(rule_id, None)
        self._notify = rule.get('enter_popup', True)
        self.launch_id = rule_id
        self.launch_kind = kind
        self.wait_ended = False
        self._launch_start = monotonic()
        self.launch = (target, self._launch_start + rule['enter_ms'] / 1000 + 12)
        self.retry_at = 0
        self.tick()
        return True

    def fix(self, save=False):
        if self.fix_target and not self.busy and not self.closed:
            try:
                win_processes.fix_mode(self.fix_target, save)
            except (OSError, RuntimeError, ValueError) as exc:
                return self._status(str(exc))
            self._verify(self.fix_target)
            self.timer.start()

    def suspend(self, flag):
        self._clear_prompts()
        self.generation += 1
        self.suspended = flag
        self.launch = None
        self._clear_wait()
        self.retry_at = 0
        self.active = False
        if not self.busy:
            self._release()
        if not flag:
            self._observe()

    def _transition(self):
        w = self.window
        w._pl_mode_transition_active = True
        w._pl_lease_gen += 1
        for key in ('_local_dimming_memory_suppress_until', '_display_change_refresh_suppress_until'):
            setattr(w, key, max(getattr(w, key, 0), monotonic() + 7))
        w._cancel_pending_hdr_mode_follow()
        w._cancel_pending_hdr_preset_slot()

    def _release(self):
        self._stop_switching()
        self.verifying = self.fix_target = None
        w = self.window
        if getattr(w, '_pl_mode_transition_active', False):
            w._pl_mode_transition_active = False
            if not self.closed and not self.quit_callback and w.adb_connected:
                w._refresh_pages(['gamePage', 'picturePage'], delay_ms=400, force=True, silent=True)

    def _verify(self, target, title=''):
        self._verify_notify = self._notify
        self.verify_title = (self._event_title({self.launch_id}, '预切启动')
                             if self.launch and target == GAME else title)
        self.verifying = (target, monotonic(), 0)
        self.verify_after = 0
        self.fix_target = None
        self._status('正在确认 Windows 显示模式')

    def _overlay(self):
        if self._hud is None:
            from .program320_hud import Program320Hud
            self._hud = Program320Hud()
            self._hud.proceed.connect(self._proceed)
            self._hud.cancelled.connect(self._cancel_switch)
        return self._hud

    def _clear_prompts(self):
        self._switching_visible = False
        self._countdown = self._approved = None
        self._result_timer.stop()
        if self._hud is not None:
            self._hud.stop()

    @staticmethod
    def _mode_label(mode):
        size = {(1920, 1080): '1080P', (3840, 2160): '4K'}.get(tuple(mode[:2]), f'{mode[0]}×{mode[1]}')
        return f'{size} {mode[2]}Hz'

    def _stop_switching(self):
        if self._switching_visible:
            self._switching_visible = False
            self._hud.stop()

    def _show_switching(self, request, mode, target):
        kind, generation, endpoint = request
        if (self.closed or self.quit_callback or self.suspended or not self.busy
                or generation != self.generation or endpoint != self._endpoint()):
            return
        if matches(mode, target):
            self._notify = False
            return
        manual = getattr(self.window, 'osd', None)
        if self._notify and manual and not manual.isVisible():
            action = '正在恢复至 ' if kind == 'restore' else '正在切换至 '
            self._overlay().show_switching(self.operation_title or '程序联动', action + self._mode_label(target))
            self._switching_visible = True

    def _show_result(self):
        if self.closed or self.quit_callback or self._countdown or self.suspended:
            return
        manual = getattr(self.window, 'osd', None)
        if manual and not manual.isVisible():
            self._overlay().show_result(*self._result)

    def _show_mode_hud(self, title, value, *, failed=False):
        self._result_timer.stop()
        if not self._verify_notify or self._countdown:
            return
        self._result = (title, value)
        if failed:
            self._show_result()
        else:
            self._result_timer.start(2000)

    def _proceed(self):
        if not self._countdown:
            return
        self._approved, self._countdown = self._countdown, None
        if self._approved[0] == 'launch' and self.launch:
            self.launch = (self.launch[0], monotonic() + 12)
        self.tick()

    def _launch_game(self, skip=False):
        path, _ = self.launch
        self.launch = None
        try:
            if self.launch_kind == 'exe':
                subprocess.Popen([path], cwd=os.path.dirname(path) or None)
            else:
                os.startfile(path)
        except (OSError, subprocess.SubprocessError) as error:
            self._status(f'启动程序失败：{error}')
            return
        seconds = self.config['launch_wait_s']
        deadline = monotonic() + seconds if seconds else math.inf
        if skip:
            self._skip_until[self.launch_id] = deadline
            self.presence.hits.pop(self.launch_id, None)
            self._status('已取消切换，照常启动游戏')
        elif self.launch_id not in self.presence.hits:
            self.grace = deadline

    def _cancel_switch(self):
        if not self._countdown:
            return
        kind, rid, _ = self._countdown
        self._clear_prompts()
        if kind == 'launch' and self.launch:
            return self._launch_game(skip=True)
        if kind == 'exit':
            record = self.journal.record
            if not record or record.get('phase') != 'owned':
                return
            try:
                self.journal.replace(record, None)
            except (OSError, Cancelled):
                self.ask = True
                return self._status('无法清除恢复记录，请选择恢复或保持现状')
            self._protect()
            self.active = False
            self.last_enter = -10
        else:
            self._skip_until[rid] = 0
            self.presence.hits.pop(rid, None)
        self._status('已取消本次切换')

    def _restore_mode(self):
        record = self.journal.record or {}
        return tuple(record.get(k, v) for k, v in zip(('before_width', 'before_height', 'before_hz'), DESKTOP))

    def _delay_ready(self, kind, rule, start, now, target):
        key = kind, rule['id'], start
        direction = 'exit' if kind == 'exit' else 'enter'
        self._notify = rule.get(direction + '_popup', True)
        if self._countdown and self._countdown != key:
            self._clear_prompts()
        if self._approved == key:
            return True
        default_ms = self.config['exit_ms'] if direction == 'exit' else 0
        remaining = start + rule.get(direction + '_ms', default_ms) / 1000 - now
        if not self._countdown:
            if remaining <= 0:
                return True
            if self._notify and getattr(self.window, 'osd', None):
                try:
                    already = matches(win_processes.current_mode(), target)
                except (OSError, RuntimeError, ValueError):
                    already = False
                if already:
                    self._notify = False
                    return True
                self._clear_prompts()
                self._countdown = key
                event = {'enter': '游戏启动', 'exit': '游戏退出', 'launch': '预切启动'}[kind]
                action = '即将恢复至 ' if kind == 'exit' else '即将切换至 '
                self._overlay().show_countdown(self._event_title({rule['id']}, event),
                                                action + self._mode_label(target), remaining)
        if self._countdown:
            if self._hud.is_paused():
                self._status('切换倒计时已暂停')
                return False
            remaining = self._hud.remaining_seconds()
        action = '恢复' if kind == 'exit' else '切换至 320Hz'
        self._status(f"{rule['exe']} · {math.ceil(remaining)} 秒后{action}")
        return False

    def _check_display(self, now):
        if now < self.verify_after:
            return
        self.verify_after = now + 0.25
        target, start, count = self.verifying
        try:
            actual = win_processes.current_mode()
        except (OSError, RuntimeError, ValueError):
            actual = None
        count = count + 1 if matches(actual, target) else 0
        self.verifying = target, start, count
        if count >= 2:
            self._release()
            self._status('已进入 320Hz' if target == GAME else '已恢复至 ' + self._mode_label(target))
            self._show_mode_hud(self.verify_title or ('程序联动' if target == GAME else '已恢复'), self._mode_label(target))
            if target == GAME and self.launch and now < self.launch[1]:
                self._launch_game()
        elif now - start >= 30:
            self._release()
            self.fix_target = target
            self._status('Windows 显示模式未跟随，可手动修正刷新率')
            self._show_mode_hud(self.verify_title or '程序联动', '未确认', failed=True)

    def tick(self):
        now = monotonic()
        if self.closed or self.journal.corrupt:
            return
        if self._switching_visible and (self.endpoint != self._endpoint() or self.window.osd.isVisible()):
            self._stop_switching()
        if self.launch and not self._countdown and now >= self.launch[1]:
            self.launch = None
            self._status('预切超时，未启动游戏')
        if self.grace:
            if now >= self.grace:
                self._end_wait('等待超时')
            else:
                remaining = '无限等待' if math.isinf(self.grace) else f'剩余 {math.ceil(self.grace - now)} 秒'
                self._wait_status(self._event_title({self.launch_id}, '等待启动') + ' · ' + remaining)
        if self.busy:
            return
        record = self.journal.record
        if self.quit_callback:
            if not record or self.suspended or not self.window.adb_connected or self.ask:
                return self._finish_quit()
            return self._dispatch('quit')
        if self.suspended or getattr(self.window, '_manual_320_pending', False):
            return
        endpoint = self._endpoint()
        if endpoint != self.endpoint:
            if self.endpoint is not None:
                self._clear_prompts()
                self._release()
            self.endpoint = endpoint
            self.active = False
            self.last_enter = -10
            self.retry_at = 0
        if self.config['paused'] and not (self.explicit or self.manual_check):
            return
        if not endpoint[0]:
            return self._status('等待显示器连接')
        if not self.config.get('serialno') and self._maybe_auto_pair(now):
            self._status('正在自动识别已连接的显示器')
            return
        if self.verifying:
            self._check_display(now)
        if now < self.retry_at:
            return
        if self.manual_check or self.explicit:
            return self._dispatch('manual' if self.manual_check else 'explicit')
        if self.ask:
            return
        playing = self.presence.desired(self.config, now)
        if self.wait_ended and self.presence.empty is not None:
            playing = False
        if self.launch or self.grace:
            playing = True
        if self._enabled() and not self.hold and not self.grace and not self.active:
            if self.launch:
                rule = next((r for r in self.config['rules'] if r['id'] == self.launch_id), None)
                if rule and not self._delay_ready('launch', rule, self._launch_start, now, GAME):
                    return
            elif self.presence.hits:
                rule = self.presence.enter_rule(self.config)
                if rule:
                    if not self._delay_ready('enter', rule, self.presence.hits[rule['id']], now, GAME):
                        return
                    playing = True
        if (record and self.presence.empty is not None and not self.wait_ended
                and not self.launch and not self.grace and not self.hold and self._enabled()
                and record.get('phase', 'owned') == 'owned'):
            rule = self.presence.exit_rule(self.config)
            if rule:
                target = self._restore_mode()
                if not self._delay_ready('exit', rule, self.presence.empty, now, target):
                    return
                playing = False
        if playing is None:
            if (not record and not self.launch and not self.grace and not self.verifying
                    and not self.busy and not self.hold and self._enabled()):
                self._refresh_idle_status()
            if self.presence.unknown is not None and now - self.presence.unknown >= 30:
                self._status('暂时无法确认游戏进程，已保留当前模式')
            return
        if not playing:
            self.failed_writes = 0
            if self.active and not record:
                self._release()
                self._status('保留原有 320Hz 档位')
            self.hold = False
            self.active = False
            if not record:
                self.failures = 0
                self.last_enter = -10
        if (not playing and not record and not self.launch and not self.grace
                and not self.hold and not self.busy and self._enabled()):
            self._refresh_idle_status()
        if self.hold:
            return self._status('本轮由你手动控制')
        if playing and self._enabled():
            if self.failed_writes >= 2:
                return self._status('切换未确认，本轮停止重试')
            if not self.config['serialno']:
                self._maybe_auto_pair(now)
                return self._status('正在自动识别已连接的显示器')
            if self.active:
                if self.launch and not self.verifying:
                    # 已处于游戏模式时仍需确认两次，但不提示重复切换。
                    self._notify = False
                    self._verify(GAME)
                elif self.presence.hits and not self.verifying and not self.fix_target and not self.grace:
                    self._status(self._event_title(self.presence.hits, '运行中') + ' · 1080P 320Hz')
                return
            if getattr(self.window, '_auto_task_active_id', None) and not getattr(self.window, '_pl_task_chain_strip_320', False):
                return self._status('等待当前时间段任务结束')
            if now >= self.last_enter + 10 or self.launch:
                self._dispatch('enter')
        elif record:
            self._dispatch('restore')
        elif not self._enabled() and not self.verifying:
            self._observe()

    def _dispatch(self, kind):
        self.operation_title = ''
        if kind == 'enter':
            ready = self.presence.ready(self.config, monotonic())
            self.operation_title = self._event_title({r['id'] for r in ready} or set(self.presence.hits), '游戏启动')
            if self.launch:
                self.operation_title = self._event_title({self.launch_id}, '预切启动')
            self._status('正在切换至 1080P 320Hz')
        elif kind == 'restore':
            self.operation_title = self.exit_title
            self._status('正在恢复原显示模式')
        if kind in ('enter', 'restore', 'explicit', 'manual', 'quit'):
            self._clear_prompts()
        self.busy = True
        self.operation = kind
        self.previous_op = (self.journal.record or {}).get('op_id')
        if kind in ('restore', 'explicit', 'quit'):
            self.launch = None
            self.verifying = self.fix_target = None
        generation = self.generation
        endpoint = self._endpoint()
        request = kind, generation, endpoint
        target = self._restore_mode() if kind == 'restore' else GAME
        notify = kind in ('enter', 'restore') and self._notify and bool(getattr(self.window, 'osd', None))
        config = self.config
        launch = self.launch if kind == 'enter' else None
        if kind not in ('pair', 'manual'):
            self._transition()
        self.explicit = self.manual_check = False

        def guard():
            if launch and monotonic() >= launch[1] and not self.presence.hits:
                raise Cancelled()
            if (generation != self.generation or endpoint != self._endpoint() or self.closed or self.suspended
                    or getattr(self.window, '_manual_320_pending', False)):
                raise Cancelled()

        def worker():
            try:
                if kind == 'pair':
                    with self.window.adb.transaction():
                        guard()
                        result = identity(self.window.adb)
                else:
                    guard()
                    mode = win_processes.current_mode() if kind == 'enter' or notify else None
                    if notify:
                        # 排队交给主线程绘制，设备写入不等待窗口绘制或动画。
                        self.switching.emit(request, mode, target)
                    result = self.port.switch(config, kind == 'enter', mode, guard,
                                              explicit=kind == 'explicit', manual=kind == 'manual')
                guard()
            except Exception as error:
                result = error
            if not self.closed:
                self.finished.emit(request, result)

        threading.Thread(target=worker, daemon=True, name='program320-transaction').start()

    def _done(self, request, result):
        kind, generation, endpoint = request
        self.busy = False
        self._protect()
        if self.closed:
            return
        if kind == 'quit':
            return self._finish_quit()
        if generation != self.generation or endpoint != self._endpoint() or isinstance(result, Cancelled):
            self._release()
            return self.tick()
        if isinstance(result, Exception):
            self._release()
            if kind == 'pair' and self._pair_auto:
                # 自动识别失败不占用切换重试次数，也不往状态栏刷“请确认 DP”等报错。
                self._pair_auto = False
                self._pair_retry_at = monotonic() + 15
                return self.tick()
            if kind == 'manual':
                self.manual_check = True
            self._status(str(result) or '等待显示器就绪')
            if kind in ('enter', 'restore') and not self.failures:
                self._verify_notify = self._notify
                self._show_mode_hud(self.operation_title or '程序联动', '切换未确认', failed=True)
            self.retry_at = monotonic() + (2, 5, 15, 30)[min(3, self.failures)]
            self.failures += 1
            # 只有本次新建的写入记录才消耗重试次数。息屏、离开 DP、
            # 旧记录对账时的读取错误均只退避，不能视作人工接管。
            if kind == 'enter' and self.journal.record and self.journal.record['op_id'] != self.previous_op:
                self.failed_writes += 1
                self.retry_at = monotonic() + 12
                if self.failed_writes >= 2:
                    self._status('切换未确认，本轮停止重试')
            return
        if kind == 'pair':
            if self._pair_auto:
                self._pair_auto = False
                new = normalize_config(dict(self.config, **result))
                if update_settings({'program_320': new}) is False:
                    self._pair_retry_at = monotonic() + 30
                    return
                self.config = new
                self._pair_retry_at = monotonic() + 300
                # 只刷新界面的绑定标签，保留进行中的预切和计时。
                self.status_changed.emit(
                    self.last_status[0] if self.last_status else '已识别当前显示器',
                    self.ask, bool(self.fix_target))
                self.tick()
            elif self.configure(dict(self.config, **result)):
                self._status('已识别当前显示器输入源')
            return
        self.failures = self.retry_at = 0
        action, target = result
        if kind == 'explicit':
            self.hold = True
        self.active = action == 'active'
        self.ask = action == 'ask'
        if self.active:
            self.failed_writes = 0
            self.last_enter = monotonic()
            self._verify(GAME, self.operation_title)
        elif target:
            self.last_enter = -10
            self._verify(target, self.operation_title)
        else:
            self._release()
            if self.ask:
                self.launch = None
                self._status('上次切换结果未确认，请选择恢复或保持现状')
            elif action == 'hold':
                self.hold = True
                self._status('本轮由你手动控制')
            else:
                self._status('等待游戏启动')

    def request_quit(self, callback):
        if self.closed or self.quit_callback:
            return
        self.quit_callback = callback
        self._clear_prompts()
        self.generation += 1
        self.stop.set()
        self.launch = None
        if not self.journal.record and not self.busy:
            return self._finish_quit()
        self.window.tray_icon.showMessage('程序联动', '正在恢复显示模式…')
        QTimer.singleShot(4000, self._finish_quit)
        self.tick()

    def shutdown(self):
        self._clear_prompts()
        self.closed = True
        self.generation += 1
        self.timer.stop()
        self.stop.set()

    def _finish_quit(self):
        if not self.closed:
            self.shutdown()
            self.quit_callback()
