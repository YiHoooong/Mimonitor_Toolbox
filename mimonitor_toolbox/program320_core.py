"""程序联动的配置、进程计时和恢复决策。无 Qt 或设备依赖。"""
import ntpath
import re
from dataclasses import dataclass, field

DP_KEY = 'g_fusion_picture__dp_edid_version'
GAME = (1920, 1080, 320)
DESKTOP = (3840, 2160, 160)
RULE_ID = re.compile(r'[A-Za-z0-9_-]{1,64}')


def _number(value, default, low, high):
    return min(high, max(low, value)) if type(value) is int else default


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def valid_target(value):
    return bool(re.fullmatch(r'''(steam://rungameid/[0-9]+|battlenet://[^\s<>"'\x00-\x1f]+)''', value, re.I)
                or re.fullmatch(r'[A-Za-z]:[\\/][^:*?"<>|\x00-\x1f]+\.(?:lnk|exe)', value, re.I))


def normalize_config(data=None):
    data = data if isinstance(data, dict) else {}
    legacy_exit = _number(data.get('exit_ms'), 6000, 0, 60000)
    rules = []
    ids = set()
    for item in data['rules'] if isinstance(data.get('rules'), list) else ():
        if not isinstance(item, dict):
            continue
        rid = _text(item.get('id'))
        exe = _text(item.get('exe'))
        path = _text(item.get('path'))
        if not RULE_ID.fullmatch(rid) or rid in ids or not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]+\.exe', exe, re.I):
            continue
        if path and (not ntpath.isabs(path) or ntpath.basename(path).casefold() != exe.casefold()):
            continue
        ids.add(rid)
        target = _text(item.get('launch_target'))
        exe_path = _text(item.get('exe_path'))
        if exe_path and not (re.match(r'^[A-Za-z]:[\\/]', exe_path) and exe_path.lower().endswith('.exe')
                             and not any(ord(c) < 32 for c in exe_path)):
            exe_path = ''
        rules.append(dict(id=rid, exe=exe, path=path, allow_name_fallback=item.get('allow_name_fallback', True) is True,
                          enter_ms=_number(item.get('enter_ms'), 0, 0, 10000),
                          exit_ms=_number(item.get('exit_ms'), legacy_exit, 0, 60000),
                          enter_popup=item.get('enter_popup', True) is True,
                          exit_popup=item.get('exit_popup', True) is True,
                          launch_target=target if valid_target(target) else '', exe_path=exe_path))
    selected = _text(data.get('selected_id'))
    return dict(enabled=data.get('enabled') is True, paused=data.get('paused') is True,
                poll_ms=_number(data.get('poll_ms'), 300, 150, 1000),
                exit_ms=legacy_exit,
                launch_wait_s=_number(data.get('launch_wait_s'), 180, 0, 86400),
                force_restore=data.get('force_restore') is True,
                serialno=_text(data.get('serialno')), model=_text(data.get('model')),
                source='30' if data.get('source') == '30' else '29', rules=rules,
                selected_id=selected if selected in ids else (rules[0]['id'] if rules else ''))


def project_mode_320(values, had_key, val):
    result = dict(values)
    if had_key:
        result['mode_320'] = val
    else:
        result.pop('mode_320', None)
    return result


def strip_mode_320_values(values):
    return project_mode_320(values, False, None)


def raw_mode(value):
    if type(value) is int and value in (2, 3):
        return value
    if isinstance(value, str) and value.strip() in ('2', '3'):
        return int(value.strip())
    raise ValueError('无法确认 DP 档位')


def matches(actual, target):
    return bool(actual and tuple(actual[:2]) == tuple(target[:2]) and abs(actual[2] - target[2]) <= 1)


@dataclass
class Presence:
    hits: dict = field(default_factory=dict)
    empty: float = None
    unknown: float = None
    last_ids: set = field(default_factory=set)

    def sample(self, ids, now):
        if ids:
            self.last_ids = set(ids)
        self.hits = {key: self.hits.get(key, now) for key in ids or ()}
        if ids is None:
            if self.unknown is None:
                self.unknown = now
        else:
            self.unknown = None
        if ids is None or ids:
            self.empty = None
        elif self.empty is None:
            self.empty = now

    def ready(self, config, now):
        ready = []
        for rule in config['rules']:
            start = self.hits.get(rule['id'])
            if start is not None and now >= start + rule['enter_ms'] / 1000:
                ready.append(rule)
        return ready

    def exit_rule(self, config):
        return next((r for r in config['rules'] if r['id'] in self.last_ids), {})

    def enter_rule(self, config):
        return min((r for r in config['rules'] if r['id'] in self.hits),
                   key=lambda r: self.hits[r['id']] + r['enter_ms'] / 1000, default={})

    def desired(self, config, now):
        delay = self.exit_rule(config).get('exit_ms', config['exit_ms'])
        if self.empty is not None and now >= self.empty + delay / 1000:
            return False
        if self.ready(config, now):
            return True
        return None


def validate(record):
    if not isinstance(record, dict):
        raise ValueError('恢复记录无效')
    for key in ('serialno', 'model', 'op_id'):
        if not _text(record.get(key)):
            raise ValueError('恢复记录缺少设备信息')
    phase = record.get('phase')
    if (record.get('source') not in ('29', '30') or phase not in ('prepared', 'sent', 'owned', 'restoring', 'manual_pending')
            or type(record.get('revision')) is not int or record['revision'] < 1
            or type(record.get('restore_attempts')) is not int or not 0 <= record['restore_attempts'] <= 2
            or type(record.get('dispatch_ack')) is not bool
            or (phase == 'sent' and not record['dispatch_ack'])
            or (phase == 'restoring' and not record['restore_attempts'])
            or raw_mode(record.get('restore_raw')) != 2):
        raise ValueError('恢复记录状态不一致')
    raw_mode(record.get('before_raw'))
    if phase == 'manual_pending':
        raw_mode(record.get('manual_target_raw'))
    for key in ('before_width', 'before_height', 'before_hz'):
        if type(record.get(key)) is not int or record[key] <= 0:
            raise ValueError('原显示模式无效')
    return record


def recovery(record, raw, playing):
    """仅在设备、源及进程均已确认后调用。"""
    phase = record['phase']
    if phase == 'manual_pending':
        return 'manual' if raw == raw_mode(record['manual_target_raw']) else 'ask'
    if raw == 2:
        return 'clear'
    if phase == 'prepared':
        return 'ask'
    if playing:
        return 'observe'
    return 'restore' if record['restore_attempts'] < (1 if phase == 'sent' else 2) else 'ask'
