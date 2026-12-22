# -*- coding: utf-8 -*-
"""端子台表PDF → {TB名: [号線,...]}。茂泉様から設計入手(2026-12-22・A6=設計指示)。
pdfplumberで文字+座標を取り、ページ回転を座標変換で吸収して、号線(縦書き)を列ごと下→上に復元。
TB名ラベル(横書き)の帯で号線をTBへ割当。扉⇔箱ファーステンの集合母線(TB-63/64等)の◎生成に使う。"""
import collections, re
import pdfplumber


def _canon(c, rot):
    """回転を吸収した正準座標 (cx, ctop) と『号線か(縦書き側か)』を返す。
    正準では常に: 号線=縦書き(同cxの列を ctop降順=下→上で読む) / ラベル=横書き(同ctopの行)。"""
    x, t = c['x0'], c['top']
    up = bool(c.get('upright'))
    if rot in (90, 270):
        cx, ct = t, -x
        is_g = up                       # 回転時は号線がupright
    else:
        cx, ct = x, t
        is_g = (not up)                 # 通常は号線がupright=False(縦書き)
    return cx, ct, is_g


def _split(items, keyf, gap):
    items = sorted(items, key=keyf)
    out, cur = [], []
    for it in items:
        if cur and keyf(it) - keyf(cur[-1]) > gap:
            out.append(cur); cur = []
        cur.append(it)
    if cur:
        out.append(cur)
    return out


def parse_pdf(path):
    tbs = collections.defaultdict(list)
    pdf = pdfplumber.open(path)
    for pg in pdf.pages:
        rot = (pg.rotation or 0) % 360
        pts = []
        for c in pg.chars:
            if not c['text'].strip():
                continue
            cx, ct, is_g = _canon(c, rot)
            pts.append((cx, ct, is_g, c['text']))
        gous = [p for p in pts if p[2]]
        labs = [p for p in pts if not p[2]]
        midx = (min(p[0] for p in pts) + max(p[0] for p in pts)) / 2 if pts else 0
        # 号線: 列(cx)ごと→ ct>gap分割→ ct降順(下→上)で連結。位置=(cx, 列の最大ct=上端)
        cols = []
        for col in _split(gous, lambda p: round(p[0]), 3):
            for g in _split(col, lambda p: p[1], 10):
                s = ''.join(p[3] for p in sorted(g, key=lambda p: -p[1]))
                if s.strip():
                    cols.append((g[0][0], max(p[1] for p in g), s.strip()))
        # ラベル: 'T''B' の隣接対を見つけ、直後(同ct・右)の文字を x-ギャップ停止で読んで番号化。
        # 行連結だと左右半分のTBと製番"18"が混ざる→文字隣接で各TBを正しく分離(位置も正確)。
        labels = []
        byrow = _split(labs, lambda p: round(p[1]), 3)
        for row in byrow:
            row = sorted(row, key=lambda p: p[0])
            for i in range(len(row) - 1):
                if row[i][3] == 'T' and row[i + 1][3] == 'B' and (row[i + 1][0] - row[i][0]) < 8:
                    bx = row[i + 1][0]
                    tok, started, prevx = '', False, None
                    for p in row[i + 2:]:
                        t = p[3]
                        if t in ('-', ' '):
                            continue
                        if prevx is not None and p[0] - prevx > 9:
                            break                      # x-ギャップ=次トークン(mm/項目/製番)
                        if t.isdigit() or t in '中継Lug':
                            tok += t; started = True; prevx = p[0]
                        elif started:
                            break
                    m = re.match(r'(中継\d+|Lug\d+|\d{1,2})', tok)
                    if m:
                        labels.append((row[i][0], row[i][1], 'TB-' + m.group(1)))
        labels = sorted(set(labels), key=lambda L: (0 if L[0] < midx else 1, L[1]))
        halves = {0: [L for L in labels if L[0] < midx], 1: [L for L in labels if L[0] >= midx]}
        # 割当: 号線を 同半分 かつ ラベルct<=号線上端ct<次ラベルct のTBへ
        for (cx, ctop, s) in cols:
            half = 0 if cx < midx else 1
            hs = halves[half]
            owner = None
            for j, (lx, lct, nm) in enumerate(hs):
                nextct = hs[j + 1][1] if j + 1 < len(hs) else 10**9
                if lct - 8 <= ctop < nextct - 2:
                    owner = nm
            if owner:
                tbs[owner].append((cx, ctop, s))
    out = {}
    for k, v in tbs.items():
        vv = [s for (_, _, s) in sorted(v) if re.search(r'[0-9A-Za-z]', s) and 'Revision' not in s]
        if vv:
            out[k] = vv
    return out


if __name__ == '__main__':
    import sys
    r = parse_pdf(sys.argv[1])
    for k, v in sorted(r.items(), key=lambda kv: (len(kv[0]), kv[0])):
        print('%-9s(%2d): %s' % (k, len(v), ' '.join(v)))


# --- 製番→端子台表 のローダ(キャッシュ付) -------------------------------------
import os as _os
import glob as _glob

_TANSHI_DIR = _os.environ.get('TANSHI_DIR', '/home/user/harness_stage/tanshi_hyo')
_CACHE = {}


def _find_pdf(seiban_dir):
    """製番フォルダ(例 .../5-12043_018)→ 端子台表PDFパス。数字キーで対応付け。"""
    base = _os.path.basename(str(seiban_dir).rstrip('/'))
    key = re.sub(r'\D', '', base)                      # 5-12043_018 -> 512043018
    for p in _glob.glob(_os.path.join(_TANSHI_DIR, '*.pdf')):
        if re.sub(r'\D', '', _os.path.basename(p)) == key:
            return p
    # 枝番の桁数差(018 vs 18)を吸収: 先頭製番部分一致
    for p in _glob.glob(_os.path.join(_TANSHI_DIR, '*.pdf')):
        pk = re.sub(r'\D', '', _os.path.basename(p))
        if pk and (pk.lstrip('0') in key or key.lstrip('0') in pk):
            # 製番本体(最初の数ブロック)が一致するもの
            if re.sub(r'\D', '', base.split('_')[0].split('-')[0]) == pk[:len(re.sub(r'\D','',base.split('_')[0].split('-')[0]))]:
                return p
    return None


def gousen_to_tb(seiban_dir):
    """{号線(大文字): TB台番号文字列}。端子台表が無ければ空。キャッシュ。"""
    key = str(seiban_dir)
    if key in _CACHE:
        return _CACHE[key]
    out = {}
    pdf = _find_pdf(seiban_dir)
    if pdf:
        try:
            tb = parse_pdf(pdf)
            for name, gos in tb.items():
                m = re.match(r'TB-(.+)', name)
                dai = m.group(1) if m else name
                for g in gos:
                    out.setdefault(g.upper(), dai)      # 先勝ち(最初のTB)
        except Exception:
            out = {}
    _CACHE[key] = out
    return out
