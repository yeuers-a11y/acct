#!/usr/bin/env python3
"""
把散在源码里的裸色值换成语义令牌。

## 为什么按「属性角色」换，而不是按色值换

同一个十六进制在不同属性上说的是不同的话：

    color: #fff            → 蓝底上的白字  → --cwq-text-inverse
    background: #fff       → 卡片底色      → --cwq-surface
    border-color: #fff     → 描边          → --cwq-border（不该出现）

所以脚本先看这个色值**所在的那条声明的属性名**，再决定换成哪个令牌。
属性说不清的（如 gradient 里的色标）走一张显式白名单，
换不掉的**原样留着** —— 宁可留着一个裸值，也不要把它换成错的令牌：
错的令牌会让颜色静默变样，比裸值更难查。

## 用法

    python3 tools/ui/migrate_colors.py            # 试运行，只报告
    python3 tools/ui/migrate_colors.py --write    # 真改
"""
import re
import sys
import pathlib
import collections

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / 'frontend' / 'src'

# ── 按「属性名」决定用哪个令牌 ──────────────────────────────────────
# 键是属性名；值是 {色值: 令牌名}，色值小写。
BY_PROP = {
    'color': {
        '#fff': '--cwq-text-inverse', '#ffffff': '--cwq-text-inverse',
        '#303133': '--cwq-text', '#1f2733': '--cwq-text',
        '#606266': '--cwq-text', '#909399': '--cwq-text-muted',
        '#5b6472': '--cwq-text-secondary', '#64748b': '--cwq-text-secondary',
        '#728094': '--cwq-text-secondary', '#8993a1': '--cwq-text-muted',
        '#8b95a5': '--cwq-text-muted', '#8c9aae': '--cwq-text-muted',
        '#8390a3': '--cwq-text-muted', '#91a0b3': '--cwq-text-muted',
        '#8a9bb1': '--cwq-text-muted', '#8a9bb3': '--cwq-text-muted',
        '#92a0b3': '--cwq-text-muted', '#92a0b2': '--cwq-text-muted',
        '#95a0b1': '--cwq-text-muted', '#96a2b5': '--cwq-text-muted',
        '#98a5b8': '--cwq-text-muted', '#9aa5b4': '--cwq-text-muted',
        '#98a2b1': '--cwq-text-muted', '#98a2b3': '--cwq-text-muted',
        '#9aa5b5': '--cwq-text-muted',
        '#475569': '--cwq-text-secondary', '#475467': '--cwq-text-secondary',
        '#344054': '--cwq-text', '#475469': '--cwq-text-secondary',
        '#4b607c': '--cwq-text-secondary', '#354963': '--cwq-text',
        '#273449': '--cwq-text', '#2c3d55': '--cwq-text', '#3f526b': '--cwq-text',
        '#34425a': '--cwq-text', '#354154': '--cwq-text', '#2f3b4d': '--cwq-text',
        '#3a4659': '--cwq-text', '#3a4655': '--cwq-text', '#2c3848': '--cwq-text',
        '#263142': '--cwq-text', '#303744': '--cwq-text', '#273449': '--cwq-text',
        '#8090a7': '--cwq-text-secondary', '#7c8797': '--cwq-text-secondary',
        '#7a8494': '--cwq-text-secondary', '#778292': '--cwq-text-secondary',
        '#6b7688': '--cwq-text-muted',
        '#2563eb': '--cwq-primary', '#1d4ed8': '--cwq-primary-hover',
        '#dc2626': '--cwq-danger', '#b91c1c': '--cwq-p-red-600',
        '#d93025': '--cwq-data-negative', '#b42318': '--cwq-p-red-600',
        '#d03050': '--cwq-data-negative', '#c0392b': '--cwq-danger',
        '#16a34a': '--cwq-ok', '#15803d': '--cwq-p-green-600',
        '#14754b': '--cwq-p-green-700', '#1e8449': '--cwq-ok',
        '#d97706': '--cwq-warn', '#b45309': '--cwq-p-amber-600',
        '#92400e': '--cwq-p-amber-700', '#b77922': '--cwq-p-amber-600',
        '#b88230': '--cwq-p-amber-600', '#b27c2d': '--cwq-p-amber-600',
        '#b98532': '--cwq-p-amber-600', '#956015': '--cwq-p-amber-600',
        '#e6a23c': '--cwq-warn', '#f59e0b': '--cwq-data-profit',
        '#ef4444': '--cwq-data-income', '#0d9488': '--cwq-data-expense',
        '#67c23a': '--cwq-ok', '#529b2e': '--cwq-ok', '#44b44a': '--cwq-ok',
        '#409eff': '--cwq-primary', '#f56c6c': '--cwq-danger',
        '#c0392b ': '--cwq-danger',
        '#637083': '--cwq-text-secondary', '#607594': '--cwq-text-secondary',
        '#6478a1': '--cwq-text-secondary', '#7295c7': '--cwq-text-secondary',
        '#7594c8': '--cwq-text-muted', '#697d99': '--cwq-text-secondary',
        '#3f526b ': '--cwq-text-secondary', '#465469': '--cwq-text-secondary',
        '#59677b': '--cwq-text-secondary', '#68788b': '--cwq-text-secondary',
        '#668085': '--cwq-text-secondary', '#657286': '--cwq-text-secondary',
        '#637083 ': '--cwq-text-secondary',
        '#1e40af': '--cwq-primary-active', '#253c5a': '--cwq-text-brand',
        '#7c3aed': '--cwq-primary', '#94a3b8': '--cwq-text-muted',
        '#1f2329': '--cwq-text', '#182230': '--cwq-text',
        '#d8dde5': '--cwq-border', '#d5d8dd': '--cwq-border',
        '#778': '--cwq-text-muted', '#999': '--cwq-text-muted',
        '#666': '--cwq-text-secondary', '#73767a': '--cwq-text-secondary',
        '#222': '--cwq-text', '#000': '--cwq-text',
    },
    'background': {
        '#fff': '--cwq-surface', '#ffffff': '--cwq-surface',
        '#f4f6f9': '--cwq-surface-page', '#f7f8fa': '--cwq-surface-sunken',
        '#f2f4f7': '--cwq-surface-sunken', '#f5f7fa': '--cwq-surface-sunken',
        '#fafbfc': '--cwq-surface-sunken', '#f8fafc': '--cwq-surface-sunken',
        '#f1f5f9': '--cwq-surface-sunken', '#eef1f6': '--cwq-surface-sunken',
        '#edf0f4': '--cwq-surface-sunken', '#fafafa': '--cwq-surface-sunken',
        '#f7f9fc': '--cwq-surface-sunken', '#f3f6fa': '--cwq-surface-sunken',
        '#f6f8fc': '--cwq-surface-sunken', '#f9fbff': '--cwq-surface-sunken',
        '#fbfcfe': '--cwq-surface', '#fafbfd': '--cwq-surface',
        '#eff4fd': '--cwq-surface-brand', '#e7efff': '--cwq-surface-brand',
        '#edf4ff': '--cwq-surface-brand', '#eff5ff': '--cwq-surface-brand',
        '#eff6ff': '--cwq-surface-brand', '#edf3ff': '--cwq-surface-brand',
        '#f2f7ff': '--cwq-surface-brand', '#eef4ff': '--cwq-surface-brand',
        '#f3f7ff': '--cwq-surface-brand', '#f5f8ff': '--cwq-surface-brand',
        '#f7faff': '--cwq-surface-brand', '#f4f8ff': '--cwq-surface-brand',
        '#f6fbf7': '--cwq-ok-soft', '#f0fdf4': '--cwq-ok-soft',
        '#f2faf2': '--cwq-ok-soft', '#ecfdf5': '--cwq-ok-soft',
        '#fef2f2': '--cwq-danger-soft', '#fef0f0': '--cwq-danger-soft',
        '#fff2f0': '--cwq-danger-soft', '#fdf0ef': '--cwq-danger-soft',
        '#fff5f4': '--cwq-danger-soft', '#fee2e2': '--cwq-danger-soft',
        '#fef3c7': '--cwq-warn-soft', '#fdf6ec': '--cwq-warn-soft',
        '#fff7ed': '--cwq-warn-soft', '#fffbeb': '--cwq-warn-soft',
        '#fff8e6': '--cwq-warn-soft', '#fff8e8': '--cwq-warn-soft',
        '#edf1f5': '--cwq-surface-sunken', '#edf1f6': '--cwq-surface-sunken',
        '#f1f4f9': '--cwq-surface-hover', '#f1f4f8': '--cwq-surface-hover',
        '#f1f4f7': '--cwq-surface-hover', '#f1f3f6': '--cwq-surface-hover',
        '#f1f5fc': '--cwq-surface-hover', '#f0f4fb': '--cwq-surface-hover',
        '#f3f4f6': '--cwq-surface-hover', '#f4f5f7': '--cwq-surface-hover',
        '#f5f7fa': '--cwq-surface-sunken', '#f2f9f3': '--cwq-ok-soft',
        '#f6f8fc': '--cwq-surface-sunken', '#eef2f7': '--cwq-surface-sunken',
        '#e8ecf2': '--cwq-surface-sunken', '#eef5ff': '--cwq-surface-brand',
        '#ecf5ff': '--cwq-surface-brand', '#e9f2ff': '--cwq-surface-brand',
        '#e9edf3': '--cwq-p-gray-150', '#eef2ff': '--cwq-surface-brand',
        '#f8fafc ': '--cwq-surface-sunken', '#fbfbfc': '--cwq-surface',
        '#fdf6ec ': '--cwq-warn-soft', '#f7f9fb': '--cwq-surface-sunken',
        '#f4f6f8': '--cwq-surface-page', '#f3f6fa ': '--cwq-surface-sunken',
        '#edf7f1': '--cwq-ok-soft', '#203f34': '--cwq-ok-soft',
        '#151b25': '--cwq-surface-page', '#202836': '--cwq-surface',
        '#263142': '--cwq-surface-sunken', '#253c5a': '--cwq-surface-active',
        '#fff7ed ': '--cwq-warn-soft',
    },
    'border-color': {
        '#e4e7ed': '--cwq-border', '#dcdfe6': '--cwq-border-strong',
        '#e8ebf0': '--cwq-border-subtle', '#ebeef5': '--cwq-border-subtle',
        '#e8edf4': '--cwq-border-subtle', '#edf0f4': '--cwq-border-subtle',
        '#edf1f6': '--cwq-border-subtle', '#eef1f6': '--cwq-border-subtle',
        '#e2e7ed': '--cwq-border', '#e5e7eb': '--cwq-border',
        '#e2e8f0': '--cwq-border', '#e5ebf3': '--cwq-border-subtle',
        '#e8edf3': '--cwq-border-subtle', '#edf0f3': '--cwq-border-subtle',
        '#dfe5ee': '--cwq-border-subtle', '#dce3ec': '--cwq-border',
        '#dce2eb': '--cwq-border', '#d8dde5': '--cwq-border',
        '#d5d8dd': '--cwq-border', '#e0e0e0': '--cwq-border',
        '#ededed': '--cwq-border-subtle', '#e9edf3': '--cwq-border-subtle',
        '#d9dfe7': '--cwq-border-subtle', '#dce8fe': '--cwq-surface-brand',
        '#dbe7fd': '--cwq-surface-brand', '#c7dbff': '--cwq-p-blue-200',
        '#dae6ff': '--cwq-p-blue-200', '#b6cdfa': '--cwq-p-blue-200',
        '#b9d0fb': '--cwq-p-blue-200', '#8eb3f4': '--cwq-p-blue-200',
        '#dce7f8': '--cwq-p-blue-200', '#9db4e5': '--cwq-p-blue-200',
        '#bde3f7': '--cwq-p-blue-200', '#f2cbca': '--cwq-p-red-100',
        '#fecaca': '--cwq-p-red-100', '#fde2e2': '--cwq-p-red-100',
        '#f0dcb0': '--cwq-p-amber-100', '#f5dab1': '--cwq-p-amber-100',
        '#faecd8': '--cwq-p-amber-100', '#fde68a': '--cwq-p-amber-100',
        '#bbf7d0': '--cwq-p-green-100', '#cfe6d2': '--cwq-p-green-100',
        '#cfe9d6': '--cwq-p-green-100', '#dcfce7': '--cwq-p-green-100',
        '#2563eb': '--cwq-border-brand', '#1d4ed8': '--cwq-primary-hover',
        '#dc2626': '--cwq-danger', '#d93025': '--cwq-data-negative',
        '#b91c1c': '--cwq-p-red-600', '#d03050': '--cwq-data-negative',
        '#16a34a': '--cwq-ok', '#d97706': '--cwq-warn', '#e6a23c': '--cwq-warn',
        '#67c23a': '--cwq-ok', '#409eff': '--cwq-primary', '#f56c6c': '--cwq-danger',
        '#fff': '--cwq-border', '#ffffff': '--cwq-border',
        '#c9d2de': '--cwq-border-subtle', '#c3c8d1': '--cwq-border-subtle',
        '#b4bdc9': '--cwq-border-strong', '#c3cad6': '--cwq-border-strong',
        '#dce3ec ': '--cwq-border', '#cdd9e8': '--cwq-border',
        '#d6dbe3': '--cwq-border', '#e4eaf3': '--cwq-border',
        '#e1e6ef': '--cwq-border-subtle', '#e1e6ed': '--cwq-border-subtle',
        '#f0f2f5': '--cwq-border-subtle', '#eef1f5': '--cwq-border-subtle',
        '#e3e7ec': '--cwq-border-subtle', '#e7e9ee': '--cwq-border-subtle',
        '#dfe6ef': '--cwq-border-subtle', '#dbe7ff': '--cwq-surface-brand',
        '#3a4659': '--cwq-border', '#303744': '--cwq-border-subtle',
        '#253c5a': '--cwq-border-brand', '#e6e6e6': '--cwq-border',
    },
    'border': {
        '#eef1f6': '--cwq-border-subtle', '#eef1f5': '--cwq-border-subtle',
        '#edf0f3': '--cwq-border-subtle', '#eef2f7': '--cwq-border-subtle',
        '#e8ecf2': '--cwq-border-subtle', '#e9edf3': '--cwq-border-subtle',
        '#e0e0e0': '--cwq-border', '#ededed': '--cwq-border-subtle',
        '#d9dfe7': '--cwq-border-subtle', '#e2e7ed': '--cwq-border',
        '#cbd6e2': '--cwq-border-strong', '#c5d8f0': '--cwq-p-blue-200',
        '#cad5e4': '--cwq-border-strong', '#d7e6ff': '--cwq-p-blue-200',
        '#dce8fe': '--cwq-p-blue-200', '#dbe7fd': '--cwq-p-blue-200',
        '#dbe7ff': '--cwq-p-blue-200', '#dae6ff': '--cwq-p-blue-200',
        '#d9ecff': '--cwq-p-blue-200', '#c7dbff': '--cwq-p-blue-200',
        '#c3c8d1': '--cwq-border-strong', '#d3d9e2': '--cwq-border-strong',
        '#d6dbe3': '--cwq-border-subtle', '#dce2eb': '--cwq-border',
        '#c9d2de': '--cwq-border-subtle', '#b4bdc9': '--cwq-border-strong',
        '#c3cad6': '--cwq-border-strong', '#a8abb2': '--cwq-text-muted',
        '#c0c4cc': '--cwq-p-gray-500', '#bde3f7': '--cwq-p-blue-200',
        '#f2cbca': '--cwq-p-red-100', '#bbf7d0': '--cwq-p-green-100',
        '#cfe6d2': '--cwq-p-green-100', '#cfe9d6': '--cwq-p-green-100',
        '#fde68a': '--cwq-p-amber-100', '#f0dcb0': '--cwq-p-amber-100',
        '#f5dab1': '--cwq-p-amber-100', '#faecd8': '--cwq-p-amber-100',
        '#fecaca': '--cwq-p-red-100', '#fde2e2': '--cwq-p-red-100',
        '#85ce61': '--cwq-p-green-500', '#66b1ff': '--cwq-p-blue-500',
        '#44b44a': '--cwq-ok', '#4567aa': '--cwq-text-secondary',
        '#244168': '--cwq-text-brand', '#2864a8': '--cwq-text-brand',
        '#8a6d1f': '--cwq-p-amber-600', '#b4451b': '--cwq-p-amber-600',
        '#e6a23c': '--cwq-warn', '#67c23a': '--cwq-ok',
        '#f59e0b': '--cwq-data-profit', '#ef4444': '--cwq-data-income',
        '#0d9488': '--cwq-data-expense', '#f5f3ff': '--cwq-surface-brand',
        '#fffdf6': '--cwq-warn-soft', '#f0f9eb': '--cwq-ok-soft',
        '#eaf2fc': '--cwq-surface-brand', '#dcfce7': '--cwq-p-green-100',
        '#f2faf2': '--cwq-ok-soft', '#fffbf7': '--cwq-warn-soft',
        '#f1f5f9': '--cwq-surface-sunken', '#f1f3f6': '--cwq-surface-hover',
        '#f4f4f5': '--cwq-surface-hover', '#fafbfd': '--cwq-surface',
        '#fbfcff': '--cwq-surface', '#768397': '--cwq-text-secondary',
        '#e4e7ed': '--cwq-border', '#dcdfe6': '--cwq-border-strong',
        '#e8ebf0': '--cwq-border-subtle', '#ebeef5': '--cwq-border-subtle',
        '#e8edf4': '--cwq-border-subtle', '#edf0f4': '--cwq-border-subtle',
        '#edf1f6': '--cwq-border-subtle', '#eef1f6': '--cwq-border-subtle',
        '#ededed': '--cwq-border-subtle', '#e2e8f0': '--cwq-border',
        '#e5e7eb': '--cwq-border', '#dcdfe6 ': '--cwq-border-strong',
        '#dfe5ee': '--cwq-border-subtle', '#e8edf3': '--cwq-border-subtle',
        '#c9d2de': '--cwq-border-subtle', '#d5d8dd': '--cwq-border',
        '#e0e0e0': '--cwq-border', '#3a4659': '--cwq-border',
        '#303744': '--cwq-border-subtle', '#e6e6e6': '--cwq-border',
        '#bde3f7': '--cwq-p-blue-200', '#f2cbca': '--cwq-p-red-100',
    },
    'outline': {
        '#2563eb': '--cwq-primary', '#1d4ed8': '--cwq-primary-hover',
        '#dc2626': '--cwq-danger', '#93bdf0': '--cwq-p-blue-200',
    },
    'fill': {'#2563eb': '--cwq-primary', '#dc2626': '--cwq-danger'},
    'stroke': {'#fff': '--cwq-surface', '#ffffff': '--cwq-surface'},
}

# ── 按「局部变量名」决定用哪个令牌 ────────────────────────────────
# 组件在自己的作用域里声明局部变量（``--report-ink: #182230``）。
# 变量名本身带语义：ink=正文、muted=弱化、line=线、blue=主色。
# 这一类按属性名判断不到（属性名就是变量名），单独一张表。
BY_VAR = {
    'ink': '--cwq-text', 'text': '--cwq-text', 'strong': '--cwq-text',
    'body': '--cwq-text', 'fg': '--cwq-text', 'color': '--cwq-text',
    'muted': '--cwq-text-secondary', 'faint': '--cwq-text-muted',
    'subtle': '--cwq-text-muted', 'hint': '--cwq-text-muted',
    'line': '--cwq-border', 'border': '--cwq-border',
    'rule': '--cwq-border-subtle', 'hairline': '--cwq-border-subtle',
    'divider': '--cwq-border-subtle',
    'blue': '--cwq-primary', 'primary': '--cwq-primary',
    'accent': '--cwq-primary', 'brand': '--cwq-primary',
    'green': '--cwq-ok', 'ok': '--cwq-ok', 'red': '--cwq-danger',
    'danger': '--cwq-danger', 'amber': '--cwq-warn', 'warn': '--cwq-warn',
    'orange': '--cwq-data-profit', 'teal': '--cwq-data-expense',
    'bg': '--cwq-surface', 'surface': '--cwq-surface',
    'panel': '--cwq-surface', 'card': '--cwq-surface',
    'soft': '--cwq-surface-sunken', 'sunken': '--cwq-surface-sunken',
    'raised': '--cwq-surface-raised', 'hover': '--cwq-surface-hover',
    'active': '--cwq-surface-active', 'page': '--cwq-surface-page',
    'scv-bg': '--cwq-surface-page', 'scv-surface': '--cwq-surface',
    'scv-soft': '--cwq-surface-sunken', 'scv-text': '--cwq-text',
    'scv-strong': '--cwq-text', 'scv-muted': '--cwq-text-secondary',
    'scv-line': '--cwq-border', 'scv-blue': '--cwq-primary',
    'scv-blue-soft': '--cwq-surface-brand', 'scv-green': '--cwq-ok',
    'scv-green-soft': '--cwq-ok-soft', 'scv-red': '--cwq-danger',
    'scv-red-soft': '--cwq-danger-soft', 'scv-amber': '--cwq-warn',
    'scv-amber-soft': '--cwq-warn-soft', 'scv-on-blue': '--cwq-text-inverse',
}

# 一条声明里可能有多个属性（如 ``border: 1px solid #e4e7ed``），
# 属性名取**该色值之前最后一个冒号**的那个 —— 不能用「最后一个词」，
# 因为简写里颜色前面是 ``solid`` 而不是属性名。
# 所以：从色值位置往回找最近的 ``:``，它后面到色值之间不能含 ``;``。
DECL = re.compile(
    r'(?:^|[;{])[^;{}:]*?:[^;{}]*?(?P<color>#[0-9a-fA-F]{3,8})'
)
# 局部自定义属性的声明：``--report-ink: #182230``
VAR_DECL = re.compile(r'--([\w-]+)\s*:\s*(#[0-9a-fA-F]{3,8})')
VARCALL = re.compile(r'var\(\s*--[\w-]+\s*(?:,[^()]*)?\)')

# 不在声明里、没法按属性判断的色值 → 显式白名单
BARE_WHITELIST = {
    # 渐变色标：按「这一对渐变是什么」判断，不是按单色
    '#eef2ff': '--cwq-surface-brand', '#f8fafc': '--cwq-surface-sunken',
    '#f5dab1': '--cwq-p-amber-100', '#b6cdfa': '--cwq-p-blue-200',
    '#d6dbe3': '--cwq-border-subtle', '#bbf7d0': '--cwq-p-green-100',
    '#cfe6d2': '--cwq-p-green-100', '#fecaca': '--cwq-p-red-100',
    '#fde68a': '--cwq-p-amber-100', '#1f273355': '--cwq-text',
    '#0b0f16a6': '--cwq-text', '#0004': '--cwq-shadow',
}


def strip_vars(text):
    """去掉 var(...) 整段，避免把回退值里的色值也换掉。"""
    out, i = [], 0
    while True:
        m = VARCALL.search(text, i)
        if not m:
            out.append(text[i:])
            break
        out.append(text[i:m.start()])
        i = m.end()
    return ''.join(out)


def convert_line(line):
    """返回 (新行, 换了几处)。"""
    # var(...) 里的回退值不动 —— 那儿已经是「没定义时的值」，
    # 换成 var() 会变成 var(--x, var(--y))，没意义。
    pieces = []
    last = 0
    for m in VARCALL.finditer(line):
        pieces.append((line[last:m.start()], False))
        pieces.append((m.group(0), True))
        last = m.end()
    pieces.append((line[last:], False))

    changed = 0
    out = []
    for text, is_var in pieces:
        if is_var:
            out.append(text)
            continue
        new = text
        # 局部自定义属性声明：按变量名的语义换。
        # 变量名常带前缀（``--report-ink`` / ``--scv-bg``），
        # 所以从右往左逐段试，取**能命中最长**的那一段 ——
        # ``--report-ink`` 先试 ``report-ink``（不中），
        # 再试 ``ink``（中）。取最长命中是为了 ``--scv-blue-soft``
        # 落在 ``blue-soft`` 上而不是 ``soft`` 上。
        for d in VAR_DECL.finditer(text):
            name = d.group(1).lower()
            color = d.group(2).lower()
            token = None
            parts = name.split('-')
            for i in range(len(parts)):
                cand = '-'.join(parts[i:])
                if cand in BY_VAR:
                    token = BY_VAR[cand]
                    break
            if not token:
                continue
            new = new.replace(color, f'var({token})', 1)
            changed += 1
        for d in DECL.finditer(text):
            decl = d.group(0)
            # 属性名 = 这段声明里第一个冒号之前的那个标识符
            prop = decl.lstrip(';{').split(':')[0].strip().lower()
            color = d.group('color').lower()
            table = BY_PROP.get(prop)
            if not table:
                continue
            token = table.get(color)
            if not token:
                continue
            new = new.replace(color, f'var({token})', 1)
            changed += 1
        # 剩下的散落色值（不在声明里）：走白名单
        for color, token in BARE_WHITELIST.items():
            if color in new:
                new = new.replace(color, f'var({token})')
                changed += 1
        out.append(new)
    return ''.join(out), changed


def main():
    write = '--write' in sys.argv
    total = 0
    per_file = collections.Counter()
    for path in sorted(SRC.rglob('*')):
        if path.suffix not in ('.vue', '.js', '.css') or not path.is_file():
            continue
        # tokens.css 本身就是令牌来源，不动
        if path.name == 'tokens.css':
            continue
        src = path.read_text(encoding='utf8')
        lines = src.split('\n')
        n = 0
        for i, line in enumerate(lines):
            new, c = convert_line(line)
            if c:
                lines[i] = new
                n += c
        if n:
            per_file[str(path.relative_to(ROOT))] = n
            total += n
            if write:
                path.write_text('\n'.join(lines), encoding='utf8')
    print(f'{"已写入" if write else "试运行"}：共替换 {total} 处')
    for f, c in per_file.most_common():
        print(f'  {c:4d}  {f}')
    if not write:
        print('\n（加 --write 才真正改文件）')


if __name__ == '__main__':
    main()
