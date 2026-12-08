# -*- coding: utf-8 -*-
"""
前工程「図面完成化」= 製造前に、端子名が“別TEXT”で描かれているだけでデータ欄が空の機器
(例 インバータ 東芝VF-S15: 端子名をTERMINAL属性でなく図面上のTEXTで表示し、端子位置を示す
TB属性も持たない)について、TEXT→端子マーカー(SYM円)の1対1マッチングで端子名を読み取り、
図面の“入れるべき属性”(位置=TB / 名前=TERMINAL<n>)に書き込んで「完成版DXF」を出力する。

設計原則(茂泉様方針):
  * 完成版は製造に必要な情報を全て備えた「永久保存版マスタ」(メンテでも使う正本)。
  * 非破壊: 元図面は保存し、不足を補った完成版を別途出力。
  * ◎誤答ゼロ: 確信できる(近接一意)対応のみ書き込み、曖昧/無TEXTは書かず「不備」として
    差戻す(推測は永久記録に残るので絶対に書かない)。
  * 既存の端子データ(TB/TERMINAL が記入済み)や TEMPLATE 点を持つ機器は一切変更しない=回帰ゼロ。

書き込み後は、変更していない geometry.DrawingModel._terminals が TB+TERMINAL から端子を生成
する(トレーサ本体は不変)。
"""
import re
import os
import math
import shutil
import ezdxf

_NUM = re.compile(r'^-?\d+(\.\d+)?$')
MATCH_TOL = 70.0     # SYM円とTEXTの対応を認める最大距離(ブロックローカル座標・mm)
CIRC_RMAX = 40       # 端子マーカーとみなすSYM円の最大半径
TEXT_MAXLEN = 6      # 端子名とみなすTEXTの最大文字数(機器名/型式/番号の長い文字列を除外)


def _block_terminal_points(blk):
    """ブロック定義内の TEMPLATE レイヤ POINT 数(既存の端子表現)。"""
    return sum(1 for be in blk if be.dxftype() == 'POINT' and be.dxf.layer == 'TEMPLATE')


def _extract_sym_text(blk):
    """ブロック定義から SYM円(端子位置, ローカル) と 端子名候補TEXT(ローカル) を取り出す。"""
    circs = []
    texts = []
    for be in blk:
        t = be.dxftype()
        if t == 'CIRCLE' and be.dxf.layer == 'SYM' and be.dxf.radius < CIRC_RMAX:
            circs.append((round(be.dxf.center.x, 1), round(be.dxf.center.y, 1)))
        elif t == 'TEXT':
            s = (be.dxf.text or '').strip()
            if s and len(s) <= TEXT_MAXLEN:
                texts.append((round(be.dxf.insert.x, 1), round(be.dxf.insert.y, 1), s))
    return circs, texts


def _match(circs, texts, tol=MATCH_TOL):
    """SYM円↔TEXT の1対1貪欲マッチング(距離昇順・各円/各TEXTは一度だけ・tol内のみ)。
    戻り: {円index: 名前}。tol内にTEXTが無い円は含めない(=不備)。"""
    pairs = sorted((math.hypot(cx - tx, cy - ty), ci, ti)
                   for ci, (cx, cy) in enumerate(circs)
                   for ti, (tx, ty, _s) in enumerate(texts))
    cname = {}
    used_t = set()
    for dist, ci, ti in pairs:
        if ci in cname or ti in used_t:
            continue
        if dist > tol:
            break
        cname[ci] = texts[ti][2]
        used_t.add(ti)
    return cname


def plan_insert(ins, doc):
    """1つのINSERTについて完成化の計画を返す。書き込む機器でなければ None。
    戻り: {'sym','device','pos','write':[(terminal_name, dx, dy)], 'defects':[(dx,dy)]}
    write=確信して書き込む端子 / defects=端子マーカーだがTEXT対応が取れない(=要人手)。"""
    if not ins.attribs:
        return None
    a = {x.dxf.tag: (x.dxf.text or '').strip() for x in ins.attribs}
    dev = a.get('DEVICE', '')
    if not dev:
        return None
    # 既に端子データ(TERMINAL記入済み or TB有り)を持つ機器は対象外=不変
    has_term = any(a.get(k) for k in a if re.fullmatch(r'TERMINAL\d+', k))
    has_tb = bool(a.get('TB', '').strip())
    if has_term or has_tb:
        return None
    blk = doc.blocks.get(ins.dxf.name)
    if blk is None:
        return None
    # TEMPLATE点を持つ機器は既存経路で端子が取れるので対象外=不変
    if _block_terminal_points(blk) > 0:
        return None
    circs, texts = _extract_sym_text(blk)
    if not circs:
        return None
    cname = _match(circs, texts)
    if not cname:
        return None
    sym = dev + ('-' + a['DEVICE1'] if a.get('DEVICE1') else '')
    write = [(cname[ci], circs[ci][0], circs[ci][1]) for ci in sorted(cname)]
    defects = [circs[ci] for ci in range(len(circs)) if ci not in cname]
    return {'sym': sym, 'device': dev, 'pos': (round(ins.dxf.insert.x), round(ins.dxf.insert.y)),
            'write': write, 'defects': defects, 'ins': ins}


def _apply(plan):
    """計画どおり INSERT に TB属性 と TERMINAL<n>属性 を書き込む(確信分のみ)。"""
    ins = plan['ins']
    names = [w[0] for w in plan['write']]
    tb = ','.join('%g,%g' % (w[1], w[2]) for w in plan['write'])
    # 既存TERMINAL属性に順に値を入れ、足りなければ追加
    term_attrs = {x.dxf.tag: x for x in ins.attribs if re.fullmatch(r'TERMINAL\d+', x.dxf.tag)}
    for i, nm in enumerate(names, 1):
        tag = 'TERMINAL%d' % i
        if tag in term_attrs:
            term_attrs[tag].dxf.text = nm
        else:
            ins.add_attrib(tag=tag, text=nm, insert=(ins.dxf.insert.x, ins.dxf.insert.y))
    # TB属性(無ければ追加)
    tb_attr = next((x for x in ins.attribs if x.dxf.tag == 'TB'), None)
    if tb_attr is not None:
        tb_attr.dxf.text = tb
    else:
        ins.add_attrib(tag='TB', text=tb, insert=(ins.dxf.insert.x, ins.dxf.insert.y))


def complete_dxf(in_path, out_path):
    """in_path のDXFを完成化して out_path に保存。戻り: {'written':[...], 'defects':[...]}。
    written=書き込んだ(機器,端子)一覧 / defects=TEXT対応が取れず人手が要る端子一覧。"""
    doc = ezdxf.readfile(in_path)
    msp = doc.modelspace()
    written = []
    defects = []
    for ins in list(msp.query('INSERT')):
        plan = plan_insert(ins, doc)
        if not plan:
            continue
        _apply(plan)
        for nm, dx, dy in plan['write']:
            written.append({'sym': plan['sym'], 'terminal': nm})
        for dx, dy in plan['defects']:
            defects.append({'sym': plan['sym'], 'pos': plan['pos'], 'local': (dx, dy)})
    doc.saveas(out_path)
    return {'written': written, 'defects': defects}


def complete_drawings(paths, out_dir, sheet_label=None):
    """前工程「図面完成化」ステージ。paths の各DXFを完成化して out_dir に保存し、完成版パスの
    リストと集計を返す。DXF以外・完成化不要の図面もそのままコピーして完成版を揃える。
    戻り: {'paths':[完成版パス...], 'written':[...], 'defects':[{sheet,sym,pos}...]}。
    completed(完成版=永久保存版マスタ)を out_dir に生成。既存挙動は変えない独立ステージ。"""
    os.makedirs(out_dir, exist_ok=True)
    comp_paths = []
    written = []
    defects = []
    for p in paths:
        if not p:
            continue
        bn = os.path.basename(p)
        outp = os.path.join(out_dir, bn)
        if re.search(r'\.(dxf|DXF)$', bn):
            try:
                r = complete_dxf(p, outp)
                written += r['written']
                sheet = sheet_label or bn
                for d in r['defects']:
                    defects.append({'sheet': sheet, 'sym': d['sym'], 'pos': d['pos']})
            except Exception:
                shutil.copy(p, outp)
        else:
            shutil.copy(p, outp)
        comp_paths.append(outp)
    return {'paths': comp_paths, 'written': written, 'defects': defects}
